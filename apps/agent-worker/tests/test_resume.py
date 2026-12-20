"""A resumed run never repeats a tool call (DS-63): the Phase 3 gate, step by step.

A run is killed at each point a worker can die: before a call, right after a slow tool's job was
handed out, while polling that job, after a result was stored, before the checkpoint that
follows, and between two calls of one step. It's then resumed by a second try on the same
database, and every tool call is counted where it arrives: at a fake DepScout MCP server, reached
over the real MCP client. Each step is submitted exactly once.
"""

import contextlib
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar

import httpx2
import pytest
from agent_testing import assessment
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from langchain_core.messages import AIMessage
from worker_testing import Database, Harness, database, harness

from depscout_agent.tools import McpToolRunner, ToolRunner
from depscout_agent_worker.run import assessment_run
from depscout_agent_worker.settings import WorkerSettings
from depscout_llm.testing import ScriptedChatModel, calls, say

pytestmark = [pytest.mark.anyio, pytest.mark.postgres]

TOOLS = ("assess_package", "osv_lookup", "list_versions")


class Crash(BaseException):
    """The worker killed: nothing in the worker or the graph catches it."""


# Once killed, the worker is dead: nothing more of its first try may reach Postgres or DepScout,
# not even a save LangGraph was making at the same moment. Cleared before the resume.
DEAD = [False]

# What a dead worker can no longer do: every write to Postgres (the run's records, LangGraph's
# checkpoints), and every MCP call (PollCrashRunner).
RECORD_WRITES = ("start", "set_state", "save_credential", "step_started", "set_tool_job",
                 "step_finished", "finish", "fail")  # fmt: skip
CHECKPOINT_WRITES = ("aput", "aput_writes", "adelete_thread")


def kill() -> None:
    DEAD[0] = True
    raise Crash


def guard(target: Any, methods: tuple[str, ...]) -> None:
    """Make ``methods`` fail while the worker is dead, as they would in a killed process."""
    for method in methods:
        original = getattr(target, method)

        async def guarded(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
            if DEAD[0]:
                raise Crash
            return await _original(*args, **kwargs)

        setattr(target, method, guarded)


@dataclass
class FakeDepScout:
    """Enough of DepScout's MCP server: one slow tool with jobs, two quick ones; counts calls."""

    calls: Counter[str] = field(default_factory=Counter)
    jobs: dict[str, int] = field(default_factory=dict)  # job ID → polls so far

    def server(self) -> FastMCP:
        server = FastMCP("fake DepScout")

        @server.tool
        def assess_package(name: str, version: str | None = None) -> dict[str, Any]:
            self.calls["assess_package"] += 1
            job_id = f"job-{self.calls['assess_package']}"
            self.jobs[job_id] = 0
            return {"job_id": job_id, "kind": "assess_package", "state": "queued"}

        @server.tool
        def osv_lookup(name: str, version: str | None = None) -> dict[str, Any]:
            self.calls["osv_lookup"] += 1
            return {"check": "osv_lookup", "status": "completed", "advisories": []}

        @server.tool
        def list_versions(name: str) -> dict[str, Any]:
            self.calls["list_versions"] += 1
            return {"check": "list_versions", "versions": ["1.26.5", "2.2.3"]}

        @server.tool
        def get_job_status(job_id: str) -> dict[str, Any]:
            if job_id not in self.jobs:  # expired, or its worker gave up on it
                raise ToolError("no job with this ID (it may have finished and expired)")
            self.jobs[job_id] += 1
            state = "succeeded" if self.jobs[job_id] >= 2 else "running"
            return {"job_id": job_id, "state": state}

        @server.tool
        def get_job_result(job_id: str) -> dict[str, Any]:
            return {"job": {"job_id": job_id}, "result": assessment()}

        return server


def script() -> ScriptedChatModel:
    """Plan two quick tools in one answer (steps 2 and 3), then report."""
    report = {"outcome": "adopt_with_caution", "summary": "S.", "claims": [
        {"statement": "c", "step": 2}, {"statement": "d", "step": 3}]}  # fmt: skip
    plan: AIMessage = calls(
        ("osv_lookup", {"name": "urllib3"}), ("list_versions", {"name": "urllib3"})
    )
    return ScriptedChatModel(answers=[plan, say("."), calls(("submit_report", report))])


@dataclass
class World:
    db: Database
    h: Harness
    depscout: FakeDepScout
    run_id: uuid.UUID


class PollCrashRunner(McpToolRunner):
    """The real client, killed (once, if armed) at the first poll of a job."""

    armed: ClassVar[list[bool]] = [False]

    async def _call(self, session: Any, name: str, arguments: dict[str, Any]) -> Any:
        if DEAD[0]:
            raise Crash
        if name == "get_job_status" and self.armed[0]:
            self.armed[0] = False
            kill()
        return await super()._call(session, name, arguments)


@pytest.fixture
def db() -> Iterator[Database]:
    with database() as created:
        yield created


@contextlib.asynccontextmanager
async def world(db: Database) -> AsyncIterator[World]:
    depscout = FakeDepScout()
    app = depscout.server().http_app(stateless_http=True)

    def factory(_: WorkerSettings, token: Callable[[], Awaitable[str]]) -> ToolRunner:
        transport = httpx2.ASGITransport(app=app)
        return PollCrashRunner("http://mcp-server/mcp", token, transport=transport,
                               poll_seconds=0.01)  # fmt: skip

    async with (
        app.router.lifespan_context(app),
        harness(db, script(), None, runner_factory=factory) as h,
    ):
        DEAD[0] = False
        PollCrashRunner.armed[0] = False
        guard(h.context.records, RECORD_WRITES)
        guard(h.context.checkpointer, CHECKPOINT_WRITES)
        yield World(db, h, depscout, db.new_run())


def innermost(error: BaseException) -> BaseException:
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return error


async def killed(w: World) -> None:
    """The first try dies where the test armed a ``Crash``."""
    try:
        await assessment_run({"context": w.h.context, "job_try": 1}, str(w.run_id))
    except BaseException as died:  # the kill may come wrapped in a group
        assert isinstance(innermost(died), Crash), died  # killed where intended
    else:
        pytest.fail("the first try wasn't killed")
    finally:
        DEAD[0] = False  # the resume is a new worker


async def killed_then_resumed(w: World) -> str:
    """The first try dies; the second resumes it to the end."""
    await killed(w)
    return await assessment_run({"context": w.h.context, "job_try": 2}, str(w.run_id))


def crash_after(target: Any, method: str, when: Callable[..., bool]) -> None:
    """Make ``target.method`` kill the worker once, right after it ran, if ``when`` holds."""
    original = getattr(target, method)
    armed = [True]

    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        if armed[0] and when(*args, **kwargs):
            armed[0] = False
            kill()
        return result

    setattr(target, method, wrapper)


def crash_before(target: Any, methods: tuple[str, ...], when: Callable[[], bool]) -> None:
    """Make the first of ``methods`` called while ``when`` holds kill the worker, before it runs
    (here: before LangGraph saves anything of the node that just ran)."""
    armed = [True]
    for method in methods:
        original = getattr(target, method)

        async def wrapper(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
            if armed[0] and when():
                armed[0] = False
                kill()
            return await _original(*args, **kwargs)

        setattr(target, method, wrapper)


def assert_each_step_called_once(w: World, outcome: str) -> None:
    assert outcome == "succeeded"
    assert w.depscout.calls == Counter({t: 1 for t in TOOLS}), w.depscout.calls
    steps = w.db.all(
        "SELECT step, tool, status FROM job_steps WHERE job_id = :id ORDER BY step", id=w.run_id
    )
    assert [tuple(s) for s in steps] == [
        (1, "assess_package", "completed"),
        (2, "osv_lookup", "completed"),
        (3, "list_versions", "completed"),
    ]
    results = w.db.one(
        "SELECT count(*) FROM tool_results r JOIN job_steps s ON s.id = r.step_id"
        " WHERE s.job_id = :id",
        id=w.run_id,
    )
    assert results[0] == 3  # one result per step, written once


async def test_killed_before_the_call(db: Database) -> None:
    async with world(db) as w:
        # The step's row is written, then the worker dies before DepScout hears of it.
        crash_after(w.h.context.records, "step_started", lambda *a: a[1] == 1)
        outcome = await killed_then_resumed(w)
    assert_each_step_called_once(w, outcome)


async def test_killed_right_after_the_job_was_handed_out(db: Database) -> None:
    async with world(db) as w:
        crash_after(w.h.context.records, "set_tool_job", lambda *a: True)
        outcome = await killed_then_resumed(w)
        stored = db.one("SELECT tool_job_id FROM job_steps WHERE job_id = :id AND step = 1",
                        id=w.run_id)  # fmt: skip
    assert_each_step_called_once(w, outcome)
    assert stored[0] == "job-1"  # the same job, polled to its end by the second try


async def test_killed_while_polling_the_job(db: Database) -> None:
    async with world(db) as w:
        PollCrashRunner.armed[0] = True
        outcome = await killed_then_resumed(w)
    assert_each_step_called_once(w, outcome)
    assert w.depscout.jobs["job-1"] >= 2  # polled again by the resumed try


async def test_killed_after_a_result_was_stored(db: Database) -> None:
    async with world(db) as w:
        # Step 2's result is in Postgres; the worker dies before step 3 and the checkpoint.
        crash_after(w.h.context.records, "step_finished", lambda *a: a[1].data
                    and a[1].data.get("check") == "osv_lookup")  # fmt: skip
        outcome = await killed_then_resumed(w)
    assert_each_step_called_once(w, outcome)


async def test_killed_before_the_checkpoint(db: Database) -> None:
    async with world(db) as w:
        # Both of the plan's tool calls are stored; the worker dies while LangGraph saves the
        # execute node, so the resumed try runs that node again from the plan's checkpoint.
        finished: list[int] = []
        records = w.h.context.records
        original = records.step_finished

        async def counting(step_id: int, result: Any) -> None:
            await original(step_id, result)
            finished.append(step_id)

        records.step_finished = counting  # type: ignore[method-assign]
        saver = w.h.context.checkpointer
        crash_before(saver, ("aput", "aput_writes"), lambda: len(finished) == 3)
        outcome = await killed_then_resumed(w)
    assert_each_step_called_once(w, outcome)


async def test_killed_between_two_calls_of_one_step(db: Database) -> None:
    async with world(db) as w:
        crash_after(w.h.context.records, "step_started", lambda *a: a[1] == 3)
        outcome = await killed_then_resumed(w)
    assert_each_step_called_once(w, outcome)


async def test_a_job_gone_by_the_resume_is_submitted_once_more(db: Database) -> None:
    async with world(db) as w:
        crash_after(w.h.context.records, "set_tool_job", lambda *a: True)
        await killed(w)
        w.depscout.jobs.clear()  # expired before the resume polled it
        outcome = await assessment_run({"context": w.h.context, "job_try": 2}, str(w.run_id))
        stored = db.one("SELECT tool_job_id FROM job_steps WHERE job_id = :id AND step = 1",
                        id=w.run_id)  # fmt: skip
    assert outcome == "succeeded"
    assert w.depscout.calls["assess_package"] == 2  # the gone job, and its replacement
    assert stored[0] == "job-2"  # the step's row names the job that gave its result


async def test_a_stored_failure_is_returned_not_retried(db: Database) -> None:
    async with world(db) as w:
        crash_after(w.h.context.records, "step_finished", lambda *a: a[1].data
                    and a[1].data.get("check") == "osv_lookup")  # fmt: skip
        await killed(w)
        # Pretend step 2 had failed at the tool: the resumed try must keep that answer.
        with db.owner.begin() as c:
            c.exec_driver_sql(
                "UPDATE job_steps SET status = 'failed', error = 'OSV unreachable'"
                " WHERE job_id = %(id)s AND step = 2",
                {"id": w.run_id},
            )
        await assessment_run({"context": w.h.context, "job_try": 2}, str(w.run_id))
    assert w.depscout.calls["osv_lookup"] == 1
