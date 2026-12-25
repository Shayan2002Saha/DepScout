"""The Phase 3 gate (DS-65): a killed worker's run is resumed by another, with no repeated call.

Real processes, killed for real: agent workers (``gate_worker.py``) on the real queue (Redis, with
the stack's ACL rules), the real store and checkpointer (Postgres) and the real MCP client, against
a fake DepScout MCP server over HTTP that counts every call it receives. One run, three workers:

1. worker A is killed (SIGKILL) while the run's slow tool job (``assess_package``) runs;
2. worker B, once arq's claim on the run has lapsed, resumes it: it polls the same job, calls the
   two quick tools the model asks for, and is killed while the model thinks afterwards;
3. worker C resumes it from its checkpoint and finishes it.

Each tool is called exactly once, and the report is the right one. The run's time budget is
shortened so arq's claim (budget + grace + 10 s) lapses in about 20 seconds instead of 17 minutes.
"""

import asyncio
import os
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from agent_testing import assessment
from arq.connections import create_pool
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp_testing import serving
from queue_testing import restricted_redis
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from worker_testing import Database, database, env_key

from depscout_queue.connection import redis_settings
from depscout_queue.keys import PIPELINE_QUEUE, PIPELINE_TASK
from depscout_queue.serialization import dumps, loads

pytestmark = [pytest.mark.anyio, pytest.mark.postgres, pytest.mark.redis]

WORKER = Path(__file__).with_name("gate_worker.py")
JOB_SECONDS = 3.0  # how long the fake assessment job runs: the first kill lands inside it
RUN_SECONDS = 8  # the budget per try; with the grace, arq's claim lapses after 8 + 1 + 10 s


class FakeDepScout:
    """The tools the run uses, over HTTP; counts the calls that reach each tool."""

    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()
        self.submitted: dict[str, float] = {}

    def server(self) -> FastMCP:
        server = FastMCP("fake DepScout")

        @server.custom_route("/health", methods=["GET"])
        async def health(_: Request) -> Response:
            return JSONResponse({"status": "ok"})

        @server.tool
        def assess_package(name: str, version: str | None = None) -> dict[str, Any]:
            self.calls["assess_package"] += 1
            job_id = f"job-{self.calls['assess_package']}"
            self.submitted[job_id] = time.monotonic()
            return {"job_id": job_id, "kind": "assess_package", "state": "queued"}

        @server.tool
        def get_job_status(job_id: str) -> dict[str, Any]:
            if job_id not in self.submitted:
                raise ToolError("no job with this ID (it may have finished and expired)")
            done = time.monotonic() - self.submitted[job_id] >= JOB_SECONDS
            return {"job_id": job_id, "state": "succeeded" if done else "running"}

        @server.tool
        def get_job_result(job_id: str) -> dict[str, Any]:
            return {"job": {"job_id": job_id}, "result": assessment()}

        @server.tool
        def osv_lookup(name: str, version: str | None = None) -> dict[str, Any]:
            self.calls["osv_lookup"] += 1
            source = "https://osv.dev/list?ecosystem=PyPI&q=demo"
            return {"check": "osv_lookup", "status": "completed", "findings": [],
                    "evidence": [{"source": source, "observation": "1 advisory"}]}  # fmt: skip

        @server.tool
        def list_versions(name: str) -> dict[str, Any]:
            self.calls["list_versions"] += 1
            return {"check": "list_versions", "status": "completed", "findings": [],
                    "data": {"name": name, "total_versions": 1, "truncated": False,
                             "versions": []}}  # fmt: skip

        return server


class Workers:
    """Agent worker processes, each with its own log."""

    def __init__(self, logs: Path, env: dict[str, str]) -> None:
        self.logs, self.env, self.started = logs, env, 0

    def start(self) -> tuple[subprocess.Popen[bytes], Path]:
        self.started += 1
        log = self.logs / f"worker-{self.started}.log"
        with log.open("wb") as out:
            process = subprocess.Popen(  # noqa: S603 - our own script, with this interpreter
                [sys.executable, str(WORKER)], env=self.env, stdout=out, stderr=out
            )
        return process, log


def kill(process: subprocess.Popen[bytes]) -> None:
    process.kill()  # SIGKILL: no cleanup of any kind, as when a container is killed
    process.wait(timeout=10)


async def until(what: str, condition: Callable[[], bool], seconds: float = 90) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for: {what}")
        await asyncio.sleep(0.2)


async def enqueue(url: str, run_id: str) -> None:
    pool = await create_pool(redis_settings(url), job_serializer=dumps, job_deserializer=loads)
    try:
        await pool.enqueue_job(PIPELINE_TASK, run_id, _job_id=run_id, _queue_name=PIPELINE_QUEUE)
    finally:
        await pool.aclose()


def scalar(db: Database, sql: str, **params: Any) -> Any:
    return db.one(sql, **params)[0]


async def test_a_killed_worker_is_resumed_by_another_with_no_repeated_call(
    tmp_path: Path,
) -> None:
    fake = FakeDepScout()
    with database() as db:
        run_id = db.new_run(package="demo", version="1.0")
        async with restricted_redis() as redis_url, serving(fake.server()) as base_url:
            await enqueue(redis_url, str(run_id))
            workers = Workers(tmp_path, {
                **os.environ,
                "DEPSCOUT_DATABASE_URL": db.agent_url,
                "DEPSCOUT_REDIS_URL": redis_url,
                "DEPSCOUT_AUTH_INTERNAL_URL": "http://keycloak.test/auth/realms/depscout",
                "DEPSCOUT_AGENT_CLIENT_SECRET": "gate-secret",
                "DEPSCOUT_RUN_KEY": env_key(),
                "DEPSCOUT_MCP_URL": f"{base_url}/mcp",
                "DEPSCOUT_AGENT_RUN_SECONDS": str(RUN_SECONDS),
                "DEPSCOUT_AGENT_ARQ_GRACE": "1",
                "GATE_THINK_SECONDS": "4",
            })  # fmt: skip

            def step_job() -> bool:
                sql = ("SELECT count(*) FROM job_steps WHERE job_id = :id AND step = 1"
                       " AND tool_job_id IS NOT NULL")  # fmt: skip
                return bool(scalar(db, sql, id=run_id) == 1)

            def results(n: int) -> Callable[[], bool]:
                return lambda: scalar(
                    db, "SELECT count(*) FROM tool_results r JOIN job_steps s ON s.id = r.step_id"
                    " WHERE s.job_id = :id", id=run_id,
                ) == n  # fmt: skip

            def logged(log: Path, text: str) -> Callable[[], bool]:
                return lambda: text in log.read_text(errors="replace")

            def finished() -> bool:
                sql = "SELECT finished_at IS NOT NULL FROM jobs WHERE id = :id"
                return bool(scalar(db, sql, id=run_id))

            # 1. Worker A: killed while the assessment job runs (its ID is stored, no result).
            a, a_log = workers.start()
            await until("worker A to start the assessment job", step_job)
            assert results(0)()
            kill(a)

            # 2. Worker B: resumes once arq's claim lapses; killed while the model thinks, after
            #    the quick tools' results are stored.
            b, b_log = workers.start()
            await until("worker B to resume and call the quick tools", results(3))
            await until("worker B's model to be thinking", logged(b_log, "gate: model thinking"))
            kill(b)

            # 3. Worker C: resumes from the checkpoint and finishes.
            c, c_log = workers.start()
            try:
                await until("worker C to finish the run", finished)
            finally:
                kill(c)

        logs = {name: log.read_text(errors="replace") for name, log in
                (("A", a_log), ("B", b_log), ("C", c_log))}  # fmt: skip
        state = db.one("SELECT state, state_reason FROM jobs WHERE id = :id", id=run_id)
        assert tuple(state) == ("succeeded", None), (tuple(state), logs["C"][-2000:])
        # Exactly one call per step, counted where the calls arrive.
        assert fake.calls == Counter({"assess_package": 1, "osv_lookup": 1, "list_versions": 1})
        steps = db.all("SELECT step, tool, status FROM job_steps WHERE job_id = :id ORDER BY step",
                       id=run_id)  # fmt: skip
        assert [tuple(s) for s in steps] == [
            (1, "assess_package", "completed"),
            (2, "osv_lookup", "completed"),
            (3, "list_versions", "completed"),
        ]
        assert "try 1" in logs["A"] and "try 2" in logs["B"] and "try 3" in logs["C"]
        assert "polling its earlier tool job" in logs["B"]  # the same job, not a new one
        report = db.one("SELECT outcome, floor, claims FROM reports WHERE job_id = :id", id=run_id)
        assert (report.outcome, report.floor) == ("adopt_with_caution", "adopt_with_caution")
        assert [c["source_url"] for c in report.claims] == [
            "https://osv.dev/vulnerability/GHSA-v845-jxx5-vc9f",  # from step 1's result
            "https://osv.dev/list?ecosystem=PyPI&q=demo",  # attached from step 2's result
        ]
        assert scalar(db, "SELECT count(*) FROM langgraph.checkpoints WHERE thread_id = :t",
                      t=str(run_id)) == 0  # fmt: skip
