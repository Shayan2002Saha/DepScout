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

Outages (DS-41): the server starts even if Redis is unreachable, so the quick tools keep working;
the job tools then answer that the job queue is unavailable, and the runner reconnects by itself
on the next call. A job no worker starts within ``QUEUE_LIMIT`` expires from arq's queue (a worker
arriving later skips it) and is reported as failed: a timeout, "no worker picked it up".
"""

import dataclasses
import logging
import secrets
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Self, cast

from arq.connections import ArqRedis, RedisSettings, create_pool
from arq.constants import job_key_prefix, result_key_prefix
from arq.jobs import Job, JobStatus
from pydantic import BaseModel
from redis.exceptions import RedisError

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
    too_many_jobs,
)
from depscout_core.ratelimit import user_key
from depscout_queue.connection import redis_settings
from depscout_queue.keys import (
    ACTIVE_PREFIX,
    QUEUE_LIMIT,
    RECORD_PREFIX,
    RECORD_TTL,
    STARTED_PREFIX,
)
from depscout_queue.serialization import ERROR_KEY, EXPIRED, dumps, loads

logger = logging.getLogger("depscout_queue.runner")

NO_SUCH_JOB = "no job with this ID (it may have finished and expired)"
UNAVAILABLE = "the job queue is unavailable right now; try again shortly"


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
        settings: RedisSettings,
        tasks: Mapping[str, Task[Any]],
        *,
        pool: ArqRedis | None = None,
        ttl: float = DEFAULT_TTL,
        queue_limit: timedelta = QUEUE_LIMIT,
        max_per_owner: int | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._pool = pool
        self._tasks = tasks
        self._ttl = timedelta(seconds=ttl)
        self._queue_limit = queue_limit
        self._max_per_owner = max_per_owner
        self._now = now

    @classmethod
    async def connect(
        cls, url: str, tasks: Mapping[str, Task[Any]], ca_file: str | None = None, **options: Any
    ) -> Self:
        """A runner for Redis at ``url``. If Redis can't be reached now, the runner still starts
        (the server's quick tools don't need it) and connects on the first job call."""
        runner = cls(redis_settings(url, ca_file), tasks, **options)
        try:
            await runner._connection()
        except JobsError:
            logger.warning("Redis is unreachable; the job tools will retry on their next call")
        return runner

    async def aclose(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None

    async def connection(self) -> ArqRedis:
        """The Redis connection, for others sharing it (the rate-limit counter)."""
        return await self._connection()

    async def _unfinished(self, pool: ArqRedis, key: str) -> int:
        """How many of a user's jobs are unfinished; finished or forgotten ones are dropped from
        their set as they're seen, so the count corrects itself."""
        # redis-py types these as sync-or-async; on this async client they are awaitable.
        members = await cast(Awaitable[set[bytes]], pool.smembers(key))
        job_ids = [member.decode() for member in members]
        if not job_ids:
            return 0
        async with pool.pipeline(transaction=False) as pipe:
            for job_id in job_ids:
                pipe.exists(result_key_prefix + job_id)
                pipe.exists(job_key_prefix + job_id)
            found = await pipe.execute()
        done = [
            job_id
            for job_id, has_result, has_job in zip(job_ids, found[0::2], found[1::2], strict=True)
            if has_result or not has_job
        ]
        if done:
            await cast(Awaitable[int], pool.srem(key, *done))
        return len(job_ids) - len(done)

    async def _connection(self) -> ArqRedis:
        """The connection pool, (re)connecting if needed; JobsError if Redis can't be reached."""
        if self._pool is None:
            # One quick attempt: a job tool call shouldn't hang while Redis is down.
            settings = dataclasses.replace(self._settings, conn_retries=0)
            try:
                self._pool = await create_pool(
                    settings, job_serializer=dumps, job_deserializer=loads
                )
            except (RedisError, OSError) as error:
                # The error names the host, never the password; keep only its kind in the log.
                logger.warning("can't reach Redis (%s)", type(error).__name__)
                raise JobsError(UNAVAILABLE) from error
        return self._pool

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
        pool = await self._connection()
        active = ACTIVE_PREFIX + user_key(owner.subject) if owner is not None else None
        try:
            if active is not None and self._max_per_owner is not None:
                unfinished = await self._unfinished(pool, active)
                if unfinished >= self._max_per_owner:
                    raise too_many_jobs(unfinished, self._max_per_owner)
            await pool.set(RECORD_PREFIX + job_id, dumps(record), ex=RECORD_TTL)
            # The arq function's name is the task's; the worker checks the version stamp. A job
            # no worker starts within the queue limit expires, and a later worker skips it.
            queued = await pool.enqueue_job(
                task,
                _job_id=job_id,
                _expires=self._queue_limit,
                request=payload,
                version=__version__,
            )
        except (RedisError, OSError) as error:
            raise JobsError(UNAVAILABLE) from error
        if queued is None:
            raise JobsError("the job could not be queued; try again")
        if active is not None:
            try:
                await cast(Awaitable[int], pool.sadd(active, job_id))
                await pool.expire(active, RECORD_TTL)
            except (RedisError, OSError) as error:
                # The job is queued; only the count of this user's jobs misses it. Say so in the
                # log rather than tell the user a queued job failed.
                logger.warning(
                    "job %s not added to its owner's count (%s)", job_id, type(error).__name__
                )
        return _info(job_id, task, JobState.QUEUED, created)

    async def status(self, job_id: str, caller: Identity | None = None) -> JobInfo:
        return (await self._outcome(job_id, caller)).job

    async def result(self, job_id: str, caller: Identity | None = None) -> JobOutcome:
        return await self._outcome(job_id, caller)

    @staticmethod
    def _arq_job(job_id: str, pool: ArqRedis) -> Job:
        """The only place an arq ``Job`` is created: always with the JSON deserializer."""
        return Job(job_id, pool, _deserializer=loads)

    async def _record(self, pool: ArqRedis, job_id: str, caller: Identity | None) -> dict[str, Any]:
        raw = await pool.get(RECORD_PREFIX + job_id)
        if raw is None:
            raise UnknownJobError(NO_SUCH_JOB)
        record: dict[str, Any] = loads(raw)
        # Someone else's job gets the same answer as a job that doesn't exist (DS-38).
        if not may_see(identity_from_json(record.get("owner")), caller):
            raise UnknownJobError(NO_SUCH_JOB)
        return record

    async def _outcome(self, job_id: str, caller: Identity | None) -> JobOutcome:
        pool = await self._connection()
        try:
            return await self._read(pool, job_id, caller)
        except (RedisError, OSError) as error:
            raise JobsError(UNAVAILABLE) from error

    async def _gave_up(self, pool: ArqRedis, job_id: str, task: str, created: datetime) -> JobInfo:
        """A job that waited in the queue past the limit: failed, as a timeout. Either no worker
        ever started it, or its worker died and no other worker took it up in time."""
        seconds = self._queue_limit.total_seconds()
        amount, unit = (seconds / 60, "minute") if seconds >= 60 else (seconds, "second")
        limit = f"{amount:g} {unit}" + ("" if amount == 1 else "s")
        if await pool.exists(STARTED_PREFIX + job_id):
            message = f"its worker stopped, and no other worker took the job up within {limit}"
        else:
            message = f"no worker picked this job up within {limit}"
        error = JobError(kind="timeout", message=message)
        return _info(job_id, task, JobState.FAILED, created).model_copy(
            update={"error": error, "expires_at": created + RECORD_TTL}
        )

    async def _read(self, pool: ArqRedis, job_id: str, caller: Identity | None) -> JobOutcome:
        record = await self._record(pool, job_id, caller)
        task = str(record["task"])
        created = datetime.fromisoformat(record["created_at"])
        job = self._arq_job(job_id, pool)
        status = await job.status()
        if status in (JobStatus.deferred, JobStatus.queued, JobStatus.not_found):
            # Waiting: for its first pickup, or for a retry after its worker died. If arq's job
            # has expired (its queue limit passed), it has been given up; arq may still list its
            # place in the queue until a worker comes by and skips it.
            if status is JobStatus.not_found or not await pool.exists(job_key_prefix + job_id):
                given_up = await self._gave_up(pool, job_id, task, created)
                return JobOutcome(job=given_up, result=None)
            return JobOutcome(job=_info(job_id, task, JobState.QUEUED, created), result=None)
        if status is JobStatus.in_progress:
            return JobOutcome(job=_info(job_id, task, JobState.RUNNING, created), result=None)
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
            if error.message == EXPIRED:  # a worker skipped it: same answer as before it did
                given_up = await self._gave_up(pool, job_id, task, created)
                return JobOutcome(job=given_up, result=None)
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
