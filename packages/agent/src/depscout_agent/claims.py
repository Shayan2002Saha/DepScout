"""The claim guard: each claim in a report judged against the step it cites (DS-81; ADR-0007).

The output guard's fixed checks make sure a claim cites a real step that succeeded, and that its
link is in that step's result. They can't tell whether the claim says what the step shows: Phase
3's live runs found "12.x is safe" over an advisory list and "pluggy is not safe" over a note the
rules deliberately weigh down. So each claim is put to the judge, the run's own model, as the
claim question, against exactly what the model saw for that step (its digest, or its capped
result).

- A claim below policy's threshold is unsupported: the report goes back, like the other checks.
- A claim the judge couldn't answer about means the report's claims couldn't be checked: the run
  ends as ``needs_review`` (never accepted unchecked).
- Each decision is recorded with the step the claim cites (``claim 1``, ``claim 2``...), and a
  resumed run reuses it; a rewritten claim is different text, judged afresh.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from depscout_agent.injection import DecisionLog
from depscout_agent.report import Claim
from depscout_guards.judge import DecisionModel
from depscout_guards.policy import GuardDecision, Policy, decide
from depscout_guards.questions import claim_question

UNCHECKED = "the report's claims couldn't be checked"
QUOTED = 120  # of a claim, in a rejection


async def judge_claims(
    claims: Sequence[Claim],
    seen: Mapping[int, str],
    judge: DecisionModel,
    policy: Policy,
    log: DecisionLog,
) -> list[GuardDecision]:
    """One decision per claim, in order. ``seen`` is each step's text as the model saw it."""
    decisions: list[GuardDecision] = []
    for index, claim in enumerate(claims, start=1):
        question = claim_question(claim.statement, seen.get(claim.step, ""))
        key = question.content_hash
        decision = await log.known_decision("claim", key, policy.version)
        if decision is None:
            decision = decide("claim", await judge.ask(question), policy)
            await log.record_decision(
                claim.step, decision, target=f"claim {index}", content_hash=key
            )
        decisions.append(decision)
    return decisions


def problems(claims: Sequence[Claim], decisions: Sequence[GuardDecision]) -> list[str]:
    """Why the report goes back: each unsupported claim, with its score."""
    found = []
    for index, (claim, decision) in enumerate(zip(claims, decisions, strict=True), start=1):
        if decision.verdict == "flag" and decision.probability is not None:
            statement = claim.statement[:QUOTED] + ("…" if len(claim.statement) > QUOTED else "")
            found.append(
                f"claim {index} (\"{statement}\") isn't supported by step {claim.step}'s result "
                f"(score {decision.probability:.2f}, policy {decision.policy_version}): state "
                f"only what step {claim.step} shows"
            )
    return found


def unanswered(decisions: Sequence[GuardDecision]) -> list[str]:
    """The judge's reasons for each claim it couldn't answer about."""
    return [d.reason or "no answer" for d in decisions if d.verdict == "inconclusive"]


def seen_by_step(steps: Sequence[Mapping[str, Any]]) -> dict[int, str]:
    """Each successful step's text as the model saw it."""
    return {int(s["number"]): str(s.get("shown") or s["evidence"]) for s in steps if s["ok"]}
