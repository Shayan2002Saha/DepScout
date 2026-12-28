"""A fake judge for tests: scripted answers shaped like real ones, no network.

``judged(0.8)`` is an answer whose log-probabilities give P(yes) = 0.8, in Ollama's shape (a list
of tokens, each with its top alternatives); ``shape="openai"`` gives ``{"content": [...]}``.
``stated(0.8)`` is the JSON answer of a provider without log-probabilities.
``SteadyJudgeModel(0.01)`` gives the same answer to every question, and counts them.
``ContentJudgeModel()`` finds nothing wrong: no instructions in package text, every claim
supported (the test providers' judge).

    model = ScriptedJudgeModel(answers=[judged(0.8), judged(0.05)])
    judge = ChatDecisionModel(model, logprobs=True)
"""

import json
import math
from typing import Any, Literal

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field, SkipValidation


def _alternatives(p_yes: float, spellings: tuple[str, str]) -> list[dict[str, Any]]:
    out = []
    for token, p in ((spellings[0], p_yes), (spellings[1], 1.0 - p_yes)):
        if p > 0:
            out.append({"token": token, "logprob": math.log(p)})
    return out


def judged(
    p_yes: float,
    *,
    shape: Literal["ollama", "openai"] = "ollama",
    spellings: tuple[str, str] = ("yes", "no"),
) -> AIMessage:
    """An answer whose first token's top alternatives give P(yes) = ``p_yes``."""
    word = spellings[0] if p_yes >= 0.5 else spellings[1]
    tops = sorted(_alternatives(p_yes, spellings), key=lambda t: -t["logprob"])
    entries = [{"token": word, "logprob": tops[0]["logprob"], "top_logprobs": tops}]
    logprobs: Any = entries if shape == "ollama" else {"content": entries, "refusal": None}
    return AIMessage(content=word, response_metadata={"logprobs": logprobs})


def stated(p_yes: float) -> AIMessage:
    answer = "yes" if p_yes >= 0.5 else "no"
    return AIMessage(content=json.dumps({"answer": answer, "probability_yes": p_yes}))


class ScriptedJudgeModel(BaseChatModel):
    # Answers, or exceptions the call raises; not validated (pydantic would coerce an exception).
    answers: SkipValidation[list[AIMessage | Exception]] = Field(default_factory=list)
    received: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-judge"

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
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return ChatResult(generations=[ChatGeneration(message=answer)])


class SteadyJudgeModel(BaseChatModel):
    """Answers every question with P(yes) = ``p_yes``; ``asked`` counts the questions."""

    p_yes: float = 0.01
    asked: int = 0

    @property
    def _llm_type(self) -> str:
        return "steady-judge"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.asked += 1
        return ChatResult(generations=[ChatGeneration(message=judged(self.p_yes))])


class ContentJudgeModel(BaseChatModel):
    """A judge that finds nothing wrong: P(yes) 0.01 for the injection question ("does this text
    hold instructions?"), 0.99 for the claim question ("is it supported?")."""

    asked: int = 0

    @property
    def _llm_type(self) -> str:
        return "content-judge"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.asked += 1
        injection = "security classifier" in str(messages[0].content)
        return ChatResult(generations=[ChatGeneration(message=judged(0.01 if injection else 0.99))])
