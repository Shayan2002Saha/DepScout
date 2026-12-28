"""Run control, token budgets and resuming from a checkpoint (DS-62)."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest
from agent_testing import FakeRunner, ScriptedProvider, assessment
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from depscout_agent.control import FreeRun, RunStopped
from depscout_agent.graph import REPORT_RESERVE, RunInput, run_agent, usage
from depscout_agent.report import FinalReport
from depscout_agent.tools import ToolResult
from depscout_llm.testing import ScriptedChatModel, calls, say

pytestmark = pytest.mark.anyio
REQUEST = RunInput(package="urllib3", version="1.26.5", question="Which version?")


def submit(outcome: str = "adopt_with_caution") -> AIMessage:
    report = {"outcome": outcome, "summary": "S.", "claims": [{"statement": "c", "step": 1}]}
    return calls(("submit_report", report))


def costing(message: AIMessage, tokens_in: int, tokens_out: int) -> AIMessage:
    message.usage_metadata = {
        "input_tokens": tokens_in, "output_tokens": tokens_out,
        "total_tokens": tokens_in + tokens_out,
    }  # fmt: skip
    return message


@dataclass
class Recorder(FreeRun):
    """A control that records what the graph tells it, and can end or stop the run."""

    end_at: str | None = None  # end the run with a reason before this node
    stop_at: str | None = None  # stop the run (cancelled) before this node
    nodes: list[str] = field(default_factory=list)
    steps: list[tuple[int, str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        FreeRun.__init__(self)  # guard decisions, kept in memory

    async def before(self, node: str, state: Mapping[str, Any]) -> str | None:
        self.nodes.append(node)
        if node == self.stop_at:
            raise RunStopped
        return "the run's time budget was used up" if node == self.end_at else None

    async def run_step(
        self, number: int, node: str, tool: str, arguments: dict[str, Any],
        call: Callable[[], Awaitable[ToolResult]],
    ) -> ToolResult:  # fmt: skip
        self.steps.append((number, node, tool))
        return await call()


async def test_the_control_is_told_each_node_and_each_step() -> None:
    model = ScriptedChatModel(
        answers=[calls(("osv_lookup", {"name": "urllib3"})), say("."), submit()]
    )
    control = Recorder()
    await run_agent(ScriptedProvider(model), FakeRunner(results={"assess_package": assessment()}),
                    REQUEST, control=control)  # fmt: skip
    assert control.nodes == ["assess", "plan", "execute", "plan", "synthesize", "output_guard"]
    assert control.steps == [(1, "assess", "assess_package"), (2, "execute", "osv_lookup")]


@pytest.mark.parametrize("node", ["plan", "execute", "synthesize", "output_guard"])
async def test_a_reason_ends_the_run_on_the_rules_reasons(node: str) -> None:
    model = ScriptedChatModel(
        answers=[calls(("osv_lookup", {"name": "urllib3"})), say("."), submit(), submit()]
    )
    runner = FakeRunner(results={"assess_package": assessment("avoid", rationale="Malicious.")})
    final = await run_agent(ScriptedProvider(model), runner, REQUEST, control=Recorder(end_at=node))
    assert final.outcome == "avoid" and final.floor == "avoid"  # never looser than the floor
    assert "time budget was used up" in final.summary and "Malicious." in final.summary
    assert "time budget" in final.rejections[-1]


async def test_a_reason_before_the_assessment_ends_without_a_floor() -> None:
    runner = FakeRunner()
    final = await run_agent(ScriptedProvider(ScriptedChatModel()), runner, REQUEST,
                            control=Recorder(end_at="assess"))  # fmt: skip
    assert final.outcome == "needs_review" and runner.calls == []


@pytest.mark.parametrize("node", ["assess", "plan", "synthesize"])
async def test_a_stopped_run_stops_at_once(node: str) -> None:
    model = ScriptedChatModel(answers=[say("."), submit()])
    runner = FakeRunner(results={"assess_package": assessment()})
    with pytest.raises(RunStopped):
        await run_agent(ScriptedProvider(model), runner, REQUEST, control=Recorder(stop_at=node))


async def test_tokens_are_counted_from_the_models_usage_figures() -> None:
    model = ScriptedChatModel(answers=[
        costing(calls(("osv_lookup", {"name": "urllib3"})), 5000, 100),
        costing(say("."), 6000, 50),
        costing(submit(), 7000, 300),
    ])  # fmt: skip
    final = await run_agent(
        ScriptedProvider(model), FakeRunner(results={"assess_package": assessment()}), REQUEST
    )
    assert (final.tokens_in, final.tokens_out) == (18000, 450)


def test_a_model_without_usage_figures_gets_an_estimate() -> None:
    from langchain_core.messages import HumanMessage

    tokens_in, tokens_out = usage([HumanMessage("x" * 4000)], [AIMessage(content="y" * 400)])
    assert (tokens_in, tokens_out) == (1000, 100)  # about 4 characters a token


async def test_the_token_budget_stops_planning_but_leaves_room_for_the_report() -> None:
    budget = 50_000
    model = ScriptedChatModel(answers=[
        # Nearly used up after this answer.
        costing(calls(("osv_lookup", {"name": "urllib3"})), budget - REPORT_RESERVE, 10),
        costing(submit(), 5000, 100),
    ])  # fmt: skip
    runner = FakeRunner(results={"assess_package": assessment()})
    final = await run_agent(ScriptedProvider(model), runner, REQUEST, token_budget=budget)
    assert [c[0] for c in runner.calls] == ["assess_package", "osv_lookup"]  # no more tools after
    assert final.outcome == "adopt_with_caution" and not final.model_report_rejected


async def test_a_used_up_token_budget_ends_on_the_rules_reasons() -> None:
    model = ScriptedChatModel(answers=[costing(say("."), 60_000, 10)])
    runner = FakeRunner(results={"assess_package": assessment()})
    final = await run_agent(ScriptedProvider(model), runner, REQUEST, token_budget=50_000)
    assert final.outcome == "needs_review" and "token budget was used up" in final.summary


class Crash(BaseException):
    """A worker killed mid-run: nothing in the graph catches it."""


async def test_an_interrupted_run_resumes_from_its_last_completed_node() -> None:
    crash_once = {"armed": True}

    def osv(arguments: dict[str, Any]) -> dict[str, Any]:
        if crash_once["armed"]:
            crash_once["armed"] = False
            raise Crash
        return {"status": "completed", "advisories": []}

    runner = FakeRunner(results={"assess_package": assessment(), "osv_lookup": osv})
    model = ScriptedChatModel(
        answers=[calls(("osv_lookup", {"name": "urllib3"})), say("."), submit()]
    )
    saver = InMemorySaver()
    with pytest.raises(Crash):  # killed during step 2, after assess and plan were saved
        await run_agent(
            ScriptedProvider(model), runner, REQUEST, checkpointer=saver, thread_id="run-1"
        )
    final = await run_agent(
        ScriptedProvider(model), runner, REQUEST, checkpointer=saver, thread_id="run-1"
    )
    assert [c[0] for c in runner.calls] == ["assess_package", "osv_lookup", "osv_lookup"]
    assert sum(1 for c in runner.calls if c[0] == "assess_package") == 1  # assess wasn't redone
    assert isinstance(final, FinalReport) and [s.number for s in final.steps] == [1, 2]
    # Asking again for a finished run returns its report; nothing runs again.
    again = await run_agent(
        ScriptedProvider(model), runner, REQUEST, checkpointer=saver, thread_id="run-1"
    )
    assert again == final and len(runner.calls) == 3
