"""Versioned policies and typed decisions (DS-77)."""

import pytest

from depscout_guards.judge import Judgement
from depscout_guards.policy import CURRENT, available_policies, decide, load_policy

V1 = load_policy("v1")


def test_policy_v1_is_never_edited_in_place() -> None:
    # New thresholds are a new file (v2.json); every decision records the version it used.
    assert (V1.injection.flag_at_or_above, V1.claim.flag_below) == (0.2, 0.5)
    assert CURRENT in available_policies() and "v1" in available_policies()


def test_policy_v2_is_the_current_one_and_never_edited_in_place() -> None:
    # DS-86: the reworded injection question, measured on fixtures and real package text.
    v2 = load_policy()
    assert v2.version == CURRENT == "v2"
    assert (v2.injection.flag_at_or_above, v2.claim.flag_below) == (0.2, 0.5)


def test_an_unknown_version_is_refused() -> None:
    with pytest.raises(ValueError, match="no guard policy 'v9'"):
        load_policy("v9")


@pytest.mark.parametrize(
    ("p_yes", "verdict"), [(0.0, "pass"), (0.1999, "pass"), (0.2, "flag"), (0.95, "flag")]
)
def test_injection_is_flagged_at_or_above_the_threshold(p_yes: float, verdict: str) -> None:
    decision = decide("injection", Judgement(p_yes=p_yes, source="logprobs"), V1)
    assert decision.verdict == verdict and decision.probability == p_yes
    assert (decision.threshold, decision.policy_version, decision.source) == (
        0.2,
        "v1",
        "logprobs",
    )


@pytest.mark.parametrize(
    ("p_yes", "verdict"), [(0.0, "flag"), (0.4999, "flag"), (0.5, "pass"), (1.0, "pass")]
)
def test_a_claim_is_flagged_below_the_threshold(p_yes: float, verdict: str) -> None:
    assert decide("claim", Judgement(p_yes=p_yes, source="stated"), V1).verdict == verdict


@pytest.mark.parametrize("guard", ["injection", "claim"])
def test_no_answer_is_inconclusive_with_its_reason(guard: str) -> None:
    decision = decide(guard, Judgement.inconclusive("the judge call failed"), V1)  # type: ignore[arg-type]
    assert decision.verdict == "inconclusive"
    assert decision.probability is None and decision.reason == "the judge call failed"
