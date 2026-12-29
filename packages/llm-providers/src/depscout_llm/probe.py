"""Test connection: a one-tool probe of the configured model (DS-60; PLAN.md).

The model is offered one tiny tool, ``add(a, b)``, and asked to add 2 and 3. The probe passes
only if the model answers with a **valid** call to ``add`` with ``a=2`` and ``b=3``: reaching the
server isn't enough, the model has to call tools properly. The result says how long it took.

    depscout-llm-probe        # settings from the environment; prints JSON; exit 0 if it passed

The agent workers run it when they start (DS-62) and log the result.
"""

import asyncio
import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from depscout_llm.provider import ModelProvider, provider_from_settings
from depscout_llm.settings import LlmSettings, SettingsError
from depscout_llm.toolcalls import check

ADD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "a": {"type": "integer", "description": "The first number."},
        "b": {"type": "integer", "description": "The second number."},
    },
    "required": ["a", "b"],
    "additionalProperties": False,
}
ADD_TOOL = {
    "type": "function",
    "function": {"name": "add", "description": "Add two whole numbers.", "parameters": ADD_SCHEMA},
}


@dataclass(frozen=True)
class ProbeResult:
    provider: str
    model: str
    passed: bool
    seconds: float
    detail: str


def failure(error: Exception) -> str:
    """What went wrong, without the error's own text: providers quote the API key in theirs
    ("Incorrect API key provided: sk-..."), so only the kind and HTTP status are kept (DS-85)."""
    status = getattr(error, "status_code", None) or getattr(
        getattr(error, "response", None), "status_code", None
    )
    return f"{type(error).__name__}" + (f" (HTTP {status})" if isinstance(status, int) else "")


async def run_probe(provider: ModelProvider) -> ProbeResult:
    started = time.monotonic()

    def result(passed: bool, detail: str) -> ProbeResult:
        seconds = round(time.monotonic() - started, 2)
        return ProbeResult(provider.name, provider.model, passed, seconds, detail)

    try:
        model = provider.chat_model().bind_tools([ADD_TOOL])
        answer = await model.ainvoke(
            [
                SystemMessage("You answer by calling the tools you are given."),
                HumanMessage("Use the add tool to add 2 and 3."),
            ]
        )
    except Exception as error:  # unreachable server, missing model, timeout: a failed probe
        return result(False, f"the model couldn't be asked: {failure(error)}")
    calls = getattr(answer, "tool_calls", [])
    if not calls:
        return result(False, "the model answered without calling the tool")
    call = calls[0]
    if problem := check(call, {"add": ADD_SCHEMA}):
        return result(False, f"the tool call was invalid: {problem}")
    if call["args"] != {"a": 2, "b": 3}:
        return result(False, f"the tool call had the wrong arguments: {call['args']}")
    return result(True, "a valid call to add(a=2, b=3)")


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=os.environ.get("DEPSCOUT_LOG_LEVEL", "INFO"))
    try:
        provider = provider_from_settings(LlmSettings.from_env())
    except SettingsError as error:
        print(f"depscout-llm-probe: {error}", file=sys.stderr)
        sys.exit(2)
    outcome = asyncio.run(run_probe(provider))
    print(json.dumps(asdict(outcome)))
    sys.exit(0 if outcome.passed else 1)


if __name__ == "__main__":
    main()
