"""The agent workers' settings, from the environment (DS-62). Errors name a variable, never a value.

The model comes from ``DEPSCOUT_LLM_*`` (``depscout_llm.settings``).
"""

import base64
import binascii
import os
from collections.abc import Mapping
from dataclasses import dataclass

OIDC_PATH = "/protocol/openid-connect"


class SettingsError(ValueError):
    """A setting is missing or wrong. The message names the variable, never its value."""


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise SettingsError(f"{name} is not set")
    return value


def _number(env: Mapping[str, str], name: str, default: int) -> int:
    text = env.get(name, "").strip()
    try:
        value = int(text) if text else default
    except ValueError:
        raise SettingsError(f"{name} must be a whole number") from None
    if value < 1:
        raise SettingsError(f"{name} must be at least 1")
    return value


def _key(env: Mapping[str, str], name: str) -> bytes:
    text = _required(env, name)
    try:
        key = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise SettingsError(f"{name} must be URL-safe base64") from None
    if len(key) != 32:
        raise SettingsError(f"{name} must hold 32 bytes (run uv run depscout-setup)")
    return key


@dataclass(frozen=True)
class WorkerSettings:
    database_url: str  # as the depscout_agent role
    redis_url: str
    keycloak_url: str  # the realm, over the internal network (token renewal)
    agent_client_secret: str
    run_key: bytes  # opens each run's sealed credential (shared with the App API)
    mcp_url: str = "http://mcp-server:8000/mcp"  # the server copies, directly (DS-62)
    agent_client_id: str = "depscout-agent"
    concurrency: int = 1  # runs at once; match DEPSCOUT_OLLAMA_PARALLEL (DS-58)
    run_seconds: int = 900  # time budget per try (DS-65); a run has at most RUN_TRIES tries
    arq_grace: int = 120  # past the budget before arq ends a try; also lengthens arq's claim
    token_budget: int = 200_000  # model tokens per run, input and output
    redis_ca: str | None = None  # the authority that signed Redis's certificate, if not public
    # Opens users' sealed API keys (DS-83; shared with the App API), if keys are used at all.
    master_key: bytes | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "WorkerSettings":
        parallel = _number(env, "DEPSCOUT_OLLAMA_PARALLEL", 1)
        return cls(
            database_url=_required(env, "DEPSCOUT_DATABASE_URL"),
            redis_url=_required(env, "DEPSCOUT_REDIS_URL"),
            keycloak_url=_required(env, "DEPSCOUT_AUTH_INTERNAL_URL").rstrip("/"),
            agent_client_secret=_required(env, "DEPSCOUT_AGENT_CLIENT_SECRET"),
            run_key=_key(env, "DEPSCOUT_RUN_KEY"),
            mcp_url=env.get("DEPSCOUT_MCP_URL", "").strip() or "http://mcp-server:8000/mcp",
            agent_client_id=env.get("DEPSCOUT_AGENT_CLIENT_ID", "").strip() or "depscout-agent",
            concurrency=_number(env, "DEPSCOUT_AGENT_CONCURRENCY", parallel),
            run_seconds=_number(env, "DEPSCOUT_AGENT_RUN_SECONDS", 900),
            arq_grace=_number(env, "DEPSCOUT_AGENT_ARQ_GRACE", 120),
            token_budget=_number(env, "DEPSCOUT_AGENT_TOKEN_BUDGET", 200_000),
            redis_ca=env.get("DEPSCOUT_REDIS_CA", "").strip() or None,
            master_key=(
                _key(env, "DEPSCOUT_SECRETS_MASTER_KEY")
                if env.get("DEPSCOUT_SECRETS_MASTER_KEY", "").strip()
                else None
            ),
        )

    @property
    def token_endpoint(self) -> str:
        return f"{self.keycloak_url}{OIDC_PATH}/token"
