"""A run queued as the App API queues it, taken by an agent worker (DS-62): real Redis (with the
stack's ACL rules) and real Postgres."""

import contextlib
from collections.abc import AsyncIterator

import pytest
from agent_testing import FakeRunner, assessment
from arq.connections import create_pool
from queue_testing import restricted_redis
from worker_testing import database, harness, script, settings

from depscout_agent_worker.__main__ import build_worker
from depscout_agent_worker.run import WorkerContext
from depscout_agent_worker.settings import WorkerSettings
from depscout_queue.connection import redis_settings
from depscout_queue.keys import PIPELINE_QUEUE, PIPELINE_TASK
from depscout_queue.serialization import dumps, loads

pytestmark = pytest.mark.anyio


@pytest.mark.postgres
@pytest.mark.redis
async def test_a_queued_run_is_taken_from_the_pipeline_queue_and_finished() -> None:
    with database() as db:
        run_id = db.new_run()
        fake = FakeRunner(results={"assess_package": assessment()})
        async with restricted_redis() as url, harness(db, script(), fake) as h:
            pool = await create_pool(
                redis_settings(url), job_serializer=dumps, job_deserializer=loads
            )
            try:
                await pool.enqueue_job(
                    PIPELINE_TASK, str(run_id), _job_id=str(run_id), _queue_name=PIPELINE_QUEUE
                )
            finally:
                await pool.aclose()

            @contextlib.asynccontextmanager
            async def context(_: WorkerSettings) -> AsyncIterator[WorkerContext]:
                yield h.context

            settings = WorkerSettings(**{**h.context.settings.__dict__, "redis_url": url})
            worker = build_worker(settings, context, burst=True, handle_signals=False)
            try:
                await worker.main()
            finally:
                await worker.close()
            assert (worker.jobs_complete, worker.jobs_failed) == (1, 0)
        assert db.one("SELECT state FROM jobs WHERE id = :id", id=run_id)[0] == "succeeded"


def test_a_killed_workers_run_waits_only_for_the_runs_own_timeout() -> None:
    # arq claims every job for its worker's longest task timeout + 10 s. The Test-connection task
    # (DS-85) must not lengthen that: a killed worker's run is taken over after the run's own
    # budget, grace and 10 s (DS-65), however the worker's other tasks are set (DS-86).
    worker = build_worker(settings(run_seconds=8, arq_grace=1), handle_signals=False)
    assert worker.in_progress_timeout_s == 8 + 1 + 10
