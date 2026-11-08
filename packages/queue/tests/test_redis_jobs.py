"""Jobs on a real Redis: the server's runner queues, a worker runs, results come back as JSON.

Every test runs as a user limited by the stack's ACL rules (queue_testing.restricted_redis), and
the worker runs in this process in burst mode (it stops once the queue is empty).
"""

import asyncio
import os
import pickle
import signal
import sys
from pathlib import Path
from typing import Any

import pytest
from queue_testing import (
    TEST_TASKS,
    EchoRequest,
    SleepRequest,
    admin_url,
    no_checkers,
    restricted_redis,
)
from redis.asyncio import Redis

from depscout_core.jobs import Identity, JobState, UnknownJobError, UnknownTaskError
from depscout_queue import runner as runner_module
from depscout_queue.runner import RECORD_PREFIX, ArqJobRunner
from depscout_queue.worker import build_worker

pytestmark = [pytest.mark.anyio, pytest.mark.redis]

ALICE = Identity(subject="alice", teams=frozenset({"dev"}))
BOB = Identity(subject="bob")


async def run_worker(url: str, **options: Any) -> None:
    """Run a worker until the queue is empty."""
    worker = build_worker(
        url, TEST_TASKS, no_checkers(), burst=True, handle_signals=False, poll_delay=0.05, **options
    )
    try:
        await worker.main()
    finally:
        await worker.close()


async def test_a_job_is_queued_run_by_a_worker_and_read_back() -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("echo", EchoRequest(value=7), owner=ALICE)
            assert job.state is JobState.QUEUED and job.kind == "echo"
            assert (await runner.status(job.job_id, ALICE)).state is JobState.QUEUED
            await run_worker(url)
            outcome = await runner.result(job.job_id, ALICE)
        finally:
            await runner.aclose()
    assert outcome.job.state is JobState.SUCCEEDED
    assert outcome.result == {"value": 7}
    assert outcome.job.started_at is not None and outcome.job.finished_at is not None
    assert outcome.job.expires_at is not None and outcome.job.error is None


async def test_someone_elses_job_looks_like_no_job() -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("echo", EchoRequest(value=1), owner=ALICE)
            with pytest.raises(UnknownJobError) as theirs:
                await runner.status(job.job_id, BOB)
            with pytest.raises(UnknownJobError) as missing:
                await runner.status("x" * 22, BOB)
            assert str(theirs.value) == str(missing.value)
            with pytest.raises(UnknownTaskError):
                await runner.submit("rm_rf", EchoRequest(value=1))
        finally:
            await runner.aclose()


async def test_a_crash_is_a_failed_job_without_the_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("crash", EchoRequest(value=1))
            await run_worker(url)
            info = await runner.status(job.job_id)
        finally:
            await runner.aclose()
    assert info.state is JobState.FAILED
    assert info.error is not None and info.error.kind == "error"
    assert info.error.message == "internal error (ValueError)"
    assert "secret-package" in caplog.text  # the details go to the log only


async def test_a_task_over_its_time_limit_fails_as_a_timeout() -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("sleep", SleepRequest(seconds=5))
            await run_worker(url, limits={"sleep": 0.2})
            info = await runner.status(job.job_id)
        finally:
            await runner.aclose()
    assert info.state is JobState.FAILED
    assert info.error is not None and info.error.kind == "timeout"


async def test_a_worker_of_another_version_refuses_the_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            monkeypatch.setattr(runner_module, "__version__", "0.0.0-older")
            job = await runner.submit("echo", EchoRequest(value=1))
            monkeypatch.undo()
            await run_worker(url)
            info = await runner.status(job.job_id)
        finally:
            await runner.aclose()
    assert info.state is JobState.FAILED
    assert info.error is not None and "different DepScout versions" in info.error.message


async def test_too_many_tries_are_reported_masked() -> None:
    """arq's own failure (an exception object) is stored as DepScout's {kind, message}."""
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("echo", EchoRequest(value=1))
            # As if the job had already been tried twice: delete it and queue it as try 3.
            pool = runner._pool
            await pool.delete(f"arq:job:{job.job_id}")
            await pool.zrem("arq:queue", job.job_id)
            await pool.enqueue_job(
                "echo", _job_id=job.job_id, _job_try=3, request={"value": 1}, version="0.0.1"
            )
            await run_worker(url)
            info = await runner.status(job.job_id)
        finally:
            await runner.aclose()
    assert info.state is JobState.FAILED
    assert info.error is not None
    assert (info.error.kind, info.error.message) == ("error", "gave up after too many tries")


async def test_a_planted_pickle_is_never_unpickled(tmp_path: Path) -> None:
    """Someone with write access to Redis plants a pickled result; reading it runs nothing."""

    class Exploit:
        def __reduce__(self) -> tuple[object, tuple[str]]:
            return (Path.touch, (str(tmp_path / "pwned"),))

    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("echo", EchoRequest(value=1))
            planted = Redis.from_url(url)
            await planted.set(f"arq:result:{job.job_id}", pickle.dumps(Exploit()))
            await planted.aclose()
            with pytest.raises(Exception):  # noqa: B017 - what matters is that nothing ran
                await runner.status(job.job_id)
        finally:
            await runner.aclose()
    assert not (tmp_path / "pwned").exists()


async def test_the_record_and_the_queue_use_only_depscout_keys() -> None:
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("echo", EchoRequest(value=1), owner=ALICE)
            await run_worker(url)
            admin = Redis.from_url(admin_url())  # KEYS isn't allowed to DepScout's own user
            keys = sorted(k.decode() for k in await admin.keys("*"))
            await admin.aclose()
        finally:
            await runner.aclose()
    assert f"{RECORD_PREFIX}{job.job_id}" in keys
    assert all(key.startswith(("arq:", "depscout:")) for key in keys)


WORKER_SCRIPT = """
import sys
sys.path[:0] = {paths!r}
from queue_testing import TEST_TASKS, no_checkers
from depscout_queue.worker import build_worker
build_worker({url!r}, TEST_TASKS, no_checkers(), default_limit=1.0, grace=1.0,
             poll_delay=0.05).run()
"""


async def test_a_job_from_a_worker_that_died_is_run_again() -> None:
    """arq delivers at least once: a job whose worker was killed mid-run is run by another."""
    async with restricted_redis() as url:
        runner = await ArqJobRunner.connect(url, TEST_TASKS)
        try:
            job = await runner.submit("sleep", SleepRequest(seconds=0.5))
            paths = [str(Path(__file__).parent), *sys.path]
            first = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                WORKER_SCRIPT.format(paths=paths, url=url),
                env={**os.environ},
                stderr=asyncio.subprocess.DEVNULL,
            )
            for _ in range(200):
                if (await runner.status(job.job_id)).state is JobState.RUNNING:
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("the first worker never started the job")
            first.send_signal(signal.SIGKILL)  # dies without a word
            await first.wait()
            assert (
                await runner.status(job.job_id)
            ).state is JobState.RUNNING  # as far as arq knows
            # Once the dead worker's claim expires (arq waits for the longest time limit among its
            # tasks, plus grace, plus 10 s), another worker runs it.
            async with asyncio.timeout(30):
                while (await runner.status(job.job_id)).state is not JobState.SUCCEEDED:
                    await run_worker(url, default_limit=1.0, grace=1.0)
                    await asyncio.sleep(0.5)
        finally:
            await runner.aclose()
