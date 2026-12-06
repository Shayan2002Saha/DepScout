"""Every tool call the model asks for is checked before it runs, with one repair attempt (DS-60).

The model's call names a tool and gives arguments. Before anything runs, the tool must be one
the model was offered, and the arguments must satisfy the tool's JSON Schema. If any call in an
answer fails, the errors go back to the model once, and it answers again; if that answer fails
too, it's a clean failure the agent can report (PLAN.md, "Model capability profiles"). A small
model that got one argument wrong usually fixes it given the error (DS-54 never needed it: 0
invalid calls in 38 runs, but a different model or question can).
"""

from collections.abc import Mapping, Sequence
from typing import Any

import jsonschema  # type: ignore[import-untyped]  # ships no type information
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolCall, ToolMessage
from langchain_core.runnables import Runnable


class InvalidToolCalls(Exception):
    """The model's tool calls were still invalid after one repair attempt."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def check(call: ToolCall, schemas: Mapping[str, Mapping[str, Any]]) -> str | None:
    """Why this call can't run, or None if it can."""
    name = call.get("name")
    if name not in schemas:
        return f"there is no tool {name!r}; the tools are: {', '.join(sorted(schemas))}"
    try:
        jsonschema.validate(call.get("args", {}), schemas[name])
    except jsonschema.ValidationError as error:
        where = "/".join(str(p) for p in error.absolute_path) or "the arguments"
        return f"{name}: {where}: {error.message}"
    except jsonschema.SchemaError:
        return f"{name}: the tool's own schema is broken"  # not the model's fault, but unusable
    return None


async def ask_with_repair(
    model: BaseChatModel | Runnable[Any, BaseMessage],
    messages: Sequence[BaseMessage],
    schemas: Mapping[str, Mapping[str, Any]],
) -> tuple[AIMessage, list[BaseMessage]]:
    """The model's answer, with every tool call valid; and any repair exchange to keep.

    ``model`` should already have the tools bound. Returns the accepted answer and the messages
    of a repair (the rejected answer and the errors sent back), so the conversation the agent
    keeps shows what happened. Raises ``InvalidToolCalls`` after one failed repair.
    """
    history = list(messages)
    repair: list[BaseMessage] = []
    for attempt in range(2):
        answer = await model.ainvoke(history + repair)
        if not isinstance(answer, AIMessage):
            raise TypeError(f"the model answered with {type(answer).__name__}, not a message")
        errors = [(call, error) for call in answer.tool_calls if (error := check(call, schemas))]
        if not errors:
            return answer, repair
        if attempt == 1:
            raise InvalidToolCalls([error for _, error in errors])
        repair = [answer]
        for call in answer.tool_calls:
            error = check(call, schemas)
            text = f"Not run: {error}. Fix the call and try again." if error else "Not run yet."
            repair.append(ToolMessage(text, tool_call_id=call.get("id") or ""))
    raise AssertionError("unreachable")  # pragma: no cover
