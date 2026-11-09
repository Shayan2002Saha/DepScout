"""Helpers for the Redis tests: a real Redis, used as a user restricted by the stack's ACL rules.

The tests need a Redis they may wipe: ``DEPSCOUT_TEST_REDIS_URL`` (an admin address, such as
``redis://127.0.0.1:6390/15``). Without it they are skipped, unless ``DEPSCOUT_REQUIRE_REDIS=1``
(as in CI), which makes a missing Redis a failure. Every test then runs as a fresh user limited by
``deploy/compose/redis/acl-rules.txt``, so the rules are proven to allow everything DepScout does.
"""

import asyncio
import os
import secrets
import signal
import sys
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
    # A connect timeout: on some systems (WSL) a closed port hangs instead of refusing.
    admin = Redis.from_url(admin_url(), socket_connect_timeout=5, socket_timeout=10)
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


# --- Workers in separate processes (to kill them like a crash) -------------------------------

WORKER_SCRIPT = """
import sys
sys.path[:0] = {paths!r}
from queue_testing import TEST_TASKS, no_checkers
from depscout_queue.worker import build_worker
from datetime import timedelta
build_worker({url!r}, TEST_TASKS, no_checkers(), default_limit=1.0, grace=1.0,
             poll_delay=0.05, queue_limit=timedelta(seconds={queue_limit})).run()
"""


async def start_worker_process(url: str, queue_limit: float = 900.0) -> asyncio.subprocess.Process:
    """A worker in its own process, with 1-second limits: a job it held is free again ~12 s
    after it dies (arq waits for the longest limit, plus grace, plus 10 seconds)."""
    paths = [str(Path(__file__).parent), *sys.path]
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        WORKER_SCRIPT.format(paths=paths, url=url, queue_limit=queue_limit),
        env={**os.environ},
        stderr=asyncio.subprocess.DEVNULL,
    )


async def kill(process: asyncio.subprocess.Process) -> None:
    """Like a crash: no chance to clean up or hand the job back."""
    process.send_signal(signal.SIGKILL)
    await process.wait()
