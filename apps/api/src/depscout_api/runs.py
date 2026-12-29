"""Assessment runs for the App API: stored in Postgres, queued on arq (DS-59).

Postgres is the source of truth (ADR-0006): a run's row is written first, then the run is
queued, with nothing in the message but its ID. The App API connects as the ``depscout_api``
role, which may submit runs, read them, and change only their state, reason, times and
credential (``depscout_store.migrate.ROLES``).

Who may see a run: its owner, or an admin of any of the owner's teams (the Phase 2 rule, §5.9).
Anyone else is told there's no run with that ID. Only the owner may cancel.

Listing (DS-93) searches only within what the caller may see: their own runs (``mine``), their
team members' runs as a team admin (``team``), or both (``all``, the default); then by package,
member (the owner's username), state, outcome and when the run was submitted.
"""

import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from arq.connections import ArqRedis
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from depscout_core.assessment.assess import AssessRequest
from depscout_core.jobs import Identity
from depscout_queue.keys import PIPELINE_QUEUE, PIPELINE_TASK, PROBE_JOB_PREFIX, PROBE_TASK
from depscout_store.migrate import engine_url
from depscout_store.tables import (
    FINISHED_STATES,
    MAX_QUESTION_LENGTH,
    GuardDecision,
    Job,
    JobStep,
    Report,
)

SIGNED_OUT = "authorization ended: you signed out"
SIGN_IN_ENDED = "authorization ended: your sign-in ended"
CANCELLED = "cancelled by you"
NOT_QUEUED = "couldn't be queued; submit it again"


# --- What the API takes and gives ---------------------------------------------------------


class RunRequest(AssessRequest):
    """A run to submit: a release to assess (as ``assess_package`` takes it), and a question."""

    question: str | None = Field(
        default=None,
        max_length=MAX_QUESTION_LENGTH,
        description="What you want to know, in your own words (optional).",
    )
    provider_config_id: uuid.UUID | None = Field(
        default=None, description="One of your own model settings; none: the instance's default."
    )


class RunSummary(BaseModel):
    id: uuid.UUID
    package: str
    version: str | None
    compare_to: str | None
    question: str | None
    state: str
    state_reason: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    mine: bool  # False: a team member's run, seen as their team's admin
    owner_username: str | None  # who submitted it (none for runs from before DS-93)
    outcome: str | None  # the report's outcome, once there is one


class StepView(BaseModel):
    step: int
    node: str
    tool: str | None
    status: str
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class GuardDecisionView(BaseModel):
    """A guard decision made during the run (DS-79). Never the judged text: only what was judged
    (a path or a claim), the verdict and why."""

    step: int | None  # the step whose result or evidence was judged
    guard: str
    target: str
    verdict: str  # pass | flag | inconclusive
    probability: float | None
    source: str | None  # logprobs | stated
    threshold: float
    policy_version: str
    reason: str | None
    created_at: datetime


class ModelUsed(BaseModel):
    """Which model wrote the report: the provider and the model's name only (never a key, an
    address or the setting's ID)."""

    provider: str
    model: str


def model_used(snapshot: dict[str, Any] | None) -> ModelUsed | None:
    """The model a run used, from the snapshot the agent records when the run starts."""
    provider, model = (snapshot or {}).get("provider"), (snapshot or {}).get("model")
    if isinstance(provider, str) and isinstance(model, str) and provider and model:
        return ModelUsed(provider=provider[:50], model=model[:200])
    return None


class RunDetail(RunSummary):
    model: ModelUsed | None  # none until the run starts
    steps: list[StepView]
    guard_decisions: list[GuardDecisionView]
    has_report: bool


class ReportView(BaseModel):
    outcome: str
    floor: str
    rules_version: str
    summary: str
    claims: list[dict[str, Any]]
    model_report_rejected: bool
    created_at: datetime


def summary(job: Job, caller: Identity, outcome: str | None = None) -> RunSummary:
    return RunSummary(
        id=job.id,
        package=job.package,
        version=job.version,
        compare_to=job.compare_to,
        question=job.question,
        state=job.state,
        state_reason=job.state_reason,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
        mine=job.owner_sub == caller.subject,
        owner_username=job.owner_username,
        outcome=outcome,
    )


Scope = Literal["all", "mine", "team"]


class NotATeamAdmin(Exception):
    """Asked for team members' runs without administering a team."""


@dataclass(frozen=True)
class RunFilter:
    """What to list (DS-93): every part is optional, and all given parts must match."""

    scope: Scope = "all"
    package: str | None = None  # a case-insensitive part of the package's name
    member: str | None = None  # a case-insensitive part of the owner's username
    state: str | None = None
    outcome: str | None = None  # the report's; a run without a report never matches
    since: datetime | None = None  # submitted at or after
    until: datetime | None = None  # submitted before


def _contains(column: Any, part: str) -> Any:
    escaped = part.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(f"%{escaped}%", escape="\\")


# --- The queue ----------------------------------------------------------------------------


class RunQueue(Protocol):
    async def enqueue(self, run_id: uuid.UUID) -> None:
        """Queue the run for an agent worker. Raises if it couldn't be queued."""
        ...

    async def enqueue_probe(self, config_id: uuid.UUID) -> None:
        """Queue Test connection for a setting (DS-85); already queued is fine. Raises if it
        couldn't be queued."""
        ...


@dataclass
class ArqRunQueue:
    connection: Callable[[], Awaitable[ArqRedis]]

    async def enqueue(self, run_id: uuid.UUID) -> None:
        pool = await self.connection()
        # Only the run's ID; the arq job ID is the run's ID, so it can't be queued twice.
        job = await pool.enqueue_job(
            PIPELINE_TASK, str(run_id), _job_id=str(run_id), _queue_name=PIPELINE_QUEUE
        )
        if job is None:
            raise RuntimeError("the run is already queued")

    async def enqueue_probe(self, config_id: uuid.UUID) -> None:
        pool = await self.connection()
        # Only the setting's ID; one probe per setting at a time (None: one is already queued).
        await pool.enqueue_job(
            PROBE_TASK,
            str(config_id),
            _job_id=f"{PROBE_JOB_PREFIX}{config_id}",
            _queue_name=PIPELINE_QUEUE,
        )


# --- The store ----------------------------------------------------------------------------


class TooManyRuns(Exception):
    def __init__(self, limit: int) -> None:
        super().__init__(f"you have {limit} unfinished runs; wait for one or cancel one")
        self.limit = limit


def unfinished() -> Any:
    return Job.state.not_in(FINISHED_STATES)


class RunStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.session = async_sessionmaker(engine, expire_on_commit=False)

    @classmethod
    def connect(cls, url: str) -> "RunStore":
        return cls(create_async_engine(engine_url(url), pool_pre_ping=True, pool_size=5))

    async def submit(
        self,
        run_id: uuid.UUID,
        owner: Identity,
        request: RunRequest,
        sign_in_ref: str,
        credential: bytes,
        active_limit: int,
        owner_username: str | None = None,
    ) -> Job:
        """Write a queued run, unless the owner already has ``active_limit`` unfinished runs."""
        async with self.session.begin() as session:
            # One submit per user at a time: two arriving together can't both slip under.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:subject, 59))"),
                {"subject": owner.subject},
            )
            count = await session.scalar(
                select(func.count()).where(Job.owner_sub == owner.subject, unfinished())
            )
            if (count or 0) >= active_limit:
                raise TooManyRuns(active_limit)
            job = Job(
                id=run_id,
                owner_sub=owner.subject,
                owner_username=owner_username,
                owner_teams=sorted(owner.teams),
                package=request.name,
                version=request.version,
                compare_to=request.compare_to,
                question=request.question,
                provider_config_id=request.provider_config_id,
                session_ref=sign_in_ref or None,
                agent_credential=credential,
            )
            session.add(job)
        return await self._reload(run_id)

    async def _reload(self, run_id: uuid.UUID) -> Job:
        async with self.session() as session:
            job = await session.get(Job, run_id)
            if job is None:
                raise LookupError(f"run {run_id} vanished right after it was written")
            return job

    def _visible(self, caller: Identity) -> Any:
        rule = Job.owner_sub == caller.subject
        if caller.admin_of:
            rule = or_(rule, Job.owner_teams.overlap(sorted(caller.admin_of)))
        return rule

    async def get(self, run_id: uuid.UUID, caller: Identity) -> Job | None:
        async with self.session() as session:
            job: Job | None = await session.scalar(
                select(Job).where(Job.id == run_id, self._visible(caller))
            )
            return job

    def _scope(self, caller: Identity, scope: Scope) -> Any:
        """Always within ``_visible``: a scope only ever narrows what the caller may see."""
        if scope == "mine":
            return Job.owner_sub == caller.subject
        if scope == "team":
            if not caller.admin_of:
                raise NotATeamAdmin
            return Job.owner_teams.overlap(sorted(caller.admin_of)) & (
                Job.owner_sub != caller.subject
            )
        return self._visible(caller)

    async def list_visible(
        self,
        caller: Identity,
        limit: int,
        before: datetime | None = None,
        before_id: uuid.UUID | None = None,
        where: RunFilter | None = None,
    ) -> list[tuple[Job, str | None]]:
        """The runs the caller may see that match, newest first, each with its report's outcome.

        Pages by ``before``, the last listed run's ``created_at``, and ``before_id``, its ID: with
        both, a run submitted in the same instant as the last one isn't skipped.
        """
        where = where or RunFilter()
        query = (
            select(Job, Report.outcome)
            .outerjoin(Report, Report.job_id == Job.id)
            .where(self._visible(caller), self._scope(caller, where.scope))
        )
        if before is not None and before_id is not None:
            query = query.where(
                or_(Job.created_at < before, (Job.created_at == before) & (Job.id < before_id))
            )
        elif before is not None:
            query = query.where(Job.created_at < before)
        if where.package:
            query = query.where(_contains(Job.package, where.package))
        if where.member:
            query = query.where(_contains(Job.owner_username, where.member))
        if where.state:
            query = query.where(Job.state == where.state)
        if where.outcome:
            query = query.where(Report.outcome == where.outcome)
        if where.since is not None:
            query = query.where(Job.created_at >= where.since)
        if where.until is not None:
            query = query.where(Job.created_at < where.until)
        async with self.session() as session:
            rows = await session.execute(
                query.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit)
            )
            return [(job, outcome) for job, outcome in rows.all()]

    async def steps(self, run_id: uuid.UUID) -> Sequence[JobStep]:
        async with self.session() as session:
            result = await session.scalars(
                select(JobStep).where(JobStep.job_id == run_id).order_by(JobStep.id)
            )
            return result.all()

    async def guard_decisions(self, run_id: uuid.UUID) -> list[GuardDecisionView]:
        async with self.session() as session:
            rows = await session.execute(
                select(GuardDecision, JobStep.step)
                .outerjoin(JobStep, JobStep.id == GuardDecision.step_id)
                .where(GuardDecision.job_id == run_id)
                .order_by(GuardDecision.id)
            )
            return [
                GuardDecisionView(
                    step=step,
                    guard=d.guard,
                    target=d.target,
                    verdict=d.verdict,
                    probability=d.probability,
                    source=d.source,
                    threshold=d.threshold,
                    policy_version=d.policy_version,
                    reason=d.reason,
                    created_at=d.created_at,
                )
                for d, step in rows.all()
            ]

    async def report(self, run_id: uuid.UUID) -> Report | None:
        async with self.session() as session:
            return await session.get(Report, run_id)

    async def _finish(self, condition: Any, state: str, reason: str) -> int:
        async with self.session.begin() as session:
            result = await session.execute(
                update(Job)
                .where(condition, unfinished())
                .values(
                    state=state,
                    state_reason=reason,
                    finished_at=func.now(),
                    updated_at=func.now(),
                    agent_credential=None,  # a finished run keeps no credential
                )
            )
            return int(getattr(result, "rowcount", 0) or 0)

    async def cancel(self, run_id: uuid.UUID, owner_subject: str) -> bool:
        """Cancel the owner's unfinished run; False if it's not theirs or already finished."""
        condition = (Job.id == run_id) & (Job.owner_sub == owner_subject)
        return await self._finish(condition, "cancelled", CANCELLED) == 1

    async def mark_not_queued(self, run_id: uuid.UUID) -> None:
        await self._finish(Job.id == run_id, "failed", NOT_QUEUED)

    async def stop_sign_in(self, sign_in_ref: str, reason: str = SIGNED_OUT) -> int:
        """End every unfinished run submitted from this sign-in (ADR-0006, amended)."""
        if not sign_in_ref:
            return 0
        return await self._finish(Job.session_ref == sign_in_ref, "needs_review", reason)

    async def close(self) -> None:
        await self.engine.dispose()
