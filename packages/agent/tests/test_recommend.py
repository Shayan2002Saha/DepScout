"""A recommended release must have been checked (DS-66).

Three live runs recommended releases the model never looked at; one was wrong: "13.0.0, or any
version from the 12.x series onwards" for pillow, where every 12.x release carries a critical
advisory fixed only in 13.0.0.
"""

from typing import Any

import pytest
from agent_testing import FakeRunner, ScriptedProvider, assessment, report
from langchain_core.messages import AIMessage

from depscout_agent.digest import assessment_digest
from depscout_agent.graph import MAX_RESULT_CHARS, RunInput, run_agent
from depscout_agent.recommend import recommended, unchecked
from depscout_llm.testing import ScriptedChatModel, calls, say

pytestmark = pytest.mark.anyio
PILLOW = RunInput(package="pillow", version="10.3", question="Is it safe? If not, which to use?")


@pytest.mark.parametrize(
    ("text", "releases"),
    [
        # The live runs' own words.
        ("The latest safe version is pillow 13.0.0, or any version from the 12.x series onwards.",
         ["13.0.0", "12.x"]),
        ("You should use an existing stable version like Pillow 10.4.0 or later instead.",
         ["10.4.0"]),
        ("Upgrade to 2.8.0, which should fix all the security issues.", ["2.8.0"]),
        ("We recommend version 3.1.4.", ["3.1.4"]),
        ("2.0.1 is the recommended release.", ["2.0.1"]),
        # Not recommendations.
        ("pillow 3.10 does not exist; the nearest are 3.4.2 and 4.0.0, the latest 13.0.0.", []),
        ("Version 4.0.0 has 71 known vulnerabilities.", []),
        ("I used 2 tools.", []),
    ],
)  # fmt: skip
def test_recommendations_are_found_by_their_wording(text: str, releases: list[str]) -> None:
    assert recommended(text) == releases


def test_a_release_is_checked_by_an_osv_lookup_on_it_or_by_step_one() -> None:
    steps = [
        {"tool": "osv_lookup", "ok": True, "arguments": {"name": "pillow", "version": "13.0"}},
        {"tool": "osv_lookup", "ok": False, "arguments": {"name": "pillow", "version": "12.1.0"}},
        {"tool": "list_versions", "ok": True, "arguments": {"name": "pillow"}},
    ]
    texts = ["Use 13.0.0, 12.1.0 or 11.0.0.", "Or stay on 10.3.0 or later."]
    # 13.0 == 13.0.0; a failed lookup checks nothing; 10.3 is the assessed release.
    assert unchecked(texts, steps, "10.3") == ["12.1.0", "11.0.0"]
    assert unchecked(["Use the 12.x series."], steps, "10.3") == ["12.x"]  # never checkable


def test_a_lookup_on_a_release_that_isnt_on_pypi_checks_nothing() -> None:
    # pillow, live: "14.0.0, which has no known vulnerabilities". There is no 14.0.0.
    inconclusive = (
        '{"check": "osv_lookup", "status": "inconclusive",'
        ' "reason": "pillow has no release 14.0.0 on PyPI"}'
    )
    steps = [{"tool": "osv_lookup", "ok": True, "evidence": inconclusive,
              "arguments": {"name": "pillow", "version": "14.0.0"}}]  # fmt: skip
    assert unchecked(["Upgrade to 14.0.0."], steps, "10.3") == ["14.0.0"]


def recommending(release: str, step: int = 1) -> AIMessage:
    return calls(("submit_report", report("avoid", (f"Use {release} instead.", step))))


async def test_an_unchecked_recommendation_sends_the_run_back_to_check_it() -> None:
    model = ScriptedChatModel(answers=[
        say("Step 1 answers it."),
        recommending("13.0.0"),  # unchecked: back to planning, once
        calls(("osv_lookup", {"name": "pillow", "version": "13.0.0"})),
        say("13.0.0 is clean."),
        recommending("13.0.0", step=2),  # now checked
    ])  # fmt: skip
    runner = FakeRunner(results={"assess_package": assessment("avoid")})
    final = await run_agent(ScriptedProvider(model), runner, PILLOW)
    assert ("osv_lookup", {"name": "pillow", "version": "13.0.0"}) in runner.calls
    assert final.rejections[0].startswith("Before the report: it recommends 13.0.0")
    assert final.claims[0].statement == "Use 13.0.0 instead." and not final.model_report_rejected
    # The planner was told which release to check.
    assert any("recommends 13.0.0" in str(m.content) for m in model.received[2])


async def test_a_second_unchecked_recommendation_is_rejected_like_any_report() -> None:
    model = ScriptedChatModel(answers=[
        say("."),
        recommending("13.0.0"),  # back to planning
        say("I won't check it."),
        recommending("13.0.0"),  # still unchecked: rejected
        calls(("submit_report", report("avoid", ("Avoid this release.", 1)))),
    ])  # fmt: skip
    runner = FakeRunner(results={"assess_package": assessment("avoid")})
    final = await run_agent(ScriptedProvider(model), runner, PILLOW)
    assert "which no step of this run checked with osv_lookup" in final.rejections[1]
    assert final.claims[0].statement == "Avoid this release." and not final.model_report_rejected


async def test_a_whole_series_is_never_accepted_as_checked() -> None:
    model = ScriptedChatModel(answers=[
        say("."),
        recommending("the 12.x series"),
        say("."),
        recommending("the 12.x series"),
        recommending("the 12.x series"),
    ])  # fmt: skip
    runner = FakeRunner(results={"assess_package": assessment("avoid")})
    final = await run_agent(ScriptedProvider(model), runner, PILLOW)
    assert final.model_report_rejected and final.outcome == "avoid"  # the rules' own reasons


def test_the_step_one_digest_shows_each_advisorys_fixed_releases() -> None:
    advisory = "GHSA-332p-7hrc-92wf"
    data: dict[str, Any] = {
        "name": "pillow", "version": "10.3", "rules_version": "3", "notes": [],
        "outcome": {"outcome": "avoid", "rationale": "Critical."},
        "findings": [{"check": "osv_lookup", "code": "vuln.known_vulnerability",
                      "title": f"{advisory}: known vulnerability affecting pillow 10.3",
                      "severity": "critical", "confidence": "high", "effect": "avoid"}],
        "checks": {"osv": {"check": "osv_lookup", "status": "completed", "findings": [],
                           "data": {"advisories": [{"id": advisory,
                                                    "fixed_versions": ["13.0.0"]}]}}},
    }  # fmt: skip
    digest = assessment_digest(1, data, MAX_RESULT_CHARS)
    assert digest is not None and "| fixed in: 13.0.0" in digest


@pytest.mark.parametrize(
    ("rule", "outcome", "why"),
    [
        ("no_such_release", "needs_review",
         "pillow has no release 10.3.1 with files on PyPI, so there is nothing to assess"),
        ("not_on_pypi", "avoid", "pilow isn't on PyPI; someone could register it"),
    ],
)  # fmt: skip
async def test_nothing_to_assess_ends_the_run_after_the_rules(
    rule: str, outcome: str, why: str
) -> None:
    """A release (or a name) that doesn't exist: no plan, no more tools, no model call (DS-102)."""
    data = assessment(outcome, why) | {"reasons": [{"rule": rule, "outcome": outcome}]}
    model = ScriptedChatModel(answers=[])  # any call to the model would fail the run
    runner = FakeRunner(results={"assess_package": data})
    final = await run_agent(ScriptedProvider(model), runner, PILLOW)
    assert [name for name, _ in runner.calls] == ["assess_package"]
    assert model.received == []
    assert final.outcome == outcome and final.floor == outcome
    assert final.summary == why and not final.model_report_rejected and final.rejections == []
    assert final.nothing_to_assess  # a finished run, not one needing review (DS-103)
