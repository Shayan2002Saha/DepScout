"""Users' own model settings, with their API keys sealed (DS-83; PLAN.md, "API key handling").

A user adds a config (a label, a provider, a model, an address from the instance's allowlist, and
optionally an API key), lists theirs, removes one, and names one when submitting a run.

- **The key is sealed here and never read back.** The App API wraps a fresh data key under the
  master key and encrypts the key with it (``depscout_store.secrets``); its database role can't
  even select the encrypted columns. Only the last four characters are ever returned.
- **Users never type an address.** A config's base URL must be on the instance's allowlist
  (``DEPSCOUT_LLM_ALLOWED_BASE_URLS``, by default only the instance's own model server), so a run
  can't be pointed at a service inside the stack.
- **Off unless the instance allows it** (``DEPSCOUT_LLM_ALLOW_USER_KEYS``).

The policy check mirrors ``depscout_llm.settings`` (the App API doesn't install the model layer);
a test keeps the two in step.
"""

import os
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from depscout_api.settings import SettingsError
from depscout_store.secrets import MasterKey, SecretError, seal_key
from depscout_store.tables import FINISHED_STATES, Job, ProviderConfig

KNOWN = ("ollama", "openai", "anthropic")  # depscout_llm.settings.PROVIDERS
BUILT = ("ollama", "openai")  # depscout_llm.settings.BUILT
HOSTED = {"openai": "https://api.openai.com/v1"}  # depscout_llm.settings.HOSTED
DEFAULT_BASE_URL = "http://ollama:11434"
MAX_CONFIGS = 20  # per user
MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]*$"


@dataclass(frozen=True)
class ConfigPolicy:
    allow_user_keys: bool = False
    allowed_providers: tuple[str, ...] = ("ollama",)
    base_url: str = DEFAULT_BASE_URL
    allowed_base_urls: tuple[str, ...] = ()

    def base_urls(self) -> tuple[str, ...]:
        return self.allowed_base_urls or (self.base_url,)

    def providers(self) -> tuple[str, ...]:
        return tuple(p for p in self.allowed_providers if p in BUILT)

    def address(self, provider: str, base_url: str | None) -> str:
        """Its own address, else the hosted provider's public one, else the instance's."""
        return (base_url or HOSTED.get(provider) or self.base_url).rstrip("/")

    def problem(self, provider: str, base_url: str | None) -> str | None:
        """Why a config isn't allowed here, or None."""
        if not self.allow_user_keys:
            return "this instance doesn't allow users' own model settings"
        if provider not in self.providers():
            return f"the provider {provider!r} isn't available on this instance"
        address = self.address(provider, base_url)
        if address not in self.base_urls() and address != HOSTED.get(provider):
            return "that address isn't one this instance allows"
        return None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "ConfigPolicy":
        switch = env.get("DEPSCOUT_LLM_ALLOW_USER_KEYS", "").strip().lower() or "false"
        if switch not in ("true", "false"):
            raise SettingsError("DEPSCOUT_LLM_ALLOW_USER_KEYS must be true or false")
        allowed = tuple(
            p.strip()
            for p in (env.get("DEPSCOUT_LLM_ALLOWED_PROVIDERS", "") or "ollama").split(",")
            if p.strip()
        )
        if any(p not in KNOWN for p in allowed):
            raise SettingsError("DEPSCOUT_LLM_ALLOWED_PROVIDERS names an unknown provider")
        urls = tuple(
            u.strip().rstrip("/")
            for u in env.get("DEPSCOUT_LLM_ALLOWED_BASE_URLS", "").split(",")
            if u.strip()
        )
        if any(not u.startswith(("http://", "https://")) for u in urls):
            raise SettingsError("DEPSCOUT_LLM_ALLOWED_BASE_URLS must list http(s):// addresses")
        base = env.get("DEPSCOUT_LLM_BASE_URL", "").strip() or DEFAULT_BASE_URL
        return cls(switch == "true", allowed, base.rstrip("/"), urls)


# --- What the API takes and gives -------------------------------------------------------------


class ConfigRequest(BaseModel):
    """A config to add. The key, if any, is a ``SecretStr``: never printed, never echoed."""

    label: str = Field(min_length=1, max_length=100)
    provider: str = Field(min_length=1, max_length=32)
    model: str = Field(min_length=1, max_length=200, pattern=MODEL_PATTERN)
    base_url: str | None = Field(default=None, max_length=500)
    api_key: SecretStr | None = Field(default=None, max_length=500)


class ConfigView(BaseModel):
    id: uuid.UUID
    label: str
    provider: str
    model: str
    base_url: str | None
    key_last4: str | None  # the key's last four characters; the key itself is never returned
    created_at: datetime


class ConfigList(BaseModel):
    allowed: bool  # whether this instance lets users add their own
    providers: list[str]  # to choose from
    base_urls: list[str]  # to choose from
    configs: list[ConfigView]


def view(row: Any) -> ConfigView:
    return ConfigView(
        id=row.id, label=row.label, provider=row.provider, model=row.model,
        base_url=row.base_url, key_last4=row.key_last4, created_at=row.created_at,
    )  # fmt: skip


# The columns the App API may read (never the encrypted key or the wrapped data key).
VISIBLE = (
    ProviderConfig.id, ProviderConfig.label, ProviderConfig.provider, ProviderConfig.model,
    ProviderConfig.base_url, ProviderConfig.key_last4, ProviderConfig.created_at,
)  # fmt: skip


class TooManyConfigs(Exception):
    pass


class ConfigInUse(Exception):
    pass


class ConfigStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self.session = async_sessionmaker(engine, expire_on_commit=False)

    async def add(
        self, owner: str, request: ConfigRequest, master: MasterKey | None, policy: ConfigPolicy
    ) -> ConfigView:
        config_id = uuid.uuid4()
        sealed = None
        if request.api_key is not None and request.api_key.get_secret_value():
            if master is None:
                raise SecretError("keys can't be stored on this server")
            sealed = seal_key(master, config_id, request.api_key.get_secret_value())
        base_url = policy.address(request.provider, request.base_url)
        async with self.session.begin() as session:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:owner, 83))"),
                {"owner": owner},
            )
            count = await session.scalar(select(func.count()).where(ProviderConfig.owner == owner))
            if (count or 0) >= MAX_CONFIGS:
                raise TooManyConfigs
            session.add(
                ProviderConfig(
                    id=config_id, scope="user", owner=owner, label=request.label,
                    provider=request.provider, model=request.model, base_url=base_url,
                    encrypted_key=sealed.encrypted_key if sealed else None,
                    data_key_wrapped=sealed.data_key_wrapped if sealed else None,
                    master_key_id=sealed.master_key_id if sealed else None,
                    key_last4=sealed.last4 if sealed else None,
                )
            )  # fmt: skip
        found = await self.get(owner, config_id)
        if found is None:  # just written in its owner's name: only a vanished database
            raise LookupError("the new model setting couldn't be read back")
        return found

    async def get(self, owner: str, config_id: uuid.UUID) -> ConfigView | None:
        async with self.session() as session:
            row = (
                await session.execute(
                    select(*VISIBLE).where(
                        ProviderConfig.id == config_id, ProviderConfig.owner == owner
                    )
                )
            ).one_or_none()
        return view(row) if row is not None else None

    async def list(self, owner: str) -> list[ConfigView]:
        async with self.session() as session:
            rows = await session.execute(
                select(*VISIBLE)
                .where(ProviderConfig.owner == owner)
                .order_by(ProviderConfig.created_at, ProviderConfig.id)
            )
            return [view(row) for row in rows.all()]

    async def remove(self, owner: str, config_id: uuid.UUID) -> bool:
        """Delete the owner's config; refused while an unfinished run names it. Its finished
        runs keep their snapshot of the model, and lose only the reference."""
        try:
            async with self.session.begin() as session:
                busy = await session.scalar(
                    select(func.count()).where(
                        Job.provider_config_id == config_id,
                        Job.state.not_in(FINISHED_STATES),
                    )
                )
                if busy:
                    raise ConfigInUse
                await session.execute(
                    text(
                        "UPDATE jobs SET provider_config_id = NULL WHERE provider_config_id = :id"
                        " AND owner_sub = :owner"
                    ),
                    {"id": config_id, "owner": owner},
                )
                result = await session.execute(
                    text("DELETE FROM provider_configs WHERE id = :id AND owner = :owner"),
                    {"id": config_id, "owner": owner},
                )
                return int(getattr(result, "rowcount", 0) or 0) == 1
        except IntegrityError:  # a run named it between the check and the delete
            raise ConfigInUse from None
