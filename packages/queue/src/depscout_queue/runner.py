"""The server's side of jobs on Redis: an arq-based ``JobRunner`` that queues and never runs.

``submit`` writes DepScout's own job record (task, owner, version, creation time) and puts the job
on arq's queue; a worker (``depscout_queue.worker``) runs it. ``status`` and ``result`` read the
record (to check who may see the job, DS-38) and arq's state, mapped to DepScout's states:

    deferred, queued   -> queued
    in_progress        -> running
    complete, success  -> succeeded (or failed, if the task reported a failure)
    complete, failure  -> failed (a timeout, a shutdown, too many tries)

Everything stored is JSON (``depscout_queue.serialization``). arq's ``Job`` reads with pickle unless
it is given a deserializer, so it is created in one place only, ``_arq_job``; a test checks that no
other code creates one.
"""

import secrets
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Self

from arq.connections import ArqRedis, create_pool
from arq.jobs import Job, JobStatus
from pydantic import BaseModel

from depscout_core import __version__
from depscout_core.jobs import (
    DEFAULT_TTL,
    Identity,
    JobError,
    JobInfo,
    JobOutcome,
    JobsError,
    JobState,
    Task,
    UnknownJobError,
    may_see,
    prepare_submission,
)
from depscout_queue.connection import redis_settings
from depscout_queue.serialization import ERROR_KEY, dumps, loads

RECORD_PREFIX = "depscout:job:"
NO_SUCH_JOB = "no job with this ID (it may have finished and expired)"
# A record outlives its result a little, so a finished job is never half-forgotten.
RECORD_TTL = timedelta(seconds=DEFAULT_TTL) + timedelta(hours=1)


def identity_to_json(identity: Identity | None) -> dict[str, Any] | None:
    if identity is None:
        return None
    return {
        "subject": identity.subject,
        "teams": sorted(identity.teams),
        "admin_of": sorted(identity.admin_of),
    }


def identity_from_json(data: Any) -> Identity | None:
    if data is None:
        return None
    return Identity(
        subject=str(data["subject"]),
        teams=frozenset(map(str, data.get("teams", []))),
        admin_of=frozenset(map(str, data.get("admin_of", []))),
    )


class ArqJobRunner:
    """Queues jobs on Redis for the workers; reads their state and results back."""

    def __init__(
        self,
        pool: ArqRedis,
        tasks: Mapping[str, Task[Any]],
        *,
        ttl: float = DEFAULT_TTL,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._pool = pool
        self._tasks = tasks
        self._ttl = timedelta(seconds=ttl)
        self._now = now

    @classmethod
    async def connect(
        cls, url: str, tasks: Mapping[str, Task[Any]], ca_file: str | None = None
    ) -> Self:
        pool = await create_pool(
            redis_settings(url, ca_file), job_serializer=dumps, job_deserializer=loads
        )
        return cls(pool, tasks)

    async def aclose(self) -> None:
        await self._pool.aclose()

    async def submit(self, task: str, request: BaseModel, owner: Identity | None = None) -> JobInfo:
        _, payload, _ = prepare_submission(self._tasks, task, request)
        job_id = secrets.token_urlsafe(16)  # unguessable, as with the in-memory runner
        created = self._now()
        record = {
            "task": task,
            "owner": identity_to_json(owner),
            "version": __version__,
            "created_at": created.isoformat(),
        }
        await self._pool.set(RECORD_PREFIX + job_id, dumps(record), ex=RECORD_TTL)
        # The arq function's name is the task's; the worker checks the version stamp.
        queued = await self._pool.enqueue_job(
            task, _job_id=job_id, request=payload, version=__version__
        )
        if queued is None:
            raise JobsError("the job could not be queued; try again")
        return _info(job_id, task, JobState.QUEUED, created)

    async def status(self, job_id: str, caller: Identity | None = None) -> JobInfo:
        return (await self._outcome(job_id, caller)).job

    async def result(self, job_id: str, caller: Identity | None = None) -> JobOutcome:
        return await self._outcome(job_id, caller)

    def _arq_job(self, job_id: str) -> Job:
        """The only place an arq ``Job`` is created: always with the JSON deserializer."""
        return Job(job_id, self._pool, _deserializer=loads)

    async def _record(self, job_id: str, caller: Identity | None) -> dict[str, Any]:
        raw = await self._pool.get(RECORD_PREFIX + job_id)
        if raw is None:
            raise UnknownJobError(NO_SUCH_JOB)
        record: dict[str, Any] = loads(raw)
        # Someone else's job gets the same answer as a job that doesn't exist (DS-38).
        if not may_see(identity_from_json(record.get("owner")), caller):
            raise UnknownJobError(NO_SUCH_JOB)
        return record

    async def _outcome(self, job_id: str, caller: Identity | None) -> JobOutcome:
        record = await self._record(job_id, caller)
        task = str(record["task"])
        created = datetime.fromisoformat(record["created_at"])
        job = self._arq_job(job_id)
        status = await job.status()
        if status in (JobStatus.deferred, JobStatus.queued):
            return JobOutcome(job=_info(job_id, task, JobState.QUEUED, created), result=None)
        if status is JobStatus.in_progress:
            return JobOutcome(job=_info(job_id, task, JobState.RUNNING, created), result=None)
        if status is JobStatus.not_found:
            raise UnknownJobError(NO_SUCH_JOB)
        done = await job.result_info()
        if done is None:
            raise UnknownJobError(NO_SUCH_JOB)
        error: JobError | None = None
        result: dict[str, Any] | None = None
        value = done.result
        if done.success and isinstance(value, dict) and value.get("ok") is True:
            result = value.get("result")
        elif done.success and isinstance(value, dict) and isinstance(value.get("error"), dict):
            error = JobError.model_validate(value["error"])
        elif isinstance(value, dict) and isinstance(value.get(ERROR_KEY), dict):
            error = JobError.model_validate(value[ERROR_KEY])
        else:
            error = JobError(kind="error", message="the worker's result couldn't be read")
        info = JobInfo(
            job_id=job_id,
            kind=task,
            state=JobState.FAILED if error else JobState.SUCCEEDED,
            created_at=created,
            started_at=done.start_time,
            finished_at=done.finish_time,
            expires_at=done.finish_time + self._ttl,
            error=error,
        )
        return JobOutcome(job=info, result=result)


def _info(job_id: str, task: str, state: JobState, created: datetime) -> JobInfo:
    return JobInfo(
        job_id=job_id,
        kind=task,
        state=state,
        created_at=created,
        started_at=None,
        finished_at=None,
        expires_at=None,
        error=None,
    )
