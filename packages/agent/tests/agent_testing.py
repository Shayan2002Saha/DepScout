"""A fake tool runner and provider for the agent's graph tests (DS-61)."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models import BaseChatModel

from depscout_agent.tools import ToolResult, ToolSpec
from depscout_guards.testing import SteadyJudgeModel
from depscout_llm.profiles import CapabilityProfile, profile_for
from depscout_llm.testing import ScriptedChatModel

PACKAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "version": {"type": "string"}},
    "required": ["name"],
    "additionalProperties": False,
}
TOOLS = [
    ToolSpec("assess_package", "The full assessment.", PACKAGE_SCHEMA),
    ToolSpec("osv_lookup", "Known vulnerabilities.", PACKAGE_SCHEMA),
    ToolSpec(
        "list_versions",
        "Release history.",
        {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    ),
    ToolSpec(
        "get_job_status",
        "A job's state.",
        {"type": "object", "properties": {"job_id": {"type": "string"}}},
    ),
    ToolSpec(
        "get_job_result",
        "A job's result.",
        {"type": "object", "properties": {"job_id": {"type": "string"}}},
    ),
]
ADVISORY_URL = "https://osv.dev/vulnerability/GHSA-v845-jxx5-vc9f"


def assessment(
    outcome: str = "adopt_with_caution", rationale: str = "Known vulnerabilities."
) -> dict[str, Any]:
    return {
        "name": "urllib3",
        "version": "1.26.5",
        "rules_version": "2",
        "outcome": {"outcome": outcome, "rationale": rationale},
        "findings": [{"code": "vuln.known", "evidence": [{"source": ADVISORY_URL}]}],
    }


@dataclass
class FakeRunner:
    """Answers tool calls from a table; records every call."""

    results: dict[str, Any] = field(default_factory=dict)  # tool name → data, or a callable
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    tools: list[ToolSpec] = field(default_factory=lambda: list(TOOLS))

    async def list_tools(self) -> list[ToolSpec]:
        return self.tools

    async def call(
        self, name: str, arguments: dict[str, Any], *, job_id: str | None = None,
        on_job: Any = None,
    ) -> ToolResult:  # fmt: skip
        self.calls.append((name, arguments))
        answer = self.results.get(name, {"status": "completed", "tool": name})
        if callable(answer):
            answer = answer(arguments)
        if isinstance(answer, ToolResult):
            return answer
        return ToolResult(True, data=answer, job_id="job-1" if name == "assess_package" else None)


@dataclass
class ScriptedProvider:
    chat: ScriptedChatModel
    profile: CapabilityProfile = field(default_factory=lambda: profile_for("qwen3.5:4b"))
    name: str = "scripted"
    model: str = "fake:1b"
    judge_logprobs: bool = True

    def chat_model(self) -> BaseChatModel:
        return self.chat

    def judge_model(self) -> BaseChatModel:
        return SteadyJudgeModel()  # a judge that finds nothing (the guard tests use their own)


def report(
    outcome: str, *claims: tuple[str, int] | tuple[str, int, str], summary: str = "Summary."
) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "summary": summary,
        "claims": [
            {"statement": c[0], "step": c[1], **({"source_url": c[2]} if len(c) > 2 else {})}
            for c in claims
        ],
    }


def everything_sent(model: ScriptedChatModel) -> str:
    return json.dumps([[m.content for m in prompt] for prompt in model.received], default=str)


Answer = Callable[[dict[str, Any]], Any]
