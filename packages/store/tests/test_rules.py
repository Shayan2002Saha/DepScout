"""The database itself refuses what must never be stored (DS-57; ADR-0005, ADR-0006)."""

import hashlib
import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from store_testing import empty_database, engine

from depscout_core.models import OUTCOME_ORDER
from depscout_store.migrate import upgrade
from depscout_store.tables import (
    MAX_RESULT_BYTES,
    Job,
    JobStep,
    Report,
    ToolResult,
)

pytestmark = pytest.mark.postgres


@pytest.fixture
def db() -> Iterator[Engine]:
    with empty_database() as url:
        upgrade(url)
        with engine(url) as e:
            yield e


def new_job(session: Session, **values: Any) -> Job:
    job = Job(owner_sub="user-1", package="idna", version="3.10", **values)
    session.add(job)
    session.flush()
    return job


def args_hash(args: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()


def refused(db: Engine, *rows: Any, setup: Any = None) -> bool:
    """Whether the database refuses to store these rows (in a transaction rolled back after)."""
    with Session(db) as session:
        try:
            if setup:
                setup(session)
            session.add_all(rows)
            session.flush()
        except IntegrityError:
            return True
        finally:
            session.rollback()
    return False


# --- Jobs -----------------------------------------------------------------------------------


def test_a_new_job_starts_queued_with_an_id(db: Engine) -> None:
    with Session(db) as session:
        job = new_job(session)
        session.refresh(job)
        assert job.state == "queued"
        assert isinstance(job.id, uuid.UUID)
        assert job.created_at is not None and job.finished_at is None


def test_only_plans_states_are_accepted(db: Engine) -> None:
    assert refused(db, Job(owner_sub="u", package="idna", state="done"))
    assert not refused(db, Job(owner_sub="u", package="idna", state="waiting_on_tool"))


def test_a_finished_job_has_a_finish_time_and_no_credential(db: Engine) -> None:
    now = func.now()
    assert refused(db, Job(owner_sub="u", package="idna", state="succeeded"))
    assert refused(
        db,
        Job(owner_sub="u", package="idna", state="failed", finished_at=now,
            agent_credential=b"encrypted"),
    )  # fmt: skip
    assert not refused(db, Job(owner_sub="u", package="idna", state="cancelled", finished_at=now))
    # While it runs, the agent's credential may be there.
    assert not refused(
        db, Job(owner_sub="u", package="idna", state="running", agent_credential=b"encrypted")
    )


def test_a_question_has_a_length_limit(db: Engine) -> None:
    assert refused(db, Job(owner_sub="u", package="idna", question="x" * 2001))
    assert not refused(db, Job(owner_sub="u", package="idna", question="x" * 2000))


# --- Steps and the idempotency key ----------------------------------------------------------


def test_a_tool_call_is_recorded_once_per_step_tool_and_arguments(db: Engine) -> None:
    key = args_hash({"name": "idna", "version": "3.10"})
    with Session(db) as session:
        job = new_job(session)
        session.add(
            JobStep(job_id=job.id, step=1, node="execute", tool="osv_lookup", args_hash=key)
        )
        session.commit()
        job_id = job.id
    # The same call again: refused, so a resumed run must use the stored result.
    assert refused(db, JobStep(job_id=job_id, step=1, node="execute", tool="osv_lookup",
                               args_hash=key))  # fmt: skip
    # A different tool, other arguments or another step are separate calls.
    other = args_hash({"name": "idna", "version": "3.9"})
    for step in (
        JobStep(job_id=job_id, step=1, node="execute", tool="static_scan", args_hash=key),
        JobStep(job_id=job_id, step=1, node="execute", tool="osv_lookup", args_hash=other),
        JobStep(job_id=job_id, step=2, node="execute", tool="osv_lookup", args_hash=key),
    ):
        assert not refused(db, step)


def test_steps_without_a_tool_are_not_limited(db: Engine) -> None:
    with Session(db) as session:
        job = new_job(session)
        session.add_all([JobStep(job_id=job.id, step=0, node="plan"),
                         JobStep(job_id=job.id, step=0, node="plan")])  # fmt: skip
        session.commit()
        assert session.scalar(select(func.count()).select_from(JobStep)) == 2


def test_a_tool_step_has_a_proper_hash_and_a_known_status(db: Engine) -> None:
    def job(session: Session) -> None:
        new_job(session, id=uuid.UUID(int=1))

    jid = uuid.UUID(int=1)
    assert refused(db, JobStep(job_id=jid, step=1, node="execute", tool="osv_lookup"), setup=job)
    assert refused(db, JobStep(job_id=jid, step=1, node="execute", tool="osv_lookup",
                               args_hash="not-a-hash"), setup=job)  # fmt: skip
    assert refused(db, JobStep(job_id=jid, step=1, node="plan", status="done"), setup=job)
    assert refused(db, JobStep(job_id=jid, step=-1, node="plan"), setup=job)


# --- Tool results ---------------------------------------------------------------------------


def stored_result(db: Engine, result: Any, size: int | None = None) -> bool:
    text = json.dumps(result, separators=(", ", ": "))  # how Postgres prints JSONB

    def step(session: Session) -> None:
        job = new_job(session)
        s = JobStep(id=1, job_id=job.id, step=1, node="execute", tool="osv_lookup",
                    args_hash=args_hash({}))  # fmt: skip
        session.add(s)
        session.flush()

    row = ToolResult(step_id=1, result=result,
                     size_bytes=len(text.encode()) if size is None else size)  # fmt: skip
    return not refused(db, row, setup=step)


def test_a_tool_result_is_stored_with_its_true_size(db: Engine) -> None:
    assert stored_result(db, {"status": "completed", "advisories": []})
    assert not stored_result(db, {"status": "completed"}, size=1)  # a wrong size is refused


def test_a_tool_result_over_the_limit_is_refused(db: Engine) -> None:
    assert not stored_result(db, {"blob": "x" * MAX_RESULT_BYTES})


# --- Reports and the floor (ADR-0005) -------------------------------------------------------


def report(job_id: uuid.UUID, outcome: str, floor: str) -> Report:
    return Report(job_id=job_id, outcome=outcome, floor=floor, rules_version="2", summary="s")


@pytest.mark.parametrize("floor", [str(o) for o in OUTCOME_ORDER])
@pytest.mark.parametrize("outcome", [str(o) for o in OUTCOME_ORDER])
def test_a_report_is_never_looser_than_its_floor(db: Engine, outcome: str, floor: str) -> None:
    jid = uuid.uuid4()
    below = OUTCOME_ORDER.index(outcome) < OUTCOME_ORDER.index(floor)
    assert refused(db, report(jid, outcome, floor),
                   setup=lambda s: new_job(s, id=jid)) is below  # fmt: skip


def test_a_report_has_known_outcomes_and_a_list_of_claims(db: Engine) -> None:
    jid = uuid.uuid4()

    def job(session: Session) -> None:
        new_job(session, id=jid)

    assert refused(db, report(jid, "safe", "avoid"), setup=job)
    assert refused(db, Report(job_id=jid, outcome="avoid", floor="avoid", rules_version="2",
                              summary="s", claims={"a": 1}), setup=job)  # fmt: skip


def test_deleting_a_job_deletes_its_steps_results_and_report(db: Engine) -> None:
    with Session(db) as session:
        job = new_job(session)
        step = JobStep(job_id=job.id, step=1, node="execute", tool="osv_lookup",
                       args_hash=args_hash({}))  # fmt: skip
        session.add(step)
        session.flush()
        session.add_all([ToolResult(step_id=step.id, result=[], size_bytes=2),
                         report(job.id, "avoid", "avoid")])  # fmt: skip
        session.commit()
        session.delete(job)
        session.commit()
        for table in (JobStep, ToolResult, Report):
            assert session.scalar(select(func.count()).select_from(table)) == 0
