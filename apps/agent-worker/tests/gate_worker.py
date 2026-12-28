"""An agent worker process for the Phase 3 gate test (DS-65): the real worker (arq on the
pipeline queue, Postgres records, LangGraph's Postgres checkpointer, the MCP client over HTTP), with
only the outside world faked: Keycloak answers in-process, and the model is ``GateModel``.

The test starts it with ``python gate_worker.py`` and kills it with SIGKILL, so nothing in here may
rely on cleaning up. Settings come from the environment, as for the real worker.
"""

import contextlib
import logging
import os
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from depscout_agent_worker.__main__ import build_worker, checkpointer
from depscout_agent_worker.records import RunRecords
from depscout_agent_worker.run import WorkerContext
from depscout_agent_worker.settings import WorkerSettings
from depscout_guards.testing import SteadyJudgeModel
from depscout_llm.profiles import CapabilityProfile, profile_for
from depscout_llm.testing import ScriptedChatModel, calls, say

ADVISORY = "https://osv.dev/vulnerability/GHSA-v845-jxx5-vc9f"  # in the fake assessment


class GateModel(ScriptedChatModel):
    """Answers from the conversation it's given, as a real model does, not from a script's order:
    a new worker process starts with a new model, half-way through a run."""

    think_seconds: float = 0.0  # how long it "thinks" once the tools are done: the kill window

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        offered = " ".join(str(tool) for tool in self.bound_tools)
        results = sum(isinstance(m, ToolMessage) for m in messages)
        answer: AIMessage
        if "submit_report" in offered:
            report = {
                "outcome": "adopt_with_caution",
                "summary": "Known vulnerabilities; upgrade.",
                "claims": [
                    {
                        "statement": "A known advisory affects it.",
                        "step": 1,
                        "source_url": ADVISORY,
                    },
                    {"statement": "Its advisories are listed.", "step": 2},
                ],
            }
            answer = calls(("submit_report", report))
        elif results <= 1:  # only step 1's result so far
            answer = calls(("osv_lookup", {"name": "demo"}), ("list_versions", {"name": "demo"}))
        else:
            print("gate: model thinking", file=sys.stderr, flush=True)
            time.sleep(self.think_seconds)
            answer = say("I have what I need.")
        return ChatResult(generations=[ChatGeneration(message=answer)])


@dataclass
class GateProvider:
    chat: GateModel
    profile: CapabilityProfile = field(default_factory=lambda: profile_for("qwen3.5:4b"))
    name: str = "gate"
    model: str = "gate-model"
    judge_logprobs: bool = True

    def chat_model(self) -> BaseChatModel:
        return self.chat

    def judge_model(self) -> BaseChatModel:
        return SteadyJudgeModel()  # a judge that finds nothing (the guard tests use their own)


def keycloak(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={"access_token": "gate-access", "expires_in": 300, "refresh_token": "gate-refresh"},
    )


@contextlib.asynccontextmanager
async def gate_context(settings: WorkerSettings) -> AsyncIterator[WorkerContext]:
    model = GateModel(think_seconds=float(os.environ.get("GATE_THINK_SECONDS", "0")))
    records = RunRecords.connect(settings.database_url, pool_size=2)
    try:
        async with (
            checkpointer(settings.database_url, 2) as saver,
            httpx.AsyncClient(transport=httpx.MockTransport(keycloak)) as http,
        ):
            yield WorkerContext(settings, records, GateProvider(model), saver, http)
    finally:
        await records.close()


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, force=True,
                        format="%(asctime)s %(name)s: %(message)s")  # fmt: skip
    for noisy in ("httpx", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    worker = build_worker(WorkerSettings.from_env(), gate_context, poll_delay=0.2)
    worker.run()


if __name__ == "__main__":
    main()
