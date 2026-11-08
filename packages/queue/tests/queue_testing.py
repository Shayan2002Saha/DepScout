"""Helpers for the Redis tests: a real Redis, used as a user restricted by the stack's ACL rules.

The tests need a Redis they may wipe: ``DEPSCOUT_TEST_REDIS_URL`` (an admin address, such as
``redis://127.0.0.1:6390/15``). Without it they are skipped, unless ``DEPSCOUT_REQUIRE_REDIS=1``
(as in CI), which makes a missing Redis a failure. Every test then runs as a fresh user limited by
``deploy/compose/redis/acl-rules.txt``, so the rules are proven to allow everything DepScout does.
"""

import asyncio
import os
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest
from pydantic import BaseModel
from redis.asyncio import Redis

from depscout_core.jobs import Task
from depscout_core.models import StrictModel

ACL_RULES = Path(__file__).parents[3] / "deploy" / "compose" / "redis" / "acl-rules.txt"


def admin_url() -> str:
    url = os.environ.get("DEPSCOUT_TEST_REDIS_URL", "").strip()
    if not url:
        if os.environ.get("DEPSCOUT_REQUIRE_REDIS"):
            pytest.fail("DEPSCOUT_REQUIRE_REDIS is set but DEPSCOUT_TEST_REDIS_URL is not")
        pytest.skip("no test Redis (set DEPSCOUT_TEST_REDIS_URL)")
    return url


def with_user(url: str, user: str, password: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or "localhost"
    netloc = f"{user}:{password}@{host}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


@asynccontextmanager
async def restricted_redis() -> AsyncIterator[str]:
    """An empty database, and an address for a user limited by the stack's ACL rules."""
    admin = Redis.from_url(admin_url())
    user, password = f"test-{secrets.token_hex(4)}", secrets.token_urlsafe(16)
    try:
        await admin.flushdb()
        rules = ACL_RULES.read_text().split()
        await admin.execute_command("ACL", "SETUSER", user, "reset", "on", f">{password}", *rules)
        yield with_user(admin_url(), user, password)
    finally:
        await admin.execute_command("ACL", "DELUSER", user)
        await admin.flushdb()
        await admin.aclose()


# --- Test tasks -----------------------------------------------------------------------------


class EchoRequest(StrictModel):
    value: int


class SleepRequest(StrictModel):
    seconds: float


class Echoed(BaseModel):
    value: int


async def _echo(ctx: Any, request: EchoRequest) -> Echoed:
    return Echoed(value=request.value)


async def _crash(ctx: Any, request: EchoRequest) -> Echoed:
    raise ValueError("text from /home/someone/secret-package/setup.py")


async def _sleep(ctx: Any, request: SleepRequest) -> Echoed:
    await asyncio.sleep(request.seconds)
    return Echoed(value=0)


TEST_TASKS: dict[str, Task[Any]] = {
    "echo": Task(EchoRequest, _echo),
    "crash": Task(EchoRequest, _crash),
    "sleep": Task(SleepRequest, _sleep),
}


def no_checkers() -> Callable[[], Any]:
    """The test tasks need nothing from the outside world."""

    @asynccontextmanager
    async def factory() -> AsyncIterator[object]:
        yield object()

    return factory
