"""``ModelProvider``: one small interface over LangChain chat models (DS-60).

Every provider gives the agent the same things: a LangChain chat model, the model's capability
profile, and the same model set up as the guards' judge (ADR-0007). Two are built: Ollama (its own
API, the instance default, DS-54) and OpenAI-compatible (OpenAI and anything speaking its API, for
users' own settings, DS-84). Anthropic is a known name, not built yet. LiteLLM is never used.
"""

from dataclasses import dataclass, field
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
    # A user's key, for an Ollama behind a proxy that asks for one (DS-83). Never in a repr.
    api_key: str | None = field(default=None, repr=False)

    def _client(self, timeout: int) -> dict[str, object]:
        options: dict[str, object] = {"timeout": timeout}
        if self.api_key:
            options["headers"] = {"Authorization": f"Bearer {self.api_key}"}
        return options

    def chat_model(self) -> BaseChatModel:
        from langchain_ollama import ChatOllama

        timeout = self._client(TIMEOUT_SECONDS)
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

        timeout = self._client(JUDGE_TIMEOUT_SECONDS)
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


@dataclass(frozen=True)
class OpenAICompatibleProvider:
    """OpenAI's chat API, or anything speaking it (Ollama's /v1, vLLM, LM Studio), through
    LangChain's OpenAI client (DS-84)."""

    model: str
    base_url: str
    profile: CapabilityProfile
    api_key: str | None = field(default=None, repr=False)  # the user's key; never in a repr
    name: str = "openai"
    judge_logprobs: bool = True  # OpenAI and Ollama's /v1 both return them (checked in DS-84)

    def _model(self, max_tokens: int, timeout: int, **extra: object) -> BaseChatModel:
        from langchain_openai import ChatOpenAI
        from pydantic import SecretStr

        options: dict[str, object] = dict(
            model=self.model,
            base_url=self.base_url,
            # Some compatible servers need no key, but the client insists on one.
            api_key=SecretStr(self.api_key or "no-key"),
            temperature=0,
            max_tokens=max_tokens,
            timeout=timeout,
            max_retries=2,
            **extra,
        )
        if self.profile.measured and not self.profile.thinking:
            # A measured model DepScout runs without thinking (qwen3.5 thinks by default over
            # /v1, and its first answer token would be "Thinking"). Unmeasured models get
            # nothing: older OpenAI models refuse the parameter.
            options["reasoning_effort"] = "none"
        return ChatOpenAI(**options)  # type: ignore[arg-type]

    def chat_model(self) -> BaseChatModel:
        return self._model(MAX_ANSWER_TOKENS, TIMEOUT_SECONDS)

    def judge_model(self) -> BaseChatModel:
        return self._model(
            JUDGE_ANSWER_TOKENS, JUDGE_TIMEOUT_SECONDS,
            logprobs=True, top_logprobs=JUDGE_TOP_LOGPROBS,
        )  # fmt: skip


def provider_from_settings(settings: LlmSettings) -> ModelProvider:
    profile = profile_for(settings.model, settings.context)
    if settings.provider == "ollama":
        return OllamaProvider(settings.model, settings.base_url, profile)
    raise ProviderUnavailable(
        f"provider {settings.provider!r} can't be the instance's default (only ollama can; "
        "other providers are for users' own settings)"
    )


def provider_from_config(
    settings: LlmSettings,
    provider: str,
    model: str,
    base_url: str | None,
    api_key: str | None,
) -> ModelProvider:
    """A user's own config (DS-83), checked again against the instance's policy at run time."""
    if problem := settings.user_config_problem(provider, base_url):
        raise ProviderUnavailable(problem)
    profile = profile_for(model, settings.context)
    address = settings.address(provider, base_url)
    if provider == "openai":
        return OpenAICompatibleProvider(model, address, profile, api_key=api_key)
    return OllamaProvider(model, address, profile, api_key=api_key)
