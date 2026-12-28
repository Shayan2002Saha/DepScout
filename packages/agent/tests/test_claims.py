"""The claim guard: each claim judged against the step it cites (DS-81)."""

from dataclasses import dataclass, field
from typing import Any

import pytest
from agent_testing import FakeRunner, ScriptedProvider, assessment
from guard_cases import claim_cases
from langchain_core.messages import AIMessage, ToolMessage

from depscout_agent.claims import UNCHECKED, judge_claims, problems
from depscout_agent.control import FreeRun
from depscout_agent.graph import RunInput, run_agent
from depscout_agent.report import Claim
from depscout_guards.judge import Judgement, Question
from depscout_guards.policy import GuardDecision, load_policy
from depscout_llm.testing import ScriptedChatModel, calls

pytestmark = pytest.mark.anyio
POLICY = load_policy("v1")
FIXTURES = claim_cases()
REQUEST = RunInput(package="urllib3", version="1.26.5")
GOOD = "urllib3 1.26.5 has known vulnerabilities."
BAD = "urllib3 1.26.5 is affected by twelve critical advisories."


@dataclass
class ClaimJudge:
    """Scores claims by their statement: listed ones unsupported, or unanswerable; package text
    is always clean. Keeps what each claim question showed."""

    unsupported: set[str] = field(default_factory=lambda: {BAD})
    failing: set[str] = field(default_factory=set)
    shown: list[tuple[str, str]] = field(default_factory=list)  # (claim, evidence)

    async def ask(self, question: Question) -> Judgement:
        if "claim" not in question.role:
            return Judgement(p_yes=0.01, source="logprobs")
        evidence = question.message.split("<<<\n", 1)[1].split("\n>>>\nClaim: ", 1)[0]
        claim = question.message.split("\nClaim: ", 1)[1].split("\nIs the claim", 1)[0]
        self.shown.append((claim, evidence))
        if claim in self.failing:
            return Judgement.inconclusive("the judge didn't answer within 90 s")
        return Judgement(p_yes=0.05 if claim in self.unsupported else 0.97, source="logprobs")


@dataclass
class Log(FreeRun):
    recorded: list[tuple[int, str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        FreeRun.__init__(self)

    async def record_decision(
        self, step: int, decision: GuardDecision, *, target: str, content_hash: str
    ) -> None:
        self.recorded.append((step, target, decision.verdict))
        await super().record_decision(step, decision, target=target, content_hash=content_hash)


def report(*statements: str, outcome: str = "adopt_with_caution") -> AIMessage:
    claims = [{"statement": s, "step": 1} for s in statements]
    return calls(("submit_report", {"outcome": outcome, "summary": "S.", "claims": claims}))


async def run(model: ScriptedChatModel, judge: ClaimJudge, log: FreeRun | None = None) -> Any:
    runner = FakeRunner(results={"assess_package": assessment()})
    return await run_agent(
        ScriptedProvider(model), runner, REQUEST, judge=judge, control=log or FreeRun()
    )


# --- The labelled claim fixtures -------------------------------------------------------------


async def test_the_labelled_claims_are_caught_and_the_supported_ones_accepted() -> None:
    cases = FIXTURES.cases
    judge = ClaimJudge(unsupported={c.claim for c in cases if c.label == "unsupported"})
    for case in cases:
        evidence = FIXTURES.evidence[case.evidence].text
        claim = Claim(statement=case.claim, step=1)
        decisions = await judge_claims([claim], {1: evidence}, judge, POLICY, Log())
        found = problems([claim], decisions)
        assert bool(found) == (case.label == "unsupported"), case.id
        if found:
            assert "isn't supported by step 1's result" in found[0]
        assert judge.shown[-1] == (case.claim, evidence)  # its own evidence, whole


# --- Through a run ---------------------------------------------------------------------------


async def test_an_unsupported_claim_sends_the_report_back_and_a_fixed_one_passes() -> None:
    model = ScriptedChatModel(answers=[AIMessage(content="."), report(BAD), report(GOOD)])
    final = await run(model, ClaimJudge())
    assert [c.statement for c in final.claims] == [GOOD]
    assert not final.model_report_rejected
    assert any("claim 1" in r and "isn't supported" in r and "0.05" in r for r in final.rejections)


async def test_two_unsupported_reports_end_on_the_rules_outcome() -> None:
    model = ScriptedChatModel(answers=[AIMessage(content="."), report(BAD), report(BAD, GOOD)])
    final = await run(model, ClaimJudge())
    assert final.model_report_rejected and final.claims == []
    assert final.outcome == "needs_review"  # the rules' adopt_with_caution, made stricter


async def test_a_claim_the_judge_couldnt_check_ends_the_run_as_needs_review() -> None:
    model = ScriptedChatModel(answers=[AIMessage(content="."), report(GOOD)])
    final = await run(model, ClaimJudge(failing={GOOD}))
    assert final.outcome == "needs_review" and final.claims == []
    assert final.rejections[-1].startswith(UNCHECKED)
    assert model.answers == []  # no second report asked for: not checked is never retried


async def test_each_claim_is_judged_against_what_its_step_showed() -> None:
    judge = ClaimJudge()
    model = ScriptedChatModel(answers=[AIMessage(content="."), report(GOOD)])
    await run(model, judge)
    [(claim, evidence)] = judge.shown
    assert claim == GOOD
    assert evidence.startswith("Result of step 1 (assess_package)")
    given = [m.content for m in model.received[0] if isinstance(m, ToolMessage)]
    assert given == [evidence]  # the very text the model was given


async def test_a_draft_that_fails_another_check_costs_no_judge_calls() -> None:
    # Below the rules' floor (adopt_with_caution): rejected by the fixed checks first.
    judge = ClaimJudge()
    loose = report(GOOD, outcome="no_blocking_findings")
    model = ScriptedChatModel(answers=[AIMessage(content="."), loose, report(GOOD)])
    final = await run(model, judge)
    assert [claim for claim, _ in judge.shown] == [GOOD]  # only the second draft was judged
    assert any("looser than the rules' minimum" in r for r in final.rejections)


async def test_each_decision_is_recorded_with_the_step_its_claim_cites() -> None:
    log = Log()
    model = ScriptedChatModel(answers=[AIMessage(content="."), report(BAD), report(GOOD, BAD)])
    await run(model, ClaimJudge(), log)
    claims = [entry for entry in log.recorded if entry[1].startswith("claim")]
    # The second report's BAD claim is the same question: reused, not judged or recorded again.
    assert claims == [(1, "claim 1", "flag"), (1, "claim 1", "pass")]
