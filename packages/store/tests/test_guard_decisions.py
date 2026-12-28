"""The rules a guard decision must follow, held by the database itself (DS-79)."""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from store_testing import empty_database, engine

from depscout_store.migrate import upgrade

INSERT = text(
    "INSERT INTO guard_decisions (job_id, guard, target, content_hash, verdict, probability, "
    "source, threshold, policy_version, reason) VALUES (:job, :guard, :target, :hash, :verdict, "
    ":probability, :source, :threshold, :policy, :reason)"
)


@pytest.fixture
def db() -> Iterator[tuple[Connection, Any]]:
    """A connection to a migrated database (rolled back afterwards) and a run's ID."""
    with empty_database() as url:
        upgrade(url)
        with engine(url) as e, e.connect() as c:
            job = c.execute(
                text("INSERT INTO jobs (owner_sub, package) VALUES ('u', 'idna') RETURNING id")
            ).scalar_one()
            yield c, job


def decision(job: Any, **changes: Any) -> dict[str, Any]:
    values = {
        "job": job,
        "guard": "injection",
        "target": "$.readme.untrusted_content",
        "hash": "a" * 64,
        "verdict": "flag",
        "probability": 0.87,
        "source": "logprobs",
        "threshold": 0.2,
        "policy": "v1",
        "reason": None,
    }
    return values | changes


@pytest.mark.postgres
def test_a_decision_and_an_inconclusive_one_are_stored(db: tuple[Connection, Any]) -> None:
    c, job = db
    c.execute(INSERT, decision(job))
    c.execute(
        INSERT,
        decision(job, hash="b" * 64, verdict="inconclusive", probability=None, source=None,
                 reason="the judge call failed (ConnectError)"),
    )  # fmt: skip
    assert c.execute(text("SELECT count(*) FROM guard_decisions")).scalar_one() == 2


@pytest.mark.postgres
@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"guard": "abuse"}, "ck_guard_decisions_guard"),
        ({"verdict": "clean"}, "ck_guard_decisions_verdict"),
        ({"source": "guess"}, "ck_guard_decisions_source"),
        ({"hash": "not-a-hash"}, "ck_guard_decisions_content_hash"),
        ({"probability": 1.2}, "ck_guard_decisions_probability"),
        ({"threshold": -0.1}, "ck_guard_decisions_threshold"),
        ({"source": None}, "ck_guard_decisions_probability_has_source"),
        # No answer is never a pass, and an answer is never "inconclusive".
        (
            {"verdict": "pass", "probability": None, "source": None},
            "ck_guard_decisions_inconclusive_has_no_answer",
        ),
        ({"verdict": "inconclusive", "reason": "r"}, "ck_guard_decisions_inconclusive_has_no"),
        (
            {"verdict": "inconclusive", "probability": None, "source": None},
            "ck_guard_decisions_inconclusive_has_reason",
        ),
    ],
)
def test_a_decision_that_breaks_a_rule_is_refused(
    db: tuple[Connection, Any], changes: dict[str, Any], constraint: str
) -> None:
    c, job = db
    with pytest.raises(IntegrityError, match=constraint):
        c.execute(INSERT, decision(job, **changes))


@pytest.mark.postgres
def test_the_same_content_is_judged_once_per_run_and_policy(db: tuple[Connection, Any]) -> None:
    c, job = db
    c.execute(INSERT, decision(job))
    c.execute(INSERT, decision(job, policy="v2"))  # a new policy judges again
    c.execute(INSERT, decision(job, guard="claim", target="claim 0", threshold=0.5))
    with pytest.raises(IntegrityError, match="uq_guard_decisions_judged_once"):
        c.execute(INSERT, decision(job, target="$.description.untrusted_content"))


@pytest.mark.postgres
def test_a_runs_decisions_go_with_it(db: tuple[Connection, Any]) -> None:
    c, job = db
    c.execute(INSERT, decision(job))
    c.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": job})
    assert c.execute(text("SELECT count(*) FROM guard_decisions")).scalar_one() == 0
