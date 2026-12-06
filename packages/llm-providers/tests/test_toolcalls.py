"""Tool calls are checked against the tool's schema, with one repair attempt (DS-60)."""

from typing import Any

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from depscout_llm.testing import ScriptedChatModel, calls, say
from depscout_llm.toolcalls import InvalidToolCalls, ask_with_repair, check

OSV: dict[str, Any] = {
    "type": "object",
    "properties": {"name": {"type": "string"}, "version": {"type": "string"}},
    "required": ["name"],
    "additionalProperties": False,
}
SCHEMAS = {"osv_lookup": OSV}
ASK = [HumanMessage("Is idna 3.10 safe?")]

pytestmark = pytest.mark.anyio


def test_a_call_must_name_an_offered_tool_and_fit_its_schema() -> None:
    def call(name: str, args: dict[str, Any]) -> Any:
        return {"name": name, "args": args, "id": "1", "type": "tool_call"}

    assert check(call("osv_lookup", {"name": "idna"}), SCHEMAS) is None
    assert "no tool 'rm_rf'" in (check(call("rm_rf", {}), SCHEMAS) or "")
    assert "'name' is a required property" in (check(call("osv_lookup", {}), SCHEMAS) or "")
    error = check(call("osv_lookup", {"name": "idna", "extra": 1}), SCHEMAS) or ""
    assert "Additional properties" in error
    assert "version: 3 is not of type 'string'" in (
        check(call("osv_lookup", {"name": "idna", "version": 3}), SCHEMAS) or ""
    )


async def test_a_valid_answer_is_accepted_at_once() -> None:
    model = ScriptedChatModel(answers=[calls(("osv_lookup", {"name": "idna"}))])
    answer, repair = await ask_with_repair(model, ASK, SCHEMAS)
    assert answer.tool_calls[0]["args"] == {"name": "idna"} and repair == []
    assert len(model.received) == 1


async def test_an_answer_without_tool_calls_is_fine() -> None:
    answer, repair = await ask_with_repair(ScriptedChatModel(answers=[say("Done.")]), ASK, SCHEMAS)
    assert answer.content == "Done." and repair == []


async def test_an_invalid_call_goes_back_once_with_the_error() -> None:
    model = ScriptedChatModel(
        answers=[
            calls(("osv_lookup", {"package": "idna"})),
            calls(("osv_lookup", {"name": "idna"})),
        ]
    )
    answer, repair = await ask_with_repair(model, ASK, SCHEMAS)
    assert answer.tool_calls[0]["args"] == {"name": "idna"}
    assert len(repair) == 2 and isinstance(repair[1], ToolMessage)
    assert "'name' is a required property" in str(repair[1].content)
    # The second request carried the rejected answer and the error.
    assert model.received[1][-2] == repair[0] and model.received[1][-1] == repair[1]


async def test_still_invalid_after_one_repair_is_a_clean_failure() -> None:
    model = ScriptedChatModel(
        answers=[calls(("osv_lookup", {"package": "x"})), calls(("delete_everything", {}))]
    )
    with pytest.raises(InvalidToolCalls, match="no tool 'delete_everything'"):
        await ask_with_repair(model, ASK, SCHEMAS)
    assert len(model.received) == 2  # exactly one repair attempt


async def test_every_call_in_a_rejected_answer_gets_an_answer() -> None:
    # Chat APIs expect a reply to each tool call, even the valid ones in a rejected answer.
    model = ScriptedChatModel(
        answers=[
            calls(("osv_lookup", {"name": "idna"}), ("osv_lookup", {})),
            calls(("osv_lookup", {"name": "idna"})),
        ]
    )
    _, repair = await ask_with_repair(model, ASK, SCHEMAS)
    replies = [m for m in repair if isinstance(m, ToolMessage)]
    assert len(replies) == 2
    assert "Not run yet" in str(replies[0].content) and "Not run:" in str(replies[1].content)
