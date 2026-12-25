"""Assessment runs on an agent worker, on a real Postgres as the agent role (DS-62)."""

import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from agent_testing import FakeRunner, assessment
from sqlalchemy import text
from worker_testing import Database, FakeKeycloak, database, harness, script, submit

from depscout_agent_worker.records import args_hash, result_json, untrusted_paths
from depscout_agent_worker.run import (
    AUTHORIZATION_ENDED,
    RUN_TRIES,
    TIME_USED_UP,
    TOO_MANY_TRIES,
    assessment_run,
)
from depscout_llm.testing import ScriptedChatModel, say

pytestmark = pytest.mark.anyio


@pytest.fixture
def db() -> Iterator[Database]:
    with database() as created:
        yield created


def checkpoints(db: Database, run_id: uuid.UUID) -> int:
    row = db.one("SELECT count(*) FROM langgraph.checkpoints WHERE thread_id = :t", t=str(run_id))
    return int(row[0])


@pytest.mark.postgres
async def test_a_run_is_recorded_from_start_to_report(db: Database) -> None:
    run_id = db.new_run()
    fake = FakeRunner(results={"assess_package": assessment()})
    async with harness(db, script(), fake) as h:
        assert (
            await assessment_run({"context": h.context, "job_try": 1}, str(run_id)) == "succeeded"
        )
    job = db.one(
        "SELECT state, state_reason, agent_credential, started_at, finished_at,"
        " model_config_snapshot FROM jobs WHERE id = :id",
        id=run_id,
    )
    assert job.state == "succeeded" and job.state_reason is None
    assert job.agent_credential is None and job.started_at and job.finished_at
    assert job.model_config_snapshot["model"] == "fake:1b"
    assert job.model_config_snapshot["token_budget"] == 200_000
    report = db.one("SELECT outcome, floor, claims FROM reports WHERE job_id = :id", id=run_id)
    assert (report.outcome, report.floor) == ("adopt_with_caution", "adopt_with_caution")
    assert report.claims == [{"statement": "c", "step": 2, "source_url": None}]
    steps = db.all(
        "SELECT s.step, s.node, s.tool, s.args_hash, s.status, r.result FROM job_steps s"
        " LEFT JOIN tool_results r ON r.step_id = s.id WHERE s.job_id = :id ORDER BY s.step",
        id=run_id,
    )
    assert [(s.step, s.node, s.tool, s.status) for s in steps] == [
        (1, "assess", "assess_package", "completed"),
        (2, "execute", "osv_lookup", "completed"),
    ]
    assert steps[1].args_hash == args_hash({"name": "urllib3"})
    assert steps[0].result["outcome"]["outcome"] == "adopt_with_caution"
    # Every tool call was made with the user's token, renewed by the agent client.
    assert h.runners[0].tokens == ["access-1", "access-1"]
    assert checkpoints(db, run_id) == 0  # only kept for resuming


@pytest.mark.postgres
async def test_a_run_without_a_usable_model_report_needs_review(db: Database) -> None:
    run_id = db.new_run()
    below = submit("no_blocking_findings", 1)  # looser than the floor: rejected, twice
    model = ScriptedChatModel(answers=[say("."), below, submit("no_blocking_findings", 1)])
    fake = FakeRunner(results={"assess_package": assessment()})
    async with harness(db, model, fake) as h:
        assert await assessment_run({"context": h.context}, str(run_id)) == "needs_review"
    job = db.one("SELECT state, state_reason FROM jobs WHERE id = :id", id=run_id)
    assert job.state == "needs_review" and job.state_reason
    rejected = db.one("SELECT model_report_rejected FROM reports WHERE job_id = :id", id=run_id)
    assert rejected[0] is True


@pytest.mark.postgres
async def test_a_cancelled_run_is_not_run(db: Database) -> None:
    run_id = db.new_run()
    db.cancel(run_id)
    fake = FakeRunner()
    async with harness(db, script(), fake) as h:
        assert await assessment_run({"context": h.context}, str(run_id)) == "skipped"
    assert fake.calls == [] and h.keycloak.renewals == []


@pytest.mark.postgres
async def test_a_run_cancelled_midway_stops_and_writes_nothing_more(db: Database) -> None:
    run_id = db.new_run()

    def osv(arguments: dict[str, Any]) -> dict[str, Any]:
        db.cancel(run_id)  # the user cancels while the tool runs
        return {"status": "completed", "advisories": []}

    fake = FakeRunner(results={"assess_package": assessment(), "osv_lookup": osv})
    async with harness(db, script(), fake) as h:
        assert await assessment_run({"context": h.context}, str(run_id)) == "stopped"
    assert db.one("SELECT state FROM jobs WHERE id = :id", id=run_id)[0] == "cancelled"
    assert db.all("SELECT 1 FROM reports WHERE job_id = :id", id=run_id) == []
    assert checkpoints(db, run_id) == 0


@pytest.mark.postgres
async def test_an_ended_sign_in_ends_the_run_on_the_rules_reasons(db: Database) -> None:
    run_id = db.new_run()
    fake = FakeRunner()
    async with harness(db, script(), fake, keycloak=FakeKeycloak(refuse=True)) as h:
        assert await assessment_run({"context": h.context}, str(run_id)) == "needs_review"
    assert fake.calls == []  # no tool was called without the user's token
    job = db.one("SELECT state, state_reason, agent_credential FROM jobs WHERE id = :id", id=run_id)
    assert job.state == "needs_review" and job.agent_credential is None
    assert AUTHORIZATION_ENDED in job.state_reason
    step = db.one("SELECT status, error FROM job_steps WHERE job_id = :id", id=run_id)
    assert step.status == "failed" and "couldn't be reached" in step.error


@pytest.mark.postgres
async def test_the_time_budget_ends_the_run_on_the_rules_reasons(db: Database) -> None:
    run_id = db.new_run()
    now = [time.time()]

    def assess(arguments: dict[str, Any]) -> dict[str, Any]:
        now[0] = 10**12  # long past the 15 minutes once the assessment is back
        return assessment("avoid", rationale="Malicious.")

    fake = FakeRunner(results={"assess_package": assess})
    async with harness(db, script(), fake, clock=lambda: now[0]) as h:
        assert await assessment_run({"context": h.context}, str(run_id)) == "needs_review"
    report = db.one("SELECT outcome, summary FROM reports WHERE job_id = :id", id=run_id)
    assert report.outcome == "avoid" and "Malicious." in report.summary  # never below the floor
    reason = db.one("SELECT state_reason FROM jobs WHERE id = :id", id=run_id)[0]
    assert TIME_USED_UP in reason
    assert [c[0] for c in fake.calls] == ["assess_package"]


@pytest.mark.postgres
async def test_a_run_interrupted_too_often_is_marked_failed(db: Database) -> None:
    run_id = db.new_run()
    fake = FakeRunner()
    async with harness(db, script(), fake) as h:
        ctx = {"context": h.context, "job_try": RUN_TRIES + 1}
        assert await assessment_run(ctx, str(run_id)) == "failed"
    job = db.one("SELECT state, state_reason, agent_credential FROM jobs WHERE id = :id", id=run_id)
    assert (job.state, job.state_reason, job.agent_credential) == ("failed", TOO_MANY_TRIES, None)
    assert fake.calls == []


class Crash(BaseException):
    """The worker killed mid-run: nothing catches it."""


@pytest.mark.postgres
async def test_a_killed_run_resumes_from_its_checkpoint(db: Database) -> None:
    run_id = db.new_run()
    armed = [True]

    def osv(arguments: dict[str, Any]) -> dict[str, Any]:
        if armed[0]:
            armed[0] = False
            raise Crash
        return {"status": "completed", "advisories": []}

    fake = FakeRunner(results={"assess_package": assessment(), "osv_lookup": osv})
    model = script()
    async with harness(db, model, fake) as h:
        with pytest.raises(Crash):
            await assessment_run({"context": h.context, "job_try": 1}, str(run_id))
        assert checkpoints(db, run_id) > 0
        assert (
            await assessment_run({"context": h.context, "job_try": 2}, str(run_id)) == "succeeded"
        )
    assert [c[0] for c in fake.calls] == ["assess_package", "osv_lookup", "osv_lookup"]
    steps = db.all("SELECT step, status FROM job_steps WHERE job_id = :id ORDER BY step", id=run_id)
    assert [tuple(s) for s in steps] == [(1, "completed"), (2, "completed")]  # step 2's row reused
    # The resumed try renewed with the newest refresh token, kept from the first try.
    assert [r["refresh_token"] for r in h.keycloak.renewals] == ["refresh-1", "refresh-2"]


def test_untrusted_text_is_flagged_and_results_fit_the_column() -> None:
    data = {"readme": {"untrusted_content": "x"}, "files": [{"untrusted_content": "y"}]}
    assert untrusted_paths(data) == ["$.readme.untrusted_content", "$.files[0].untrusted_content"]
    assert "\\u0000" not in result_json({"text": "a\x00b"})
    assert "omitted" in result_json({"text": "x" * 2_000_000})


@pytest.mark.postgres
async def test_a_run_resumed_after_arqs_claim_lapsed_still_finishes(db: Database) -> None:
    # A killed worker's run is handed on only when arq's claim lapses, after the time budget plus
    # the grace (DS-65). The budget is per try, so the resumed try still has its own.
    run_id = db.new_run()
    armed = [True]

    def osv(arguments: dict[str, Any]) -> dict[str, Any]:
        if armed[0]:
            armed[0] = False
            raise Crash
        return {"status": "completed", "advisories": []}

    fake = FakeRunner(results={"assess_package": assessment(), "osv_lookup": osv})
    async with harness(db, script(), fake) as h:
        with pytest.raises(Crash):
            await assessment_run({"context": h.context, "job_try": 1}, str(run_id))
        # The run started 17 minutes ago, before the claim lapsed: more than the whole budget.
        with db.owner.begin() as c:
            c.execute(
                text("UPDATE jobs SET started_at = now() - interval '17 minutes' WHERE id = :id"),
                {"id": run_id},
            )
        outcome = await assessment_run({"context": h.context, "job_try": 2}, str(run_id))
    assert outcome == "succeeded"
    assert db.one("SELECT state_reason FROM jobs WHERE id = :id", id=run_id)[0] is None
