"""``ModelProvider``: one small interface over LangChain chat models (DS-60).

Every provider gives the agent the same two things: a LangChain chat model, and the model's
capability profile. Phase 3 builds only Ollama (tested live). OpenAI-compatible endpoints and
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


class ProviderUnavailable(SettingsError):
    """The configured provider is known, but not available in this phase."""


class ModelProvider(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def model(self) -> str: ...
    @property
    def profile(self) -> CapabilityProfile: ...

    def chat_model(self) -> BaseChatModel:
        """A LangChain chat model, set up within the profile."""
        ...


@dataclass(frozen=True)
class OllamaProvider:
    """A model served by Ollama, through LangChain's own Ollama client (chosen in DS-54)."""

    model: str
    base_url: str
    profile: CapabilityProfile
    name: str = "ollama"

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


def provider_from_settings(settings: LlmSettings) -> ModelProvider:
    profile = profile_for(settings.model, settings.context)
    if settings.provider == "ollama":
        return OllamaProvider(settings.model, settings.base_url, profile)
    raise ProviderUnavailable(
        f"provider {settings.provider!r} isn't available until Phase 4 (only ollama is built)"
    )
