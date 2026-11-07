import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from core_testing import Artifact as FakeArtifact
from core_testing import FakeSleep, Release, RoutedServer, Scenario, wheel
from pydantic import BaseModel, ValidationError

from depscout_core.jobs import (
    Identity,
    InMemoryJobRunner,
    JobRequest,
    JobState,
    RunnerFullError,
    UnknownJobError,
    get_job_result,
    get_job_status,
    may_see,
)
from depscout_core.registry.diff import DiffRequest, diff_versions
from depscout_core.registry.pypi import PyPIClient

pytestmark = pytest.mark.anyio


class Answer(BaseModel):
    value: int


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


async def wait_for(runner: InMemoryJobRunner, job_id: str, *states: JobState) -> JobState:
    for _ in range(500):
        state = (await runner.status(job_id)).state
        if state in states:
            return state
        await asyncio.sleep(0.01)
    raise AssertionError(f"job never reached {states}")


def held(release: asyncio.Event, value: int = 42) -> Callable[[], Awaitable[Answer]]:
    async def work() -> Answer:
        await release.wait()
        return Answer(value=value)

    return work


# --- The normal path ------------------------------------------------------------------------


async def test_submit_returns_at_once_then_poll_until_done() -> None:
    runner = InMemoryJobRunner()
    release = asyncio.Event()
    job = await runner.submit("demo_check", held(release))
    assert job.state is JobState.QUEUED  # returned before the work even started
    assert await wait_for(runner, job.job_id, JobState.RUNNING) is JobState.RUNNING
    assert (await runner.result(job.job_id)).result is None  # not finished yet
    release.set()
    await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    outcome = await runner.result(job.job_id)
    assert outcome.result == {"value": 42}
    assert outcome.job.started_at is not None and outcome.job.finished_at is not None
    assert outcome.job.expires_at is not None and outcome.job.error is None


async def test_the_tool_functions_wrap_the_runner() -> None:
    runner = InMemoryJobRunner()
    release = asyncio.Event()
    release.set()
    job = await runner.submit("demo_check", held(release, 7))
    await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    request = JobRequest(job_id=job.job_id)
    assert (await get_job_status(runner, request)).state is JobState.SUCCEEDED
    assert (await get_job_result(runner, request)).result == {"value": 7}


async def test_job_ids_are_unique_and_unguessable() -> None:
    runner = InMemoryJobRunner()
    release = asyncio.Event()
    ids = {(await runner.submit("x", held(release))).job_id for _ in range(50)}
    assert len(ids) == 50
    assert all(len(job_id) >= 20 for job_id in ids)
    await runner.aclose()


# --- Failures ---------------------------------------------------------------------------------


async def test_slow_job_times_out_and_its_work_is_cancelled() -> None:
    runner = InMemoryJobRunner(timeout=0.1)
    cancelled = asyncio.Event()

    async def slow() -> Answer:
        try:
            await asyncio.sleep(30)
        finally:
            cancelled.set()
        return Answer(value=0)

    job = await runner.submit("slow_check", slow)
    await wait_for(runner, job.job_id, JobState.FAILED)
    info = await runner.status(job.job_id)
    assert info.error is not None and info.error.kind == "timeout"
    assert cancelled.is_set()


async def test_crash_is_a_failed_job_without_leaking_the_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runner = InMemoryJobRunner()

    async def crash() -> Answer:
        raise ValueError("text from /home/someone/secret-package/setup.py")

    with caplog.at_level(logging.ERROR, logger="depscout_core.jobs"):
        job = await runner.submit("buggy_check", crash)
        await wait_for(runner, job.job_id, JobState.FAILED)
    info = await runner.status(job.job_id)
    assert info.error is not None
    assert info.error.kind == "error"
    assert info.error.message == "internal error (ValueError)"
    assert "secret-package" not in info.error.message
    assert "secret-package" in caplog.text  # the details go to the log (stderr) instead


async def test_unknown_or_malformed_job_ids() -> None:
    runner = InMemoryJobRunner()
    with pytest.raises(UnknownJobError, match="may have finished and expired"):
        await runner.status("a" * 22)
    with pytest.raises(ValidationError):
        JobRequest(job_id="../../etc/passwd")


async def test_shutdown_cancels_unfinished_jobs() -> None:
    runner = InMemoryJobRunner()
    job = await runner.submit("x", held(asyncio.Event()))
    await wait_for(runner, job.job_id, JobState.RUNNING)
    await runner.aclose()
    info = await runner.status(job.job_id)
    assert info.state is JobState.FAILED
    assert info.error is not None and info.error.kind == "shutdown"


# --- Limits -----------------------------------------------------------------------------------


async def test_concurrency_limit_queues_extra_jobs() -> None:
    runner = InMemoryJobRunner(concurrency=1)
    first_release, second_release = asyncio.Event(), asyncio.Event()
    first = await runner.submit("a", held(first_release))
    second = await runner.submit("b", held(second_release))
    await wait_for(runner, first.job_id, JobState.RUNNING)
    await asyncio.sleep(0.05)
    assert (await runner.status(second.job_id)).state is JobState.QUEUED
    first_release.set()
    second_release.set()
    await wait_for(runner, second.job_id, JobState.SUCCEEDED)


async def test_too_many_unfinished_jobs_are_refused() -> None:
    runner = InMemoryJobRunner(max_jobs=2)
    release = asyncio.Event()
    jobs = [await runner.submit("x", held(release)) for _ in range(2)]
    with pytest.raises(RunnerFullError):
        await runner.submit("x", held(release))
    release.set()
    for job in jobs:
        await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    await runner.submit("x", held(release))  # room again once jobs have finished


async def test_finished_jobs_expire_but_running_ones_never_do() -> None:
    clock = Clock()
    runner = InMemoryJobRunner(ttl=60, now=clock)
    done_release, running_release = asyncio.Event(), asyncio.Event()
    done_release.set()
    done = await runner.submit("done", held(done_release))
    running = await runner.submit("running", held(running_release))
    await wait_for(runner, done.job_id, JobState.SUCCEEDED)
    clock.now += timedelta(seconds=59)
    assert (await runner.status(done.job_id)).state is JobState.SUCCEEDED
    clock.now += timedelta(seconds=2)
    with pytest.raises(UnknownJobError):
        await runner.status(done.job_id)
    assert (await runner.status(running.job_id)).state is JobState.RUNNING
    await runner.aclose()


@pytest.mark.parametrize(
    "kwargs", [{"timeout": 0}, {"ttl": -1}, {"max_jobs": 0}, {"concurrency": 0}]
)
def test_limits_must_be_positive(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        InMemoryJobRunner(**kwargs)


# --- A real check through the runner --------------------------------------------------------


async def test_diff_versions_runs_as_a_job() -> None:
    files = {"demo/__init__.py": b"x = 1\n"}
    scenario = Scenario(
        [
            Release("1.0", [FakeArtifact(wheel("1.0", files))]),
            Release("1.1", [FakeArtifact(wheel("1.1", {**files, "demo/new.py": b"y = 2\n"}))]),
        ]
    )
    server = RoutedServer(scenario.routes())
    runner = InMemoryJobRunner()
    async with server.fetcher(FakeSleep()) as fetcher:
        client = PyPIClient(fetcher)
        job = await runner.submit(
            "diff_versions",
            lambda: diff_versions(client, DiffRequest(name="demo", to_version="1.1")),
        )
        await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    outcome = await runner.result(job.job_id)
    assert outcome.result is not None
    assert outcome.result["status"] == "completed"
    assert outcome.result["data"]["added"] == 1


# --- Who may see a job ----------------------------------------------------------------------

ALICE = Identity(subject="alice", teams=frozenset({"dev"}))
BOB = Identity(subject="bob", teams=frozenset({"dev"}))  # same team, not an admin
DEV_ADMIN = Identity(subject="carol", teams=frozenset({"dev"}), admin_of=frozenset({"dev"}))
OPS_ADMIN = Identity(subject="dave", teams=frozenset({"ops"}), admin_of=frozenset({"ops"}))
OUTSIDER = Identity(subject="erin")


@pytest.mark.parametrize(
    ("caller", "allowed"),
    [
        (ALICE, True),  # the owner
        (Identity(subject="alice"), True),  # the owner, whatever their teams now
        (DEV_ADMIN, True),  # an admin of the owner's team
        (BOB, False),  # a teammate who isn't an admin
        (OPS_ADMIN, False),  # an admin of another team
        (OUTSIDER, False),
        (None, False),  # no login
    ],
)
def test_who_may_see_a_job(caller: Identity | None, allowed: bool) -> None:
    assert may_see(ALICE, caller) is allowed


def test_a_job_without_an_owner_is_visible_to_all() -> None:
    """Submitted without a login (stdio): there is no one to protect it for."""
    assert may_see(None, None) and may_see(None, OUTSIDER)


async def test_someone_elses_job_looks_like_no_job() -> None:
    runner = InMemoryJobRunner()
    job = await runner.submit("demo_check", held(asyncio.Event()), owner=ALICE)
    assert (await runner.status(job.job_id, ALICE)).job_id == job.job_id
    assert (await runner.result(job.job_id, DEV_ADMIN)).job.job_id == job.job_id
    with pytest.raises(UnknownJobError) as stranger:
        await runner.status(job.job_id, BOB)
    with pytest.raises(UnknownJobError) as missing:
        await runner.status("x" * 22, BOB)
    assert str(stranger.value) == str(missing.value)  # nothing tells them the ID is in use
    with pytest.raises(UnknownJobError):
        await runner.result(job.job_id, OUTSIDER)
    with pytest.raises(UnknownJobError):
        await get_job_result(runner, JobRequest(job_id=job.job_id), None)
    await runner.aclose()
