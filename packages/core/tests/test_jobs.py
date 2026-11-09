import asyncio
import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from core_testing import Artifact as FakeArtifact
from core_testing import FakeSleep, Release, RoutedServer, Scenario, wheel
from pydantic import BaseModel, ValidationError

from depscout_core.assessment.assess import Checkers
from depscout_core.github import GitHubClient
from depscout_core.jobs import (
    Identity,
    InMemoryJobRunner,
    InvalidRequestError,
    JobRequest,
    JobState,
    RunnerFullError,
    Task,
    TooManyJobsError,
    UnknownJobError,
    UnknownTaskError,
    get_job_result,
    get_job_status,
    may_see,
)
from depscout_core.models import StrictModel
from depscout_core.registry.diff import DiffRequest
from depscout_core.registry.pypi import PyPIClient
from depscout_core.tasks import TASKS
from depscout_core.vuln.osv import OsvClient

pytestmark = pytest.mark.anyio


class Answer(BaseModel):
    value: int


class HeldRequest(StrictModel):
    gate: str = "default"  # the job finishes once its gate is opened
    value: int = 42


class NoRequest(StrictModel):
    pass


class Gates:
    """The test tasks' context: named gates a test opens to let jobs finish."""

    def __init__(self) -> None:
        self.events: defaultdict[str, asyncio.Event] = defaultdict(asyncio.Event)
        self.cancelled = asyncio.Event()

    def open(self, name: str = "default") -> None:
        self.events[name].set()


async def _held(gates: Gates, request: HeldRequest) -> Answer:
    await gates.events[request.gate].wait()
    return Answer(value=request.value)


async def _slow(gates: Gates, request: NoRequest) -> Answer:
    try:
        await asyncio.sleep(30)
    finally:
        gates.cancelled.set()
    return Answer(value=0)


async def _crash(gates: Gates, request: NoRequest) -> Answer:
    raise ValueError("text from /home/someone/secret-package/setup.py")


TEST_TASKS: dict[str, Task[Gates]] = {
    "held": Task(HeldRequest, _held),
    "slow": Task(NoRequest, _slow),
    "crash": Task(NoRequest, _crash),
}


def runner_with(**limits: Any) -> tuple[InMemoryJobRunner[Gates], Gates]:
    gates = Gates()
    return InMemoryJobRunner(gates, TEST_TASKS, **limits), gates


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


async def wait_for(runner: InMemoryJobRunner[Any], job_id: str, *states: JobState) -> JobState:
    for _ in range(500):
        state = (await runner.status(job_id)).state
        if state in states:
            return state
        await asyncio.sleep(0.01)
    raise AssertionError(f"job never reached {states}")


# --- The normal path ------------------------------------------------------------------------


async def test_submit_returns_at_once_then_poll_until_done() -> None:
    runner, gates = runner_with()
    job = await runner.submit("held", HeldRequest())
    assert job.state is JobState.QUEUED  # returned before the work even started
    assert job.kind == "held"  # the task's name
    assert await wait_for(runner, job.job_id, JobState.RUNNING) is JobState.RUNNING
    assert (await runner.result(job.job_id)).result is None  # not finished yet
    gates.open()
    await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    outcome = await runner.result(job.job_id)
    assert outcome.result == {"value": 42}
    assert outcome.job.started_at is not None and outcome.job.finished_at is not None
    assert outcome.job.expires_at is not None and outcome.job.error is None


async def test_the_tool_functions_wrap_the_runner() -> None:
    runner, gates = runner_with()
    gates.open()
    job = await runner.submit("held", HeldRequest(value=7))
    await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    request = JobRequest(job_id=job.job_id)
    assert (await get_job_status(runner, request)).state is JobState.SUCCEEDED
    assert (await get_job_result(runner, request)).result == {"value": 7}


async def test_job_ids_are_unique_and_unguessable() -> None:
    runner, _ = runner_with()
    ids = {(await runner.submit("held", HeldRequest())).job_id for _ in range(50)}
    assert len(ids) == 50
    assert all(len(job_id) >= 20 for job_id in ids)
    await runner.aclose()


# --- Jobs are data --------------------------------------------------------------------------


async def test_an_unknown_task_is_refused() -> None:
    runner, _ = runner_with()
    with pytest.raises(UnknownTaskError, match="no task named 'rm_rf'"):
        await runner.submit("rm_rf", NoRequest())


class Unrelated(BaseModel):
    colour: str


async def test_a_request_with_unknown_fields_is_refused() -> None:
    runner, _ = runner_with()
    with pytest.raises(InvalidRequestError, match="doesn't fit task 'held'"):
        await runner.submit("held", Unrelated(colour="red"))


async def test_what_counts_is_the_json_not_the_python_class() -> None:
    """{"value": 1} is a valid HeldRequest, whatever model produced it."""
    runner, _ = runner_with()
    job = await runner.submit("held", Answer(value=1))
    assert job.kind == "held"
    await runner.aclose()


async def test_a_value_of_the_wrong_kind_is_refused() -> None:
    class BadValue(BaseModel):
        value: str

    runner, _ = runner_with()
    with pytest.raises(InvalidRequestError):
        await runner.submit("held", BadValue(value="not a number"))


async def test_the_request_goes_through_json() -> None:
    """The runner validates the request from its JSON, as a worker in another process would."""
    runner, gates = runner_with()
    gates.open()

    class Looser(BaseModel):
        gate: str
        value: str  # a string here, but the task's model says int

    job = await runner.submit("held", Looser(gate="default", value="5"))
    await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    assert (await runner.result(job.job_id)).result == {"value": 5}


# --- Failures ---------------------------------------------------------------------------------


async def test_slow_job_times_out_and_its_work_is_cancelled() -> None:
    runner, gates = runner_with(timeout=0.1)
    job = await runner.submit("slow", NoRequest())
    await wait_for(runner, job.job_id, JobState.FAILED)
    info = await runner.status(job.job_id)
    assert info.error is not None and info.error.kind == "timeout"
    assert gates.cancelled.is_set()


async def test_crash_is_a_failed_job_without_leaking_the_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runner, _ = runner_with()
    with caplog.at_level(logging.ERROR, logger="depscout_core.jobs"):
        job = await runner.submit("crash", NoRequest())
        await wait_for(runner, job.job_id, JobState.FAILED)
    info = await runner.status(job.job_id)
    assert info.error is not None
    assert info.error.kind == "error"
    assert info.error.message == "internal error (ValueError)"
    assert "secret-package" not in info.error.message
    assert "secret-package" in caplog.text  # the details go to the log (stderr) instead


async def test_unknown_or_malformed_job_ids() -> None:
    runner, _ = runner_with()
    with pytest.raises(UnknownJobError, match="may have finished and expired"):
        await runner.status("a" * 22)
    with pytest.raises(ValidationError):
        JobRequest(job_id="../../etc/passwd")


async def test_shutdown_cancels_unfinished_jobs() -> None:
    runner, _ = runner_with()
    job = await runner.submit("held", HeldRequest(gate="never"))
    await wait_for(runner, job.job_id, JobState.RUNNING)
    await runner.aclose()
    info = await runner.status(job.job_id)
    assert info.state is JobState.FAILED
    assert info.error is not None and info.error.kind == "shutdown"


# --- Limits -----------------------------------------------------------------------------------


async def test_concurrency_limit_queues_extra_jobs() -> None:
    runner, gates = runner_with(concurrency=1)
    first = await runner.submit("held", HeldRequest(gate="first"))
    second = await runner.submit("held", HeldRequest(gate="second"))
    await wait_for(runner, first.job_id, JobState.RUNNING)
    await asyncio.sleep(0.05)
    assert (await runner.status(second.job_id)).state is JobState.QUEUED
    gates.open("first")
    gates.open("second")
    await wait_for(runner, second.job_id, JobState.SUCCEEDED)


async def test_too_many_unfinished_jobs_are_refused() -> None:
    runner, gates = runner_with(max_jobs=2)
    jobs = [await runner.submit("held", HeldRequest()) for _ in range(2)]
    with pytest.raises(RunnerFullError):
        await runner.submit("held", HeldRequest())
    gates.open()
    for job in jobs:
        await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    await runner.submit("held", HeldRequest())  # room again once jobs have finished


async def test_finished_jobs_expire_but_running_ones_never_do() -> None:
    clock = Clock()
    runner, gates = runner_with(ttl=60, now=clock)
    gates.open("done")
    done = await runner.submit("held", HeldRequest(gate="done"))
    running = await runner.submit("held", HeldRequest(gate="running"))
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
        runner_with(**kwargs)


# --- A real check through the task table ----------------------------------------------------


async def test_diff_versions_runs_as_a_job_from_the_task_table() -> None:
    files = {"demo/__init__.py": b"x = 1\n"}
    scenario = Scenario(
        [
            Release("1.0", [FakeArtifact(wheel("1.0", files))]),
            Release("1.1", [FakeArtifact(wheel("1.1", {**files, "demo/new.py": b"y = 2\n"}))]),
        ]
    )
    server = RoutedServer(scenario.routes())
    async with server.fetcher(FakeSleep()) as fetcher:
        checkers = Checkers(PyPIClient(fetcher), GitHubClient(fetcher), OsvClient(fetcher), None)
        runner = InMemoryJobRunner(checkers, TASKS)
        job = await runner.submit("diff_versions", DiffRequest(name="demo", to_version="1.1"))
        await wait_for(runner, job.job_id, JobState.SUCCEEDED)
    outcome = await runner.result(job.job_id)
    assert outcome.result is not None
    assert outcome.result["status"] == "completed"
    assert outcome.result["data"]["added"] == 1


def test_the_task_table_names_the_slow_tools() -> None:
    assert set(TASKS) == {"diff_versions", "static_scan", "assess_package"}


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
    runner, _ = runner_with()
    job = await runner.submit("held", HeldRequest(gate="never"), owner=ALICE)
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


# --- Unfinished jobs per user (DS-42) ---------------------------------------------------------


async def test_each_user_may_have_only_so_many_unfinished_jobs() -> None:
    runner, gates = runner_with(max_per_owner=2)
    first = await runner.submit("held", HeldRequest(gate="a"), owner=ALICE)
    await runner.submit("held", HeldRequest(gate="b"), owner=ALICE)
    with pytest.raises(TooManyJobsError, match="you already have 2 unfinished jobs"):
        await runner.submit("held", HeldRequest(gate="c"), owner=ALICE)
    # Another user, even a teammate, has their own allowance; so does a caller without a login.
    await runner.submit("held", HeldRequest(gate="c"), owner=BOB)
    await runner.submit("held", HeldRequest(gate="c"))
    gates.open("a")  # one of alice's jobs finishes, and frees a place
    async with asyncio.timeout(5):
        while (await runner.status(first.job_id, ALICE)).state is not JobState.SUCCEEDED:
            await asyncio.sleep(0.01)
    await runner.submit("held", HeldRequest(gate="c"), owner=ALICE)
    await runner.aclose()
