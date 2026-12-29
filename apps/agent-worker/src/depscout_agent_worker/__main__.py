"""Run an agent worker: ``depscout-agent-worker`` (DS-62).

It takes assessment runs from the pipeline queue (``arq:pipeline``), runs each with the model
from ``DEPSCOUT_LLM_*`` and DepScout's tools over MCP as the run's user, and writes everything
to Postgres. It listens on no port. Logs go to stderr; questions, reports and tokens are never
logged. ``DEPSCOUT_AGENT_CONCURRENCY`` sets how many runs at once (default: as many as Ollama
serves at once, ``DEPSCOUT_OLLAMA_PARALLEL``).
"""

import contextlib
import logging
import os
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
from arq.worker import Worker, func
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from depscout_agent_worker.records import RunRecords
from depscout_agent_worker.run import (
    RUN_TRIES,
    WorkerContext,
    assessment_run,
    probe_config,
)
from depscout_agent_worker.settings import SettingsError, WorkerSettings
from depscout_llm.probe import run_probe
from depscout_llm.provider import ModelProvider, provider_from_settings
from depscout_llm.settings import LlmSettings
from depscout_queue.connection import redis_settings
from depscout_queue.keys import PIPELINE_QUEUE, PIPELINE_TASK, PROBE_TASK
from depscout_queue.serialization import dumps, loads
from depscout_queue.worker import quiet_arq_logs
from depscout_store.tables import SCHEMA_LANGGRAPH

logger = logging.getLogger("depscout_agent_worker")

KEEP_RESULT = 3600  # arq's own record of how a run ended; the report is in Postgres

ContextFactory = Callable[[WorkerSettings], AbstractAsyncContextManager[WorkerContext]]


def psycopg_url(url: str) -> str:
    """The address as psycopg itself takes it (SQLAlchemy's ``+psycopg`` suffix removed)."""
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


@contextlib.asynccontextmanager
async def checkpointer(url: str, size: int) -> AsyncIterator[AsyncPostgresSaver]:
    """LangGraph's Postgres checkpointer, keeping its tables in the ``langgraph`` schema only."""
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        psycopg_url(url),
        min_size=1,
        max_size=size,
        open=False,
        kwargs={
            "autocommit": True,  # what the checkpointer expects
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={SCHEMA_LANGGRAPH}",
        },
    )
    await pool.open()
    try:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()  # creates or upgrades its tables; the agent role may, there only
        yield saver
    finally:
        await pool.close()


async def probe(provider: ModelProvider) -> None:
    """The model's Test connection (DS-60), logged at start. A failure doesn't stop the worker:
    Ollama may still be loading, and a run that can't use the model ends on the rules' reasons."""
    result = await run_probe(provider)
    log = logger.info if result.passed else logger.warning
    log(
        "model %s:%s: Test connection %s in %.1f s (%s)",
        result.provider,
        result.model,
        "passed" if result.passed else "FAILED",
        result.seconds,
        result.detail,
    )


@contextlib.asynccontextmanager
async def live_context(settings: WorkerSettings) -> AsyncIterator[WorkerContext]:
    llm = LlmSettings.from_env()
    provider = provider_from_settings(llm)
    records = RunRecords.connect(settings.database_url, pool_size=settings.concurrency + 1)
    try:
        async with (
            checkpointer(settings.database_url, settings.concurrency + 1) as saver,
            httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0)) as http,
        ):
            await probe(provider)
            yield WorkerContext(settings, records, provider, saver, http, llm=llm)
    finally:
        await records.close()


def build_worker(
    settings: WorkerSettings,
    context: ContextFactory = live_context,
    *,
    burst: bool = False,
    handle_signals: bool = True,
    poll_delay: float = 0.5,
) -> Worker:
    """An arq worker for the pipeline queue, reading and writing JSON only (ADR-0003)."""
    quiet_arq_logs()
    stack = contextlib.AsyncExitStack()

    async def startup(ctx: dict[str, Any]) -> None:
        ctx["context"] = await stack.enter_async_context(context(settings))

    async def shutdown(ctx: dict[str, Any]) -> None:
        await stack.aclose()

    # arq's own limit on a try, and its claim on the run (that plus 10 s, which is how long a
    # killed worker's run waits before another worker takes it).
    timeout = settings.run_seconds + settings.arq_grace
    return Worker(
        functions=[
            func(assessment_run, name=PIPELINE_TASK, timeout=timeout, max_tries=RUN_TRIES + 1),
            # Test connection (DS-85): one try; a lost probe is simply asked for again. Its arq
            # timeout is the run's: arq claims every job for its longest task's timeout + 10 s,
            # so a longer one would make a killed worker's run wait longer (DS-86). The probe
            # stops itself after PROBE_SECONDS anyway.
            func(probe_config, name=PROBE_TASK, timeout=timeout, max_tries=1),
        ],
        queue_name=PIPELINE_QUEUE,
        redis_settings=redis_settings(settings.redis_url, settings.redis_ca),
        job_serializer=dumps,
        job_deserializer=loads,
        on_startup=startup,
        on_shutdown=shutdown,
        max_jobs=settings.concurrency,
        max_tries=RUN_TRIES + 1,
        keep_result=KEEP_RESULT,
        log_results=False,
        burst=burst,
        handle_signals=handle_signals,
        poll_delay=poll_delay,
    )


def main() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("DEPSCOUT_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    # A line per HTTP request (each MCP call, each model answer) drowns the runs' own lines.
    for noisy in ("httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        settings = WorkerSettings.from_env()
        LlmSettings.from_env()  # fail now, not at the first run
        worker = build_worker(settings)
    except (SettingsError, ValueError) as error:
        logger.error("can't start: %s", error)
        sys.exit(2)
    logger.info("agent worker starting: %s runs at once", settings.concurrency)
    worker.run()


if __name__ == "__main__":
    main()
