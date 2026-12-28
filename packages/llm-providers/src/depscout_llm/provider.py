"""``ModelProvider``: one small interface over LangChain chat models (DS-60).

Every provider gives the agent the same things: a LangChain chat model, the model's capability
profile, and the same model set up as the guards' judge (ADR-0007). Phase 3 builds only Ollama
(tested live). OpenAI-compatible endpoints and
Anthropic are known names, but their packages come in Phase 4, when they're tested; choosing one
now is a clear error. LiteLLM is never used (PLAN.md).
"""

from dataclasses import dataclass
from typing import Protocol

from langchain_core.language_models import BaseChatModel

from depscout_llm.profiles import CapabilityProfile, profile_for
from depscout_llm.settings import LlmSettings, SettingsError

TIMEOUT_SECONDS = 300  # one model call; a slow CPU-only machine needs minutes for a long prompt
MAX_ANSWER_TOKENS = 2048  # a report or a few tool calls; stops a model that never ends
JUDGE_TIMEOUT_SECONDS = 60  # one guard question: a short prompt and a one-word answer
JUDGE_ANSWER_TOKENS = 48  # "yes", or the short JSON a provider without log-probabilities writes
JUDGE_TOP_LOGPROBS = 10  # alternatives per token, so every spelling of yes and no is seen


class ProviderUnavailable(SettingsError):
    """The configured provider is known, but not available in this phase."""


class ModelProvider(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def model(self) -> str: ...
    @property
    def profile(self) -> CapabilityProfile: ...

    @property
    def judge_logprobs(self) -> bool:
        """Whether ``judge_model()`` returns log-probabilities (else it states a probability)."""
        ...

    def chat_model(self) -> BaseChatModel:
        """A LangChain chat model, set up within the profile."""
        ...

    def judge_model(self) -> BaseChatModel:
        """The same model set up as the guards' judge: temperature 0, thinking off, a short answer,
        log-probabilities when the provider has them. Provider-specific, so it lives here."""
        ...


@dataclass(frozen=True)
class OllamaProvider:
    """A model served by Ollama, through LangChain's own Ollama client (chosen in DS-54)."""

    model: str
    base_url: str
    profile: CapabilityProfile
    name: str = "ollama"
    judge_logprobs: bool = True  # Ollama returns log-probabilities (measured in DS-75)

    def chat_model(self) -> BaseChatModel:
        from langchain_ollama import ChatOllama

        timeout = {"timeout": TIMEOUT_SECONDS}
        return ChatOllama(
            model=self.model,
            base_url=self.base_url,
            temperature=0,  # the same answer for the same evidence, as far as the model allows
            num_ctx=self.profile.context_window,
            num_predict=MAX_ANSWER_TOKENS,
            reasoning=self.profile.thinking,
            client_kwargs=timeout,
            async_client_kwargs=timeout,
        )

    def judge_model(self) -> BaseChatModel:
        from langchain_ollama import ChatOllama

        timeout = {"timeout": JUDGE_TIMEOUT_SECONDS}
        return ChatOllama(
            model=self.model,
            base_url=self.base_url,
            temperature=0,
            num_ctx=self.profile.context_window,
            num_predict=JUDGE_ANSWER_TOKENS,
            reasoning=False,  # the answer word must be the first token, not a reasoning phase
            logprobs=True,
            top_logprobs=JUDGE_TOP_LOGPROBS,
            client_kwargs=timeout,
            async_client_kwargs=timeout,
        )


def provider_from_settings(settings: LlmSettings) -> ModelProvider:
    profile = profile_for(settings.model, settings.context)
    if settings.provider == "ollama":
        return OllamaProvider(settings.model, settings.base_url, profile)
    raise ProviderUnavailable(
        f"provider {settings.provider!r} isn't available until Phase 4 (only ollama is built)"
    )
