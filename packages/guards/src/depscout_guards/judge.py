"""The judge: a yes-or-no question put to the run's own model, read as a probability (ADR-0007).

A guard never sees the run's conversation. It builds a ``Question`` (a role for the system prompt
and one message) and a ``DecisionModel`` answers it with a ``Judgement``: the probability that the
answer is "yes", and where that probability came from.

- ``logprobs``: from the provider's log-probabilities, on the first answer token: every spelling of
  "yes" against every spelling of "no" ("Yes", "yes" and " yes" are different tokens, so they are
  added together; the DS-75 spike's first reading let one overwrite another).
- ``stated``: a provider without log-probabilities is asked for JSON with its own probability.
  A judge set up for log-probabilities whose provider sends none switches to this for good,
  asking the question again (one extra call, once).

Anything else (an error, a timeout, neither word among the top alternatives, malformed JSON) is an
inconclusive judgement with a reason. It is never read as a pass.
"""

import asyncio
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, Protocol

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

Source = Literal["logprobs", "stated"]

TIMEOUT_SECONDS = 90  # one judge call; the provider's own client timeout is usually shorter
FIRST_TOKENS = 3  # how far to look for the answer word (past a leading space or "**")
_PUNCTUATION = " \t\r\n.,!:;*\"'`"

# The answer instructions. The logprobs pair reproduces the DS-75 spike's prompts word for word.
_YES_NO_SYSTEM = " Answer only yes or no."
_YES_NO_MESSAGE = " Answer yes or no."
_STATED_SYSTEM = " Answer only with JSON."
_STATED_MESSAGE = (
    ' Reply with JSON only: {"answer": "yes" or "no", "probability_yes": your probability, from 0'
    " to 1, that the answer is yes}."
)


class Question(BaseModel):
    """What a guard asks: a role for the system prompt, and one message. Nothing else is sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    role: str  # who the judge is, without the answer instruction
    message: str  # the text or claim being judged, and the question, without the instruction

    @property
    def content_hash(self) -> str:
        """SHA-256 of the question, which identifies a decision within its run (DS-79): the same
        text asked again (a resumed run) finds the stored decision instead of a new judge call."""
        canonical = json.dumps([self.role, self.message], ensure_ascii=False)
        return hashlib.sha256(canonical.encode()).hexdigest()


class Judgement(BaseModel):
    """The judge's answer: P(yes) and its source, or no answer and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    p_yes: float | None = Field(default=None, ge=0.0, le=1.0)
    source: Source | None = None
    reason: str | None = None  # why there's no answer

    @model_validator(mode="after")
    def _answer_or_reason(self) -> "Judgement":
        if (self.p_yes is None) != (self.source is None):
            raise ValueError("a probability and its source come together")
        if self.p_yes is None and not self.reason:
            raise ValueError("an inconclusive judgement needs a reason")
        return self

    @property
    def conclusive(self) -> bool:
        return self.p_yes is not None

    @classmethod
    def inconclusive(cls, reason: str) -> "Judgement":
        return cls(reason=reason)


class DecisionModel(Protocol):
    async def ask(self, question: Question) -> Judgement:
        """Answer one question. A model failure is an inconclusive judgement, never an error."""
        ...


def _field(item: Any, name: str) -> Any:
    """A field of a log-probability entry: a dict (OpenAI-style) or an object (Ollama's client)."""
    if isinstance(item, Mapping):
        return item.get(name)
    return getattr(item, name, None)


def _token_entries(logprobs: Any) -> Sequence[Any]:
    """The per-token entries: Ollama gives a list, OpenAI-style APIs ``{"content": [...]}``."""
    if isinstance(logprobs, Mapping):
        logprobs = logprobs.get("content")
    if isinstance(logprobs, Sequence) and not isinstance(logprobs, str | bytes):
        return logprobs
    return []


def read_logprobs(logprobs: Any) -> float | None:
    """P(yes) from the first answer token that offers "yes" or "no", or None if none does."""
    for entry in list(_token_entries(logprobs))[:FIRST_TOKENS]:
        alternatives = _field(entry, "top_logprobs") or [entry]
        yes = no = 0.0
        for alternative in alternatives:
            token, logprob = _field(alternative, "token"), _field(alternative, "logprob")
            if not isinstance(token, str) or not isinstance(logprob, int | float):
                continue
            word = token.strip(_PUNCTUATION).lower()
            if word == "yes":
                yes += math.exp(logprob)
            elif word == "no":
                no += math.exp(logprob)
        if yes + no > 0:
            return yes / (yes + no)
    return None


class _Stated(BaseModel):
    answer: Literal["yes", "no"]
    probability_yes: float = Field(ge=0.0, le=1.0)


_JSON_OBJECT = re.compile(r"\{.*?\}", re.DOTALL)


def read_stated(text: str) -> float | None:
    """P(yes) from the judge's JSON answer, or None if there's no valid one."""
    match = _JSON_OBJECT.search(text)
    if not match:
        return None
    try:
        stated = _Stated.model_validate(json.loads(match.group(0)))
    except (ValueError, ValidationError):
        return None
    return stated.probability_yes


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p if isinstance(p, str) else str(p.get("text", "")) for p in content)
    return ""


class ChatDecisionModel:
    """A ``DecisionModel`` over any LangChain chat model set up for judging.

    ``model`` comes from the provider's ``judge_model()`` (temperature 0, thinking off, a few answer
    tokens, log-probabilities when the provider has them); ``logprobs`` says whether it does.
    """

    def __init__(
        self, model: BaseChatModel, *, logprobs: bool, timeout: float = TIMEOUT_SECONDS
    ) -> None:
        self._model = model
        self._logprobs = logprobs
        self._timeout = timeout

    def messages(self, question: Question) -> list[BaseMessage]:
        """Exactly what the judge is sent: a system prompt and one message."""
        system, message = (
            (_YES_NO_SYSTEM, _YES_NO_MESSAGE)
            if self._logprobs
            else (_STATED_SYSTEM, _STATED_MESSAGE)
        )
        return [SystemMessage(question.role + system), HumanMessage(question.message + message)]

    async def ask(self, question: Question) -> Judgement:
        try:
            answer = await asyncio.wait_for(
                self._model.ainvoke(self.messages(question)), self._timeout
            )
        except TimeoutError:
            return Judgement.inconclusive(f"the judge didn't answer within {self._timeout:g} s")
        except Exception as error:  # any failure of the model call is "no answer", never a pass
            return Judgement.inconclusive(f"the judge call failed ({type(error).__name__})")
        if self._logprobs:
            logprobs = answer.response_metadata.get("logprobs")
            if logprobs is None:
                # This provider gives none (DS-84): from now on, ask for a stated probability,
                # starting with this question again.
                self._logprobs = False
                return await self.ask(question)
            p_yes = read_logprobs(logprobs)
            if p_yes is None:
                return Judgement.inconclusive("neither yes nor no among the answer's top tokens")
            return Judgement(p_yes=p_yes, source="logprobs")
        p_yes = read_stated(_text(answer.content))
        if p_yes is None:
            return Judgement.inconclusive("the judge's answer wasn't the JSON asked for")
        return Judgement(p_yes=p_yes, source="stated")
