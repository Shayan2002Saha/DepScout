"""A run's final state from its report (run_state), DS-103: nothing to assess is a finished run."""

from depscout_agent.report import Claim, FinalReport
from depscout_agent_worker.run import RULES_ONLY, run_state


def final(**values: object) -> FinalReport:
    base: dict[str, object] = {
        "outcome": "avoid", "floor": "avoid", "rules_version": "3", "summary": "Why.",
        "claims": [], "model_report_rejected": False, "rejections": [], "steps": [],
        "model": "fake:1b",
    }  # fmt: skip
    return FinalReport.model_validate(base | values)


def test_a_standing_report_succeeds() -> None:
    claims = [Claim(statement="s", step=1)]
    assert run_state(final(claims=claims)) == ("succeeded", None)


def test_nothing_to_assess_is_a_finished_run_not_one_to_review() -> None:
    # litellm 1.82.8: removed from PyPI and malicious; the rules' Avoid is the answer.
    assert run_state(final(nothing_to_assess=True)) == ("succeeded", None)


def test_a_run_ended_early_still_needs_review_even_with_nothing_to_assess() -> None:
    assert run_state(final(nothing_to_assess=True), ended="the run's time budget was used up") == (
        "needs_review",
        "the run's time budget was used up",
    )


def test_a_refused_report_or_no_report_needs_review() -> None:
    assert run_state(final(model_report_rejected=True)) == ("needs_review", RULES_ONLY)
    assert run_state(final(summary="The assessment couldn't complete.")) == (
        "needs_review",
        "The assessment couldn't complete.",
    )
