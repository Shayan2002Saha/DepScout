"""The model settings, from the environment (DS-60).

The instance default (PLAN.md, "Configuration precedence", step 1), and the policy for users' own
configs (DS-83): whether users may bring their own, which providers, and which base URLs. Users
never type an address: a config's base URL must be on the instance's allowlist (by default only the
instance's own model server), so a run can't be pointed at a service inside the stack. Errors name
the variable, never a value.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

PROVIDERS = ("ollama", "openai", "anthropic")  # known
BUILT = ("ollama", "openai")  # built and tested ("openai": the OpenAI API and compatibles, DS-84)
# A hosted provider's fixed public address: always allowed when the provider is (DS-84).
HOSTED = {"openai": "https://api.openai.com/v1"}
DEFAULT_MODEL = "qwen3.5:4b"  # DS-54
DEFAULT_BASE_URL = "http://ollama:11434"  # Ollama's own API, not /v1 (DS-54)
DEFAULT_CONTEXT = 16384
# LangChain's tracing switches: on, they'd send prompts and package text to LangSmith, an outside
# service, so they must stay off.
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
    allow_user_keys: bool = False  # users may add their own configs (DS-83); off by default
    allowed_base_urls: tuple[str, ...] = ()  # where users' configs may point; () = base_url only

    def base_urls(self) -> tuple[str, ...]:
        return self.allowed_base_urls or (self.base_url,)

    def address(self, provider: str, base_url: str | None) -> str:
        """Where a config points: its own address, else the hosted provider's public one, else
        the instance's model server."""
        return (base_url or HOSTED.get(provider) or self.base_url).rstrip("/")

    def user_config_problem(self, provider: str, base_url: str | None) -> str | None:
        """Why a user's config isn't allowed on this instance, or None if it is."""
        if not self.allow_user_keys:
            return "this instance doesn't allow users' own model settings"
        if provider not in self.allowed_providers or provider not in BUILT:
            return f"the provider {provider!r} isn't available on this instance"
        address = self.address(provider, base_url)
        if address not in self.base_urls() and address != HOSTED.get(provider):
            return "that address isn't one this instance allows"
        return None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "LlmSettings":
        for name in TRACING_VARIABLES:
            if env.get(name, "").strip().lower() == "true":
                raise SettingsError(
                    f"{name} is on: LangSmith tracing would send prompts and package text to an "
                    "outside service; turn it off"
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
        switch = env.get("DEPSCOUT_LLM_ALLOW_USER_KEYS", "").strip().lower() or "false"
        if switch not in ("true", "false"):
            raise SettingsError("DEPSCOUT_LLM_ALLOW_USER_KEYS must be true or false")
        return cls(
            provider=provider,
            model=env.get("DEPSCOUT_LLM_MODEL", "").strip() or DEFAULT_MODEL,
            base_url=(env.get("DEPSCOUT_LLM_BASE_URL", "").strip() or DEFAULT_BASE_URL).rstrip("/"),
            allowed_providers=allowed,
            context=context,
            allow_user_keys=switch == "true",
            allowed_base_urls=base_url_list(env.get("DEPSCOUT_LLM_ALLOWED_BASE_URLS", "")),
        )


def base_url_list(text: str) -> tuple[str, ...]:
    """``DEPSCOUT_LLM_ALLOWED_BASE_URLS``: comma-separated http(s) addresses."""
    urls = tuple(u.strip().rstrip("/") for u in text.split(",") if u.strip())
    for url in urls:
        if not url.startswith(("http://", "https://")):
            raise SettingsError("DEPSCOUT_LLM_ALLOWED_BASE_URLS must list http(s):// addresses")
    return urls
