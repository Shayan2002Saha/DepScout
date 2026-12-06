"""A fake chat model for tests: scripted answers, tool calls included, no network (DS-60).

CI never talks to a real model. ``ScriptedChatModel`` answers each call with the next message
from its script and records what it was sent, so a test can check both sides of the
conversation. It accepts ``bind_tools`` like a real chat model.

    model = ScriptedChatModel(answers=[calls(("osv_lookup", {"name": "idna"})), say("Done.")])
"""

import secrets
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from pydantic import Field


def say(text: str) -> AIMessage:
    """An answer with no tool call."""
    return AIMessage(content=text)


def calls(*wanted: tuple[str, dict[str, Any]]) -> AIMessage:
    """An answer asking for these tool calls, each ``(name, arguments)``."""
    return AIMessage(
        content="",
        tool_calls=[
            {"name": name, "args": args, "id": f"call_{secrets.token_hex(4)}", "type": "tool_call"}
            for name, args in wanted
        ],
    )


class ScriptedChatModel(BaseChatModel):
    answers: list[AIMessage] = Field(default_factory=list)
    received: list[list[BaseMessage]] = Field(default_factory=list)
    bound_tools: list[Any] = Field(default_factory=list)  # the latest tools offered
    bindings: list[list[Any]] = Field(default_factory=list)  # every set of tools offered

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.received.append(list(messages))
        if not self.answers:
            raise RuntimeError("the script has no more answers")
        return ChatResult(generations=[ChatGeneration(message=self.answers.pop(0))])

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | Any],
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        self.bound_tools = list(tools)
        self.bindings.append(list(tools))
        return self
