"""Running slow checks in the background and asking about them later.

Some checks take seconds to minutes (``diff_versions`` and ``static_scan`` download and read
whole packages; ``assess_package`` runs everything). MCP clients give up on calls that take too
long, so a slow check is *submitted* and the caller gets a job ID straight away, then polls
``get_job_status`` / ``get_job_result`` until it has finished.

``JobRunner`` is the interface; ``InMemoryJobRunner`` keeps jobs in this process's memory, which
is all a local, single-user stdio server needs. A Redis-backed runner can implement the same
interface later (Phase 2) without changing the checks. See docs/adr/0001.

A job is submitted as data, never as a Python function: the name of a task and its request, which
must survive a trip through JSON. The task table (``depscout_core.tasks``) says which request model
and function each name stands for, so a worker in another process can run the same job from the
same data. This runner makes that JSON trip too, so a request or result that wouldn't survive it
fails here, not only once jobs travel through Redis.

A job remembers who submitted it. With a login (HTTP mode), only that person, or an admin of one
of their teams, can see it; anyone else is told there is no such job, exactly as for an ID that was
never used. Without a login (stdio), jobs have no owner and anyone can see them.
"""

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal, Protocol

from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from depscout_core.models import StrictModel

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 300.0
DEFAULT_TTL = 3600.0
DEFAULT_MAX_JOBS = 100
DEFAULT_CONCURRENCY = 4
_JOB_ID = r"^[A-Za-z0-9_-]{16,64}$"


@dataclass(frozen=True)
class Task[C]:
    """What a task name stands for: its request model, and the function that runs it.

    ``run`` receives what the checks need to reach the outside world (``C``, the server's or
    worker's ``Checkers``) and the request, already validated.
    """

    request_model: type[BaseModel]
    run: Callable[[C, Any], Awaitable[BaseModel]]


class JobState(StrEnum):
    """Where a job is in its life. Names follow the job lifecycle in PLAN.md."""

    QUEUED = "queued"  # waiting for a free slot
    RUNNING = "running"
    SUCCEEDED = "succeeded"  # finished; the result is available
    FAILED = "failed"  # timed out or crashed; see ``error``


FINISHED = frozenset({JobState.SUCCEEDED, JobState.FAILED})


class JobError(StrictModel):
    kind: Literal["timeout", "error", "shutdown"]
    message: str = Field(max_length=300)


class JobInfo(StrictModel):
    job_id: str = Field(pattern=_JOB_ID)
    kind: str = Field(max_length=100, description="What the job runs, e.g. 'diff_versions'.")
    state: JobState
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    finished_at: AwareDatetime | None
    expires_at: AwareDatetime | None = Field(
        description="When a finished job is forgotten. None while it is still running."
    )
    error: JobError | None


class JobOutcome(StrictModel):
    job: JobInfo
    result: dict[str, Any] | None = Field(
        description="The check's result as JSON once the job has succeeded, else None."
    )


@dataclass(frozen=True)
class Identity:
    """Who owns a job, or who is asking about one: the login's subject and teams.

    ``subject`` identifies the person (the same across their apps and token refreshes);
    ``teams`` are the teams they belong to, and ``admin_of`` the teams they administer.
    """

    subject: str
    teams: frozenset[str] = frozenset()
    admin_of: frozenset[str] = frozenset()


def may_see(owner: Identity | None, caller: Identity | None) -> bool:
    """Whether ``caller`` may see a job submitted by ``owner`` (every runner uses this rule)."""
    if owner is None:
        return True  # submitted without a login (stdio): there is no one to protect it for
    if caller is None:
        return False
    return caller.subject == owner.subject or bool(caller.admin_of & owner.teams)


# Teams are Keycloak groups: /teams/<name> for members, /teams/<name>/admins for its admins. The
# token's "groups" claim lists the person's groups by path (a mapper on each DepScout scope,
# and on the web app's client).
TEAMS_GROUP = "/teams/"
ADMINS_SUBGROUP = "admins"


def identity_from_claims(claims: Mapping[str, Any]) -> Identity | None:
    """The person behind a token, with their teams, or None if the token names no subject."""
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        return None
    groups = claims.get("groups")
    paths: Iterable[Any] = groups if isinstance(groups, list) else ()
    teams: set[str] = set()
    admin_of: set[str] = set()
    for path in paths:
        if not isinstance(path, str) or not path.startswith(TEAMS_GROUP):
            continue
        parts = path[len(TEAMS_GROUP) :].split("/")
        if len(parts) == 1 and parts[0]:
            teams.add(parts[0])
        elif len(parts) == 2 and parts[0] and parts[1] == ADMINS_SUBGROUP:
            teams.add(parts[0])
            admin_of.add(parts[0])
    return Identity(subject=subject, teams=frozenset(teams), admin_of=frozenset(admin_of))


class JobsError(Exception):
    """A job request could not be served. ``reason`` is safe to show to users."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class UnknownJobError(JobsError):
    """No such job: the ID is wrong, or the job finished long enough ago to be forgotten."""


class RunnerFullError(JobsError):
    """Too many unfinished jobs; try again once some have finished."""


class TooManyJobsError(JobsError):
    """This user already has as many unfinished jobs as one user may have (DS-42)."""


def too_many_jobs(unfinished: int, limit: int) -> TooManyJobsError:
    return TooManyJobsError(
        f"you already have {unfinished} unfinished jobs (the limit is {limit} per user); "
        "wait for one to finish"
    )


class UnknownTaskError(JobsError):
    """The task name isn't in the task table."""


class InvalidRequestError(JobsError):
    """The request doesn't fit the task's request model (after a trip through JSON)."""


def prepare_submission[C](
    tasks: Mapping[str, Task[C]], task: str, request: BaseModel
) -> tuple[Task[C], dict[str, Any], BaseModel]:
    """Check a submission, as every runner does: the task, its request as JSON, and the request
    validated again from that JSON, as a worker in another process will receive it."""
    spec = tasks.get(task)
    if spec is None:
        raise UnknownTaskError(f"no task named {task[:100]!r}")
    payload = request.model_dump(mode="json")
    try:
        parsed = spec.request_model.model_validate(payload)
    except ValidationError as error:
        raise InvalidRequestError(f"the request doesn't fit task {task!r}") from error
    return spec, payload, parsed


class JobRunner(Protocol):
    """Runs jobs; ``owner`` and ``caller`` are None without a login (see ``may_see``)."""

    async def submit(
        self, task: str, request: BaseModel, owner: Identity | None = None
    ) -> JobInfo: ...
    async def status(self, job_id: str, caller: Identity | None = None) -> JobInfo: ...
    async def result(self, job_id: str, caller: Identity | None = None) -> JobOutcome: ...


@dataclass
class _Job:
    info: JobInfo
    request: dict[str, Any] = field(repr=False)  # the request as JSON, as a worker would get it
    owner: Identity | None = None
    running: "asyncio.Task[None] | None" = None
    result: dict[str, Any] | None = field(default=None, repr=False)


class InMemoryJobRunner[C]:
    """Jobs held in this process's memory, run from ``tasks`` with ``context`` (the Checkers).

    - At most ``concurrency`` jobs run at once; the rest wait as ``queued``.
    - Each job may run for at most ``timeout`` seconds, then it is cancelled and ``failed``.
    - At most ``max_jobs`` jobs may be unfinished; more are refused (``RunnerFullError``).
    - A finished job is kept for ``ttl`` seconds, then forgotten.
    - Everything is lost when the process stops; that is the main limit of this runner.
    """

    def __init__(
        self,
        context: C,
        tasks: Mapping[str, Task[C]],
        *,
        timeout: float = DEFAULT_TIMEOUT,
        ttl: float = DEFAULT_TTL,
        max_jobs: int = DEFAULT_MAX_JOBS,
        concurrency: int = DEFAULT_CONCURRENCY,
        max_per_owner: int | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """``max_per_owner`` caps each logged-in user's unfinished jobs (None: no cap)."""
        if min(timeout, ttl) <= 0 or min(max_jobs, concurrency) < 1:
            raise ValueError("timeout, ttl, max_jobs and concurrency must be positive")
        self._context = context
        self._tasks = tasks
        self._timeout = timeout
        self._ttl = timedelta(seconds=ttl)
        self._max_jobs = max_jobs
        self._max_per_owner = max_per_owner
        self._slots = asyncio.Semaphore(concurrency)
        self._now = now
        self._jobs: dict[str, _Job] = {}

    async def submit(self, task: str, request: BaseModel, owner: Identity | None = None) -> JobInfo:
        """Start ``task`` on ``request`` in the background; return straight away with its ID."""
        spec, payload, parsed = prepare_submission(self._tasks, task, request)
        self._forget_expired()
        unfinished = sum(1 for job in self._jobs.values() if job.info.state not in FINISHED)
        if unfinished >= self._max_jobs:
            raise RunnerFullError(f"{unfinished} jobs are still running or queued; try again later")
        if owner is not None and self._max_per_owner is not None:
            theirs = sum(
                1
                for job in self._jobs.values()
                if job.owner is not None
                and job.owner.subject == owner.subject
                and job.info.state not in FINISHED
            )
            if theirs >= self._max_per_owner:
                raise too_many_jobs(theirs, self._max_per_owner)
        job_id = secrets.token_urlsafe(16)  # unguessable, so one caller can't read another's
        job = _Job(
            info=JobInfo(
                job_id=job_id,
                kind=task,
                state=JobState.QUEUED,
                created_at=self._now(),
                started_at=None,
                finished_at=None,
                expires_at=None,
                error=None,
            ),
            request=payload,
            owner=owner,
        )
        self._jobs[job_id] = job
        job.running = asyncio.create_task(
            self._run(job, lambda: spec.run(self._context, parsed)), name=f"depscout-job-{task}"
        )
        return job.info

    async def status(self, job_id: str, caller: Identity | None = None) -> JobInfo:
        return self._get(job_id, caller).info

    async def result(self, job_id: str, caller: Identity | None = None) -> JobOutcome:
        job = self._get(job_id, caller)
        return JobOutcome(job=job.info, result=job.result)

    async def aclose(self) -> None:
        """Cancel every unfinished job (for shutting the server down)."""
        tasks = [
            job.running for job in self._jobs.values() if job.running and not job.running.done()
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, job: _Job, work: Callable[[], Awaitable[BaseModel]]) -> None:
        try:
            async with self._slots:
                self._update(job, state=JobState.RUNNING, started_at=self._now())
                async with asyncio.timeout(self._timeout):
                    value = await work()
            job.result = value.model_dump(mode="json")
            self._finish(job, JobState.SUCCEEDED, None)
        except TimeoutError:
            self._finish(
                job,
                JobState.FAILED,
                JobError(
                    kind="timeout", message=f"did not finish within {self._timeout:g} seconds"
                ),
            )
        except asyncio.CancelledError:
            self._finish(job, JobState.FAILED, JobError(kind="shutdown", message="cancelled"))
            raise
        except Exception as exc:
            # A check should report problems in its CheckResult, so this is a bug. The details
            # go to the log (stderr); the job only says what kind of error it was, because an
            # exception message can contain package-controlled text.
            logger.exception("job %s (%s) crashed", job.info.job_id, job.info.kind)
            self._finish(
                job,
                JobState.FAILED,
                JobError(kind="error", message=f"internal error ({type(exc).__name__})"),
            )

    def _finish(self, job: _Job, state: JobState, error: JobError | None) -> None:
        finished = self._now()
        self._update(
            job, state=state, finished_at=finished, expires_at=finished + self._ttl, error=error
        )

    @staticmethod
    def _update(job: _Job, **changes: Any) -> None:
        job.info = job.info.model_copy(update=changes)

    def _get(self, job_id: str, caller: Identity | None) -> _Job:
        self._forget_expired()
        job = self._jobs.get(job_id)
        # Someone else's job gets the same answer as a job that doesn't exist, so an ID reveals
        # nothing about whether, or by whom, it is used.
        if job is None or not may_see(job.owner, caller):
            raise UnknownJobError("no job with this ID (it may have finished and expired)")
        return job

    def _forget_expired(self) -> None:
        now = self._now()
        expired = [
            job_id
            for job_id, job in self._jobs.items()
            if job.info.expires_at is not None and job.info.expires_at <= now
        ]
        for job_id in expired:
            del self._jobs[job_id]


# --- The two tools clients poll with --------------------------------------------------------


class JobRequest(StrictModel):
    job_id: str = Field(pattern=_JOB_ID)


async def get_job_status(
    runner: JobRunner, request: JobRequest, caller: Identity | None = None
) -> JobInfo:
    """Where a submitted job is: queued, running, succeeded or failed. Cheap; poll this."""
    return await runner.status(request.job_id, caller)


async def get_job_result(
    runner: JobRunner, request: JobRequest, caller: Identity | None = None
) -> JobOutcome:
    """The job's result once it has succeeded (``result`` is None until then)."""
    return await runner.result(request.job_id, caller)
