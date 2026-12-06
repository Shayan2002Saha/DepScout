"""Web sessions, kept on the server (DS-58).

The browser holds only a random session ID in an ``HttpOnly`` cookie. The session itself (who
signed in, their tokens, the CSRF token) lives in Redis, shared by every App API copy:

- **sealed** with AES-GCM under ``DEPSCOUT_APP_SECRET_KEY``, so reading Redis doesn't reveal the
  tokens, and a record can't be altered or swapped for another kind (the record's purpose is
  bound into the seal);
- **keyed by a hash of the ID**, so Redis's key names don't give anyone a usable cookie;
- **expiring with Keycloak's login** (8 hours idle, 24 at most), and renewed as it is used.

A login in progress (state, nonce, PKCE verifier) is kept the same way for 10 minutes, and can
be taken only once.
"""

import hashlib
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from arq.connections import ArqRedis
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from depscout_core.jobs import Identity

SESSION_PREFIX = "depscout:web:session:"
LOGIN_PREFIX = "depscout:web:login:"
LOGIN_SECONDS = 600


@dataclass(frozen=True)
class PendingLogin:
    state: str
    nonce: str
    verifier: str


@dataclass(frozen=True)
class WebSession:
    subject: str
    name: str
    roles: tuple[str, ...]
    teams: tuple[str, ...]
    admin_of: tuple[str, ...]
    csrf_token: str
    access_token: str
    refresh_token: str
    id_token: str
    access_expires_at: float
    refresh_expires_at: float
    created_at: float = field(default_factory=time.time)
    # A fingerprint of the Keycloak sign-in (the ID token's `sid`): runs submitted from this
    # sign-in carry it, and signing out stops them (DS-59).
    sign_in_ref: str = ""

    def identity(self) -> Identity:
        return Identity(self.subject, frozenset(self.teams), frozenset(self.admin_of))


class RawStore(Protocol):
    """Opaque bytes by key, with an expiry: Redis in the stack, memory in tests."""

    async def put(self, key: str, value: bytes, seconds: int) -> None: ...
    async def get(self, key: str) -> bytes | None: ...
    async def take(self, key: str) -> bytes | None: ...  # get and delete, at once
    async def delete(self, key: str) -> None: ...


class Sealer:
    def __init__(self, key: bytes) -> None:
        self._aead = AESGCM(key)

    def seal(self, purpose: str, data: dict[str, Any]) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aead.encrypt(nonce, json.dumps(data).encode(), purpose.encode())

    def open(self, purpose: str, sealed: bytes) -> dict[str, Any] | None:
        try:
            plain = self._aead.decrypt(sealed[:12], sealed[12:], purpose.encode())
        except (InvalidTag, ValueError):
            return None  # tampered, another kind of record, or another key: treated as absent
        data: dict[str, Any] = json.loads(plain)
        return data


def _key(prefix: str, secret_id: str) -> str:
    return prefix + hashlib.sha256(secret_id.encode()).hexdigest()


class Sessions:
    def __init__(self, store: RawStore, sealer: Sealer, clock: Callable[[], float] = time.time):
        self.store = store
        self.sealer = sealer
        self.clock = clock

    async def save_login(self, login_id: str, login: PendingLogin) -> None:
        sealed = self.sealer.seal("login", asdict(login))
        await self.store.put(_key(LOGIN_PREFIX, login_id), sealed, LOGIN_SECONDS)

    async def take_login(self, login_id: str) -> PendingLogin | None:
        sealed = await self.store.take(_key(LOGIN_PREFIX, login_id))
        data = self.sealer.open("login", sealed) if sealed else None
        return PendingLogin(**data) if data else None

    async def save(self, session_id: str, session: WebSession) -> None:
        seconds = int(session.refresh_expires_at - self.clock())
        if seconds < 1:
            await self.delete(session_id)
            return
        data = asdict(session)
        sealed = self.sealer.seal("session", data)
        await self.store.put(_key(SESSION_PREFIX, session_id), sealed, seconds)

    async def load(self, session_id: str) -> WebSession | None:
        sealed = await self.store.get(_key(SESSION_PREFIX, session_id))
        data = self.sealer.open("session", sealed) if sealed else None
        if not data:
            return None
        for name in ("roles", "teams", "admin_of"):
            data[name] = tuple(data[name])
        session = WebSession(**data)
        return session if session.refresh_expires_at > self.clock() else None

    async def delete(self, session_id: str) -> None:
        await self.store.delete(_key(SESSION_PREFIX, session_id))


@dataclass
class MemoryStore:
    """For tests and a single App API without Redis."""

    clock: Callable[[], float] = time.time
    _data: dict[str, tuple[bytes, float]] = field(default_factory=dict)

    async def put(self, key: str, value: bytes, seconds: int) -> None:
        self._data[key] = (value, self.clock() + seconds)

    async def get(self, key: str) -> bytes | None:
        value, expires = self._data.get(key, (b"", 0.0))
        return value if expires > self.clock() else None

    async def take(self, key: str) -> bytes | None:
        value = await self.get(key)
        self._data.pop(key, None)
        return value

    async def delete(self, key: str) -> None:
        self._data.pop(key, None)


@dataclass
class RedisStore:
    """In Redis, shared by every App API copy, under DepScout's own key prefix (ACL)."""

    connection: Callable[[], Awaitable[ArqRedis]]

    async def put(self, key: str, value: bytes, seconds: int) -> None:
        await (await self.connection()).setex(key, seconds, value)

    async def get(self, key: str) -> bytes | None:
        value: bytes | None = await (await self.connection()).get(key)
        return value

    async def take(self, key: str) -> bytes | None:
        # One transaction, so a login can be used only once, even by two requests at once.
        async with (await self.connection()).pipeline(transaction=True) as transaction:
            transaction.get(key)
            transaction.delete(key)
            value, _ = await transaction.execute()
        return value if isinstance(value, bytes) else None

    async def delete(self, key: str) -> None:
        await (await self.connection()).delete(key)
