"""The App API's settings, from the environment (DS-58).

Errors name the variable, never its value: some of these are secrets.
"""

import base64
import binascii
import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

PREFIX = "/app"  # everything the App API serves, behind the proxy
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


def decode_key(text: str, name: str) -> bytes:
    """A 32-byte key written as URL-safe base64 (what ``depscout-setup`` generates)."""
    try:
        key = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise SettingsError(f"{name} must be URL-safe base64") from None
    if len(key) != 32:
        raise SettingsError(f"{name} must hold 32 bytes (run uv run depscout-setup)")
    return key


@dataclass(frozen=True)
class ApiSettings:
    public_url: str  # where browsers reach DepScout, e.g. https://localhost
    issuer: str  # the realm's public address, as tokens name it
    keycloak_url: str  # the same realm, reached over the internal network
    client_id: str
    client_secret: str
    secret_key: bytes  # seals sessions in Redis (AES-GCM)
    redis_url: str | None = None
    app_per_minute: int = 120  # App API calls per user per minute
    per_hour: int = 600  # shared with the MCP server: one hourly budget per person (DS-42)
    # Assessment runs (DS-59): all four together, or none (then the run endpoints are off).
    database_url: str | None = None  # as the depscout_api role, never the database's owner
    agent_client_id: str = "depscout-agent"
    agent_client_secret: str = ""
    run_key: bytes | None = None  # seals each run's agent credential (shared with the agent)
    active_runs: int = 3  # unfinished runs per user at once
    runs_per_minute: int = 5  # submitted runs per user per minute
    # Users' own model settings (DS-83): the master key sealing their API keys (shared with the
    # agent), if this server stores keys at all.
    master_key: bytes | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "ApiSettings":
        public_url = _required(env, "DEPSCOUT_PUBLIC_URL").rstrip("/")
        if urlsplit(public_url).scheme != "https":
            # The session cookie is `Secure`: browsers only send it over HTTPS.
            raise SettingsError("DEPSCOUT_PUBLIC_URL must be an https:// address")
        database_url = env.get("DEPSCOUT_DATABASE_URL", "").strip() or None
        runs: dict[str, object] = {}
        if database_url:
            runs = dict(
                database_url=database_url,
                agent_client_id=env.get("DEPSCOUT_AGENT_CLIENT_ID", "").strip() or "depscout-agent",
                agent_client_secret=_required(env, "DEPSCOUT_AGENT_CLIENT_SECRET"),
                run_key=decode_key(_required(env, "DEPSCOUT_RUN_KEY"), "DEPSCOUT_RUN_KEY"),
                active_runs=_number(env, "DEPSCOUT_LIMIT_ACTIVE_RUNS", 3),
                runs_per_minute=_number(env, "DEPSCOUT_LIMIT_RUNS_PER_MINUTE", 5),
            )
            master = env.get("DEPSCOUT_SECRETS_MASTER_KEY", "").strip()
            if master:
                runs["master_key"] = decode_key(master, "DEPSCOUT_SECRETS_MASTER_KEY")
        return cls(
            public_url=public_url,
            issuer=_required(env, "DEPSCOUT_AUTH_ISSUER").rstrip("/"),
            keycloak_url=_required(env, "DEPSCOUT_AUTH_INTERNAL_URL").rstrip("/"),
            client_id=env.get("DEPSCOUT_WEB_CLIENT_ID", "").strip() or "depscout-web",
            client_secret=_required(env, "DEPSCOUT_WEB_CLIENT_SECRET"),
            secret_key=decode_key(
                _required(env, "DEPSCOUT_APP_SECRET_KEY"), "DEPSCOUT_APP_SECRET_KEY"
            ),
            redis_url=env.get("DEPSCOUT_REDIS_URL", "").strip() or None,
            app_per_minute=_number(env, "DEPSCOUT_LIMIT_APP_PER_MINUTE", 120),
            per_hour=_number(env, "DEPSCOUT_LIMIT_PER_HOUR", 600),
            **runs,  # type: ignore[arg-type]
        )

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_url}{PREFIX}/callback"

    @property
    def authorize_endpoint(self) -> str:
        """Public: the browser goes there."""
        return f"{self.issuer}{OIDC_PATH}/auth"

    @property
    def token_endpoint(self) -> str:
        """Internal: only the App API calls it."""
        return f"{self.keycloak_url}{OIDC_PATH}/token"

    @property
    def jwks_uri(self) -> str:
        return f"{self.keycloak_url}{OIDC_PATH}/certs"

    @property
    def account_url(self) -> str:
        """Keycloak's account page: sessions, connected apps, signing out completely."""
        return f"{self.issuer}/account"

    @property
    def origin(self) -> str:
        parts = urlsplit(self.public_url)
        return f"{parts.scheme}://{parts.netloc}"
