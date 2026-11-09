"""Rate-limit counters and the per-user job cap in Redis (DS-42), as the stack's restricted
Redis user. Needs the test Redis (queue_testing)."""

import asyncio
import secrets
from datetime import timedelta

import pytest
from queue_testing import (
    TEST_TASKS,
    EchoRequest,
    admin_url,
    no_checkers,
    restricted_redis,
    with_user,
)
from redis.asyncio import Redis

from depscout_core.jobs import Identity, JobState, TooManyJobsError
from depscout_core.ratelimit import Limit, Refusal
from depscout_queue.keys import LIMITS_PREFIX
from depscout_queue.ratelimit import RedisCounter
from depscout_queue.runner import ArqJobRunner
from depscout_queue.worker import build_worker

pytestmark = [pytest.mark.anyio, pytest.mark.redis]

ALICE = Identity(subject="alice", teams=frozenset({"dev"}))
BOB = Identity(subject="bob", teams=frozenset({"dev"}))
PER_MINUTE = Limit(3, 60)


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


async def run_worker(url: str) -> None:
    worker = build_worker(
        url, TEST_TASKS, no_checkers(), burst=True, handle_signals=False, poll_delay=0.05
    )
    try:
        await worker.main()
    finally:
        await worker.close()


async def test_server_copies_share_one_count() -> None:
    clock = Clock(1000.0)
    name = f"test-{secrets.token_hex(4)}:tool"
    async with restricted_redis() as url:
        one = await ArqJobRunner.connect(url, TEST_TASKS)
        two = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            counters = [RedisCounter(one.connection, clock), RedisCounter(two.connection, clock)]
            results = [await counters[i % 2].hit([(name, PER_MINUTE)]) for i in range(4)]
            clock.now = 1020.0  # the next minute
            fresh = await counters[0].hit([(name, PER_MINUTE)])
            admin = Redis.from_url(admin_url(), socket_connect_timeout=5)
            ttl = await admin.ttl(f"{LIMITS_PREFIX}{name}:60:16")
            await admin.aclose()
        finally:
            await one.aclose()
            await two.aclose()
    assert results[:3] == [None, None, None]
    assert results[3] == Refusal(PER_MINUTE, name, 20)
    assert fresh is None
    assert 0 < ttl <= 61  # a counter goes away just after its window ends


async def test_without_redis_calls_are_allowed(caplog: pytest.LogCaptureFixture) -> None:
    """Rate limiting must not take the quick tools down with Redis: it lets calls through."""
    async with restricted_redis():
        url = with_user(admin_url(), f"missing-{secrets.token_hex(4)}", "wrong")
        runner = await ArqJobRunner.connect(url, TEST_TASKS)  # Redis refuses this login
        try:
            counter = RedisCounter(runner.connection)
            for _ in range(5):
                assert await counter.hit([("x:tool", Limit(1, 60))]) is None
        finally:
            await runner.aclose()
    assert "rate limits not counted: Redis unavailable" in caplog.text


async def test_each_user_may_have_only_so_many_unfinished_jobs() -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS, max_per_owner=2)
        try:
            first = await runner.submit("echo", EchoRequest(value=1), owner=ALICE)
            await runner.submit("echo", EchoRequest(value=2), owner=ALICE)
            with pytest.raises(TooManyJobsError, match="you already have 2 unfinished jobs"):
                await runner.submit("echo", EchoRequest(value=3), owner=ALICE)
            await runner.submit("echo", EchoRequest(value=4), owner=BOB)  # their own allowance
            await runner.submit("echo", EchoRequest(value=5))  # no login: no allowance
            await run_worker(url)  # every job finishes
            assert (await runner.status(first.job_id, ALICE)).state is JobState.SUCCEEDED
            await runner.submit("echo", EchoRequest(value=6), owner=ALICE)
            await runner.submit("echo", EchoRequest(value=7), owner=ALICE)
        finally:
            await runner.aclose()


async def test_jobs_given_up_in_the_queue_free_their_place() -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(
            url, TEST_TASKS, max_per_owner=1, queue_limit=timedelta(seconds=1)
        )
        try:
            job = await runner.submit("echo", EchoRequest(value=1), owner=ALICE)
            with pytest.raises(TooManyJobsError):
                await runner.submit("echo", EchoRequest(value=2), owner=ALICE)
            await asyncio.sleep(1.5)  # no worker came; the job expired
            assert (await runner.status(job.job_id, ALICE)).state is JobState.FAILED
            await runner.submit("echo", EchoRequest(value=3), owner=ALICE)
        finally:
            await runner.aclose()
