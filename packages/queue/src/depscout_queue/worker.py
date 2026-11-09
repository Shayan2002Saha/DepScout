"""The worker's side of jobs on Redis: arq functions that run tasks from the task table.

Each task becomes one arq function of the same name. It checks the version stamp, validates the
request again from its JSON, runs the task with the worker's own ``Checkers`` inside DepScout's
own time limit, and returns ``{"ok": true, "result": ...}`` or ``{"ok": false, "error": {kind,
message}}``. It never raises for a task's failure, so arq never has to store an exception (and
when arq itself fails a job, ``serialization.dumps`` masks the exception). Task arguments and
results are never logged: arq logs them at INFO, so its job logger is set to WARNING
(``quiet_arq_logs``) and the wrapper logs its own lines.

Every task here downloads and unpacks releases, possibly hostile ones, so each may run at most
twice: arq retries a job only when a worker shut down or died during it, and a second crash is
final.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from arq.constants import job_key_prefix
from arq.worker import Function, Worker, func
from pydantic import ValidationError
from redis.exceptions import RedisError

from depscout_core import __version__
from depscout_core.assessment.assess import Checkers
from depscout_core.jobs import DEFAULT_TTL, Task
from depscout_queue.connection import redis_settings
from depscout_queue.keys import QUEUE_LIMIT, RECORD_TTL, STARTED_PREFIX
from depscout_queue.serialization import dumps, loads

logger = logging.getLogger("depscout_queue.worker")

MAX_TRIES = 2
# Time limits per task (seconds); others get DEFAULT_LIMIT. arq's own limit is a little longer,
# so DepScout's fires first and the job ends with a clear "timeout" rather than arq's.
TIME_LIMITS: Mapping[str, float] = {"assess_package": 600.0}
DEFAULT_LIMIT = 300.0
ARQ_GRACE = 30.0

CheckersFactory = Callable[[], AbstractAsyncContextManager[Checkers]]
TaskFunction = Callable[..., Coroutine[Any, Any, dict[str, Any]]]


def failure(kind: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"kind": kind, "message": message}}


def task_function(name: str, spec: Task[Checkers], limit: float) -> TaskFunction:
    async def run(ctx: dict[str, Any], *, request: Any, version: Any) -> dict[str, Any]:
        job_id = ctx.get("job_id", "?")
        if version != __version__:
            stamp = str(version)[:40]  # read from Redis, so capped
            logger.error("job %s (%s): stamped %r, worker is %s", job_id, name, stamp, __version__)
            return failure("error", "the server and the worker run different DepScout versions")
        try:
            parsed = spec.request_model.model_validate(request)
        except ValidationError:
            logger.error("job %s (%s): the request doesn't fit the task", job_id, name)
            return failure("error", "the job's request doesn't fit its task")
        logger.info("job %s (%s) started, try %s", job_id, name, ctx.get("job_try", 1))
        try:
            async with asyncio.timeout(limit):
                value = await spec.run(ctx["checkers"], parsed)
        except TimeoutError:
            logger.warning("job %s (%s) timed out after %gs", job_id, name, limit)
            return failure("timeout", f"did not finish within {limit:g} seconds")
        except Exception as exc:
            # A check should report problems in its result, so this is a bug. The details go to
            # the log; the job says only what kind of error it was (messages can quote package
            # text).
            logger.exception("job %s (%s) crashed", job_id, name)
            return failure("error", f"internal error ({type(exc).__name__})")
        logger.info("job %s (%s) finished", job_id, name)
        return {"ok": True, "result": value.model_dump(mode="json")}

    run.__qualname__ = name
    return run


def worker_functions(
    tasks: Mapping[str, Task[Checkers]],
    limits: Mapping[str, float] = TIME_LIMITS,
    default_limit: float = DEFAULT_LIMIT,
    grace: float = ARQ_GRACE,
) -> list[Function]:
    functions = []
    for name, spec in tasks.items():
        limit = limits.get(name, default_limit)
        functions.append(
            func(
                task_function(name, spec, limit),
                name=name,
                timeout=limit + grace,
                max_tries=MAX_TRIES,
                keep_result=DEFAULT_TTL,
            )
        )
    return functions


@dataclass
class _Lifecycle:
    checkers: CheckersFactory
    queue_limit: timedelta = QUEUE_LIMIT
    claim_seconds: float = 0.0  # arq's claim on a running job; set once the Worker exists
    stack: contextlib.AsyncExitStack | None = None

    async def startup(self, ctx: dict[str, Any]) -> None:
        self.stack = contextlib.AsyncExitStack()
        ctx["checkers"] = await self.stack.enter_async_context(self.checkers())

    async def shutdown(self, ctx: dict[str, Any]) -> None:
        if self.stack is not None:
            await self.stack.aclose()

    async def job_start(self, ctx: dict[str, Any]) -> None:
        """The queue limit counts waiting, never running.

        When a worker takes a job, arq puts a claim on it for ``claim_seconds``; if the worker
        dies, the job goes back to the queue when that claim lapses, a moment known now. So the
        job's expiry is reset to that moment plus the queue limit: it can't expire while it runs
        (the task's time limits end it first), and after a crash it gets a fresh queue limit for
        its retry; a retry resets it again. arq deletes the job when it finishes, so the timer
        only matters if the worker died. The marker lets the runner say "started, then
        abandoned" rather than "never picked up".
        """
        job_id = ctx["job_id"]
        window = timedelta(seconds=self.claim_seconds) + self.queue_limit
        try:
            await ctx["redis"].pexpire(job_key_prefix + job_id, window)
            await ctx["redis"].set(STARTED_PREFIX + job_id, b"1", ex=RECORD_TTL)
        except RedisError as error:
            # Never fail the job over this: only what happens after a crash depends on it.
            logger.warning(
                "job %s: couldn't reset its queue timer (%s); check Redis's ACL rules",
                job_id,
                type(error).__name__,
            )


def quiet_arq_logs() -> None:
    """arq logs every job's arguments and results at INFO; DepScout logs its own lines instead."""
    logging.getLogger("arq.worker").setLevel(logging.WARNING)
    logging.getLogger("arq.jobs").setLevel(logging.WARNING)


def build_worker(
    url: str,
    tasks: Mapping[str, Task[Checkers]],
    checkers: CheckersFactory,
    *,
    ca_file: str | None = None,
    burst: bool = False,
    handle_signals: bool = True,
    concurrency: int = 4,
    poll_delay: float = 0.5,
    limits: Mapping[str, float] = TIME_LIMITS,
    default_limit: float = DEFAULT_LIMIT,
    grace: float = ARQ_GRACE,
    queue_limit: timedelta = QUEUE_LIMIT,
) -> Worker:
    """An arq worker for DepScout's tasks, reading and writing JSON only."""
    quiet_arq_logs()
    lifecycle = _Lifecycle(checkers, queue_limit)
    worker = Worker(
        functions=worker_functions(tasks, limits, default_limit, grace),
        redis_settings=redis_settings(url, ca_file),
        job_serializer=dumps,
        job_deserializer=loads,
        on_startup=lifecycle.startup,
        on_shutdown=lifecycle.shutdown,
        on_job_start=lifecycle.job_start,
        max_jobs=concurrency,
        max_tries=MAX_TRIES,
        keep_result=DEFAULT_TTL,
        log_results=False,
        burst=burst,
        handle_signals=handle_signals,
        poll_delay=poll_delay,
    )
    # arq's claim on a running job lasts as long as its longest task limit, plus 10 seconds.
    lifecycle.claim_seconds = worker.in_progress_timeout_s
    return worker
