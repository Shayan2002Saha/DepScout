"""What jobs survive (DS-41): killed workers, server restarts, several server copies, a missing
Redis, and jobs no worker picks up. Needs the test Redis (queue_testing)."""

import asyncio
import secrets
from datetime import timedelta

import pytest
from queue_testing import (
    TEST_TASKS,
    EchoRequest,
    SleepRequest,
    admin_url,
    kill,
    no_checkers,
    restricted_redis,
    start_worker_process,
    with_user,
)
from redis.asyncio import Redis
from redis.exceptions import NoPermissionError

from depscout_core.jobs import Identity, JobsError, JobState, UnknownJobError
from depscout_queue.runner import UNAVAILABLE, ArqJobRunner
from depscout_queue.worker import _Lifecycle, build_worker

pytestmark = [pytest.mark.anyio, pytest.mark.redis]

ALICE = Identity(subject="alice", teams=frozenset({"dev"}))
BOB = Identity(subject="bob")


async def run_worker(url: str, **options: object) -> None:
    worker = build_worker(
        url,
        TEST_TASKS,
        no_checkers(),
        burst=True,
        handle_signals=False,
        poll_delay=0.05,
        **options,  # type: ignore[arg-type]
    )
    try:
        await worker.main()
    finally:
        await worker.close()


async def wait_until(runner: ArqJobRunner, job_id: str, *states: JobState, seconds: float) -> None:
    async with asyncio.timeout(seconds):
        while (await runner.status(job_id)).state not in states:
            await asyncio.sleep(0.1)


# --- Killed workers ---------------------------------------------------------------------------


async def test_a_job_whose_workers_keep_dying_fails_after_the_retry_limit() -> None:
    """Two tries at most: killed on both, the job is given up, with arq's failure masked."""
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("sleep", SleepRequest(seconds=30))
            for _ in range(2):  # the first try, then the retry
                worker = await start_worker_process(url)
                await wait_until(runner, job.job_id, JobState.RUNNING, seconds=30)
                await kill(worker)
                # Wait for the dead worker's claim to expire, so the job is free again.
                await asyncio.sleep(13)
            # A third worker finds the job has used up its tries.
            await run_worker(url, default_limit=1.0, grace=1.0)
            info = await runner.status(job.job_id)
        finally:
            await runner.aclose()
    assert info.state is JobState.FAILED
    assert info.error is not None
    assert (info.error.kind, info.error.message) == ("error", "gave up after too many tries")


async def test_a_crash_after_the_first_queue_limit_still_gets_its_retry() -> None:
    """The queue limit counts waiting, not running: a job that started, then lost its worker
    after its first limit had passed, waits for its retry and is run again."""
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS, queue_limit=timedelta(seconds=10))
        try:
            job = await runner.submit("sleep", SleepRequest(seconds=2))
            worker = await start_worker_process(url, queue_limit=10.0)
            await wait_until(runner, job.job_id, JobState.RUNNING, seconds=30)
            await kill(worker)
            # The claim lapses ~12 s after pickup; the retry window is 10 s from then.
            await asyncio.sleep(14)
            waiting = await runner.status(job.job_id)
            await run_worker(url, default_limit=5.0, grace=1.0)
            done = await runner.status(job.job_id)
        finally:
            await runner.aclose()
    assert waiting.state is JobState.QUEUED and waiting.error is None  # waiting for its retry
    assert done.state is JobState.SUCCEEDED


async def test_a_crashed_job_no_worker_takes_up_again_is_given_up() -> None:
    """After its worker died, the job gets a fresh queue limit; if no worker comes, it expires
    and says so, and nothing is left in Redis for a late worker to run."""
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS, queue_limit=timedelta(seconds=2))
        try:
            job = await runner.submit("sleep", SleepRequest(seconds=30))
            worker = await start_worker_process(url, queue_limit=2.0)
            await wait_until(runner, job.job_id, JobState.RUNNING, seconds=30)
            await kill(worker)
            await asyncio.sleep(16)  # the claim lapses ~12 s after pickup, then 2 s in the queue
            given_up = await runner.status(job.job_id)
            await run_worker(url, default_limit=1.0, grace=1.0)  # a late worker skips it
            later = await runner.status(job.job_id)
            admin = Redis.from_url(admin_url(), socket_connect_timeout=5)
            leftover = await admin.exists(f"arq:job:{job.job_id}")
            await admin.aclose()
        finally:
            await runner.aclose()
    for info in (given_up, later):
        assert info.state is JobState.FAILED and info.error is not None
        assert info.error.kind == "timeout"
        assert info.error.message == (
            "its worker stopped, and no other worker took the job up within 2 seconds"
        )
    assert leftover == 0


async def test_a_refused_timer_reset_doesnt_fail_the_job(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """If Redis refuses the reset (say, older ACL rules), the job runs anyway; the worker warns."""

    class RefusingRedis:
        async def pexpire(self, *args: object) -> None:
            raise NoPermissionError("NOPERM")

    lifecycle = _Lifecycle(no_checkers(), claim_seconds=12.0)
    await lifecycle.job_start({"redis": RefusingRedis(), "job_id": "job-1"})
    assert "job job-1: couldn't reset its queue timer (NoPermissionError)" in caplog.text


# --- Server restarts --------------------------------------------------------------------------


async def test_a_restarted_server_still_reads_finished_results() -> None:
    async with restricted_redis() as url:
        before = await ArqJobRunner.connect(url, TEST_TASKS)
        job = await before.submit("echo", EchoRequest(value=5), owner=ALICE)
        await run_worker(url)
        await before.aclose()  # the server stops

        after = await ArqJobRunner.connect(url, TEST_TASKS)  # and starts again
        try:
            outcome = await after.result(job.job_id, ALICE)
            with pytest.raises(UnknownJobError):  # still only for its owner
                await after.result(job.job_id, BOB)
        finally:
            await after.aclose()
    assert outcome.job.state is JobState.SUCCEEDED
    assert outcome.result == {"value": 5}


async def test_a_job_queued_before_a_restart_still_runs() -> None:
    async with restricted_redis() as url:
        before = await ArqJobRunner.connect(url, TEST_TASKS)
        job = await before.submit("echo", EchoRequest(value=6), owner=ALICE)
        await before.aclose()  # the server stops before any worker ran the job

        after = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            assert (await after.status(job.job_id, ALICE)).state is JobState.QUEUED
            await run_worker(url)
            outcome = await after.result(job.job_id, ALICE)
        finally:
            await after.aclose()
    assert outcome.result == {"value": 6}


# --- Several server copies --------------------------------------------------------------------


async def test_two_server_copies_see_the_same_jobs() -> None:
    async with restricted_redis() as url:
        one = await ArqJobRunner.connect(url, TEST_TASKS)
        two = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await one.submit("echo", EchoRequest(value=8), owner=ALICE)
            assert (await two.status(job.job_id, ALICE)).state is JobState.QUEUED
            await run_worker(url)
            assert (await one.result(job.job_id, ALICE)).result == {"value": 8}
            assert (await two.result(job.job_id, ALICE)).result == {"value": 8}
            with pytest.raises(UnknownJobError):  # the owner check holds on both
                await two.status(job.job_id, BOB)
        finally:
            await one.aclose()
            await two.aclose()


# --- Jobs no worker picks up ------------------------------------------------------------------


async def test_a_job_no_worker_starts_in_time_is_given_up() -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS, queue_limit=timedelta(seconds=1))
        try:
            job = await runner.submit("echo", EchoRequest(value=1))
            assert (await runner.status(job.job_id)).state is JobState.QUEUED
            await asyncio.sleep(1.5)  # no worker is running
            given_up = await runner.status(job.job_id)
            # A worker arriving later skips it rather than running stale work.
            await run_worker(url)
            later = await runner.status(job.job_id)
        finally:
            await runner.aclose()
    for info in (given_up, later):
        assert info.state is JobState.FAILED
        assert info.error is not None and info.error.kind == "timeout"
        assert info.error.message == "no worker picked this job up within 1 second"


# --- Redis unreachable --------------------------------------------------------------------------


async def test_without_redis_the_runner_starts_and_reconnects_by_itself() -> None:
    """Redis refuses the login at first (the user doesn't exist yet), then accepts it."""
    async with restricted_redis():
        admin = Redis.from_url(admin_url(), socket_connect_timeout=5)
        user, password = f"late-{secrets.token_hex(4)}", secrets.token_urlsafe(16)
        url = with_user(admin_url(), user, password)
        runner = await ArqJobRunner.connect(url, TEST_TASKS)  # doesn't raise
        try:
            with pytest.raises(JobsError, match=UNAVAILABLE):
                await runner.submit("echo", EchoRequest(value=1))
            with pytest.raises(JobsError, match=UNAVAILABLE):
                await runner.status("x" * 22)

            rules = (await _acl_rules()).split()
            await admin.execute_command(
                "ACL", "SETUSER", user, "reset", "on", f">{password}", *rules
            )
            job = await runner.submit("echo", EchoRequest(value=2))  # no restart needed
            assert (await runner.status(job.job_id)).state is JobState.QUEUED
        finally:
            await runner.aclose()
            await admin.execute_command("ACL", "DELUSER", user)
            await admin.aclose()


async def _acl_rules() -> str:
    from queue_testing import ACL_RULES

    return ACL_RULES.read_text()
