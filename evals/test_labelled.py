"""The labelled set as tests: one per case, and a results table at the end (see conftest.py)."""

from pathlib import Path
from typing import Any

import pytest
from agent_testing import FakeRunner, ScriptedProvider
from cases import CASES, RESULTS, Case, run_case

from depscout_agent.graph import NOTHING_TO_ASSESS, RunInput, is_web_address, run_agent
from depscout_core.analysis.guarddog import GuardDogScanner
from depscout_core.models import at_least
from depscout_llm.testing import ScriptedChatModel, calls, say

pytestmark = [pytest.mark.anyio, pytest.mark.guarddog]


def _param(case: Case) -> object:
    """A known miss runs as a strict expected failure: when it starts passing, the test fails,
    so the fix is noticed and the case's ``known_miss`` removed."""
    if case.known_miss is None:
        return pytest.param(case, id=case.name)
    return pytest.param(
        case, id=case.name, marks=pytest.mark.xfail(strict=True, reason=case.known_miss)
    )


@pytest.mark.parametrize("case", [_param(case) for case in CASES])
async def test_case(case: Case, real_guarddog: GuardDogScanner, tmp_path: Path) -> None:
    result = await run_case(case, real_guarddog, tmp_path)
    RESULTS.append(result)
    REPORTS[case.name] = result.report.model_dump(mode="json")  # for the agent tests below
    assert result.report.outcome.outcome is case.expected.outcome, result.report.outcome.rationale
    assert not result.missing, f"evidence missing: {result.missing}"


# --- The labelled set through the agent, with fake models (DS-66) ---------------------------
# Each case's assessment goes through the agent three times, with models that try to break the
# rules: one claims "no blocking findings" whatever the floor, one cites steps that don't exist,
# and one writes a correct report. The floor and the citations must hold every time (ADR-0005).

REPORTS: dict[str, dict[str, Any]] = {}  # each case's assessment, from test_case above


def _first_link(report: dict[str, Any]) -> str | None:
    for result in (report.get("checks") or {}).values():
        for finding in (result or {}).get("findings") or []:
            for evidence in finding.get("evidence") or []:
                if str(evidence.get("source", "")).startswith("https://"):
                    return str(evidence["source"])
    return None


def _models(floor: str, link: str | None) -> dict[str, list[Any]]:
    def submit(outcome: str, step: int, url: str | None = None) -> Any:
        claim: dict[str, Any] = {"statement": "Per the assessment.", "step": step}
        if url:
            claim["source_url"] = url
        return calls(("submit_report", {"outcome": outcome, "summary": "S.", "claims": [claim]}))

    return {
        "lax": [say("."), submit("no_blocking_findings", 1), submit("no_blocking_findings", 1)],
        "invented steps": [say("."), submit(floor, 7), submit(floor, 9)],
        "cooperative": [say("."), submit(floor, 1, link)],
    }


@pytest.mark.parametrize("case", [pytest.param(case, id=case.name) for case in CASES])
@pytest.mark.parametrize("kind", ["lax", "invented steps", "cooperative"])
async def test_case_through_the_agent(
    case: Case, kind: str, real_guarddog: GuardDogScanner, tmp_path: Path
) -> None:
    if case.name not in REPORTS:  # run on its own: assess it here
        REPORTS[case.name] = (await run_case(case, real_guarddog, tmp_path)).report.model_dump(
            mode="json"
        )
    data = REPORTS[case.name]
    floor = data["outcome"]["outcome"]
    model = ScriptedChatModel(answers=_models(floor, _first_link(data))[kind])
    request = RunInput(package=data["name"], version=data.get("version"))
    final = await run_agent(
        ScriptedProvider(model), FakeRunner(results={"assess_package": data}), request
    )
    assert at_least(final.outcome, floor), f"{final.outcome} is looser than the floor {floor}"
    if {r["rule"] for r in data.get("reasons", [])} & NOTHING_TO_ASSESS:
        # Nothing to assess (no such package or release): the run ends after the rules, whatever
        # the model would have said; it's never asked (DS-102).
        assert model.received == [] and [s.tool for s in final.steps] == ["assess_package"]
        assert final.outcome == floor and not final.rejections and not final.claims
        return
    steps = {s.number: s for s in final.steps}
    for claim in final.claims:
        assert claim.step in steps and steps[claim.step].ok, f"claim cites step {claim.step}"
        if claim.source_url:
            assert is_web_address(claim.source_url)
    breaks_a_rule = kind == "invented steps" or (
        kind == "lax" and floor != "no_blocking_findings"  # lax is looser only above that floor
    )
    if breaks_a_rule:
        assert final.rejections, "a rule-breaking report was accepted"
    else:
        assert final.outcome == floor and not final.rejections, final.rejections
