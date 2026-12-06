"""The model settings, from the environment (DS-60).

Phase 3 has only the instance default (PLAN.md, "Configuration precedence", step 1); team and
user overrides, and per-user API keys, come in Phase 4. Errors name the variable, never a value.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

PROVIDERS = ("ollama", "openai", "anthropic")  # known; only Ollama is built in Phase 3
DEFAULT_MODEL = "qwen3.5:4b"  # DS-54
DEFAULT_BASE_URL = "http://ollama:11434"  # Ollama's own API, not /v1 (DS-54)
DEFAULT_CONTEXT = 16384
# LangChain's tracing switches: on, they'd send prompts and package text to LangSmith, an outside
# service. DepScout's tracing is self-hosted (Langfuse, Phase 4), so they must stay off.
TRACING_VARIABLES = ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING")


class SettingsError(ValueError):
    """A model setting is missing or wrong. The message names the variable, never its value."""


@dataclass(frozen=True)
class LlmSettings:
    provider: str = "ollama"
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    allowed_providers: tuple[str, ...] = ("ollama",)
    context: int | None = None  # overrides the profile's context window, if set

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "LlmSettings":
        for name in TRACING_VARIABLES:
            if env.get(name, "").strip().lower() == "true":
                raise SettingsError(
                    f"{name} is on: LangSmith tracing would send prompts and package text to an "
                    "outside service; turn it off (DepScout's tracing is self-hosted, Phase 4)"
                )
        allowed = tuple(
            p.strip()
            for p in (env.get("DEPSCOUT_LLM_ALLOWED_PROVIDERS", "") or "ollama").split(",")
            if p.strip()
        )
        for p in allowed:
            if p not in PROVIDERS:
                raise SettingsError(
                    f"DEPSCOUT_LLM_ALLOWED_PROVIDERS names an unknown provider: {p}"
                )
        provider = env.get("DEPSCOUT_LLM_PROVIDER", "").strip() or "ollama"
        if provider not in allowed:
            raise SettingsError("DEPSCOUT_LLM_PROVIDER isn't in DEPSCOUT_LLM_ALLOWED_PROVIDERS")
        context_text = env.get("DEPSCOUT_LLM_CONTEXT", "").strip()
        try:
            context = int(context_text) if context_text else None
        except ValueError:
            raise SettingsError("DEPSCOUT_LLM_CONTEXT must be a whole number") from None
        if context is not None and context < 1024:
            raise SettingsError("DEPSCOUT_LLM_CONTEXT must be at least 1024")
        return cls(
            provider=provider,
            model=env.get("DEPSCOUT_LLM_MODEL", "").strip() or DEFAULT_MODEL,
            base_url=(env.get("DEPSCOUT_LLM_BASE_URL", "").strip() or DEFAULT_BASE_URL).rstrip("/"),
            allowed_providers=allowed,
            context=context,
        )
