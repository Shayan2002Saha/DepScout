"""Model settings, managed by admins and picked by every user (DS-83, DS-85; PLAN.md, "API key
handling").

An admin (the realm's ``admin`` role) adds a setting (a label, a provider, a model, an address from
the instance's allowlist, and optionally an API key), tests it, and removes it. Settings are the
instance's, not a person's: every signed-in user sees them by name and model, and may name one
when submitting a run. Only admins see their addresses, keys' last four characters and tests.

- **The key is sealed here and never read back.** The App API wraps a fresh data key under the
  master key and encrypts the key with it (``depscout_store.secrets``); its database role can't
  even select the encrypted columns. Only the last four characters are ever returned, to admins.
- **Nobody types an address.** A setting's base URL must be on the instance's allowlist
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
from depscout_store.tables import FINISHED_STATES, INSTANCE_OWNER, Job, ProviderConfig

KNOWN = ("ollama", "openai", "anthropic")  # depscout_llm.settings.PROVIDERS
BUILT = ("ollama", "openai")  # depscout_llm.settings.BUILT
HOSTED = {"openai": "https://api.openai.com/v1"}  # depscout_llm.settings.HOSTED
DEFAULT_BASE_URL = "http://ollama:11434"
MAX_CONFIGS = 20  # on the instance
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
    # Test connection (DS-85): testing while requested is newer than tested (or nothing tested).
    test_requested_at: datetime | None = None
    tested_at: datetime | None = None
    test_passed: bool | None = None
    test_detail: str | None = None


class ConfigList(BaseModel):
    allowed: bool  # whether this instance has model settings at all
    can_manage: bool  # whether the caller is an admin, who adds, tests and removes them
    providers: list[str]  # to choose from (admins)
    base_urls: list[str]  # to choose from (admins)
    configs: list[ConfigView]


MANAGER_ROLE = "admin"  # the realm role that manages model settings (DS-85)


def view(row: Any, manager: bool = True) -> ConfigView:
    """A setting as the caller may see it: everything for an admin; for anyone else only what
    they need to pick one (its name, provider and model)."""
    if not manager:
        return ConfigView(
            id=row.id, label=row.label, provider=row.provider, model=row.model,
            base_url=None, key_last4=None, created_at=row.created_at,
        )  # fmt: skip
    return ConfigView(
        id=row.id, label=row.label, provider=row.provider, model=row.model,
        base_url=row.base_url, key_last4=row.key_last4, created_at=row.created_at,
        test_requested_at=row.test_requested_at, tested_at=row.tested_at,
        test_passed=row.test_passed, test_detail=row.test_detail,
    )  # fmt: skip


# The columns the App API may read (never the encrypted key or the wrapped data key).
VISIBLE = (
    ProviderConfig.id, ProviderConfig.label, ProviderConfig.provider, ProviderConfig.model,
    ProviderConfig.base_url, ProviderConfig.key_last4, ProviderConfig.created_at,
    ProviderConfig.test_requested_at, ProviderConfig.tested_at, ProviderConfig.test_passed,
    ProviderConfig.test_detail,
)  # fmt: skip
INSTANCE = (ProviderConfig.scope == "instance") & (ProviderConfig.owner == INSTANCE_OWNER)

ASK_TEST = text(
    "UPDATE provider_configs SET test_requested_at = now()"
    " WHERE id = :id AND scope = 'instance' AND owner = 'instance'"
)
UNASK_TEST = text(
    "UPDATE provider_configs SET test_requested_at = NULL"
    " WHERE id = :id AND scope = 'instance' AND owner = 'instance'"
)


class TooManyConfigs(Exception):
    pass


class ConfigInUse(Exception):
    pass


class ConfigStore:
    """The instance's model settings. Who may change them is the App API's check (admins)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.session = async_sessionmaker(engine, expire_on_commit=False)

    async def add(
        self, admin: str, request: ConfigRequest, master: MasterKey | None, policy: ConfigPolicy
    ) -> ConfigView:
        config_id = uuid.uuid4()
        sealed = None
        if request.api_key is not None and request.api_key.get_secret_value():
            if master is None:
                raise SecretError("keys can't be stored on this server")
            sealed = seal_key(master, config_id, request.api_key.get_secret_value())
        base_url = policy.address(request.provider, request.base_url)
        async with self.session.begin() as session:
            # One add at a time, so two can't both slip under the limit.
            await session.execute(text("SELECT pg_advisory_xact_lock(83)"))
            count = await session.scalar(select(func.count()).where(INSTANCE))
            if (count or 0) >= MAX_CONFIGS:
                raise TooManyConfigs
            session.add(
                ProviderConfig(
                    id=config_id, scope="instance", owner=INSTANCE_OWNER, created_by=admin,
                    label=request.label, provider=request.provider, model=request.model,
                    base_url=base_url,
                    encrypted_key=sealed.encrypted_key if sealed else None,
                    data_key_wrapped=sealed.data_key_wrapped if sealed else None,
                    master_key_id=sealed.master_key_id if sealed else None,
                    key_last4=sealed.last4 if sealed else None,
                )
            )  # fmt: skip
        found = await self.get(config_id)
        if found is None:  # just written: only a vanished database
            raise LookupError("the new model setting couldn't be read back")
        return found

    async def get(self, config_id: uuid.UUID, manager: bool = True) -> ConfigView | None:
        async with self.session() as session:
            row = (
                await session.execute(
                    select(*VISIBLE).where(ProviderConfig.id == config_id, INSTANCE)
                )
            ).one_or_none()
        return view(row, manager) if row is not None else None

    async def list(self, manager: bool) -> list[ConfigView]:
        async with self.session() as session:
            rows = await session.execute(
                select(*VISIBLE)
                .where(INSTANCE)
                .order_by(ProviderConfig.created_at, ProviderConfig.id)
            )
            return [view(row, manager) for row in rows.all()]

    async def mark_test(self, config_id: uuid.UUID, requested: bool) -> bool:
        """Note that a test was asked for (or, if it couldn't be queued, that it wasn't)."""
        async with self.session.begin() as session:
            statement = ASK_TEST if requested else UNASK_TEST
            result = await session.execute(statement, {"id": config_id})
            return int(getattr(result, "rowcount", 0) or 0) == 1

    async def remove(self, config_id: uuid.UUID) -> bool:
        """Delete a setting; refused while an unfinished run (anyone's) names it. Finished runs
        keep their snapshot of the model, and lose only the reference."""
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
                    ),
                    {"id": config_id},
                )
                result = await session.execute(
                    text(
                        "DELETE FROM provider_configs"
                        " WHERE id = :id AND scope = 'instance' AND owner = 'instance'"
                    ),
                    {"id": config_id},
                )
                return int(getattr(result, "rowcount", 0) or 0) == 1
        except IntegrityError:  # a run named it between the check and the delete
            raise ConfigInUse from None
