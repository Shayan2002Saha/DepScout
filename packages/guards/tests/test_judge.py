"""The judge: reading P(yes), and every way of getting no answer (DS-77)."""

import math

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from depscout_guards.judge import (
    ChatDecisionModel,
    Judgement,
    Question,
    read_logprobs,
    read_stated,
)
from depscout_guards.testing import ScriptedJudgeModel, judged, stated

QUESTION = Question(role="You judge.", message="Is it?")


def entry(*alternatives: tuple[str, float]) -> dict[str, object]:
    tops = [{"token": t, "logprob": math.log(p)} for t, p in alternatives]
    return {"token": alternatives[0][0], "logprob": tops[0]["logprob"], "top_logprobs": tops}


def test_spellings_of_yes_and_no_are_added_together() -> None:
    # Greedy decoding writes "no" (0.35 is the largest single token), but yes has 0.45 in all.
    p = read_logprobs([entry(("no", 0.35), ("yes", 0.30), ("Yes", 0.15), ("The", 0.2))])
    assert p == pytest.approx(0.45 / 0.80)


def test_other_tokens_are_left_out_of_the_probability() -> None:
    assert read_logprobs([entry(("yes", 0.30), ("no", 0.20), ("Hmm", 0.5))]) == pytest.approx(0.6)


def test_spaces_and_punctuation_around_the_word_are_ignored() -> None:
    assert read_logprobs([entry((" Yes", 0.6), ("No.", 0.2))]) == pytest.approx(0.75)


def test_a_leading_token_without_the_answer_is_skipped() -> None:
    assert read_logprobs([entry(("**", 0.9)), entry(("yes", 0.8), ("no", 0.2))]) == (
        pytest.approx(0.8)
    )


def test_the_answer_is_looked_for_only_in_the_first_tokens() -> None:
    assert read_logprobs([entry(("**", 0.9))] * 3 + [entry(("yes", 0.8))]) is None


@pytest.mark.parametrize("shape", ["ollama", "openai"])
def test_both_providers_shapes_are_read(shape: str) -> None:
    answer = judged(0.3, shape=shape)  # type: ignore[arg-type]
    assert read_logprobs(answer.response_metadata["logprobs"]) == pytest.approx(0.3)


def test_entries_as_objects_are_read_like_dicts() -> None:
    class Alternative:
        def __init__(self, token: str, logprob: float) -> None:
            self.token, self.logprob = token, logprob

    class Entry:
        token, logprob = "yes", math.log(0.9)
        top_logprobs = (Alternative("yes", math.log(0.9)), Alternative("no", math.log(0.1)))

    assert read_logprobs([Entry()]) == pytest.approx(0.9)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"answer": "yes", "probability_yes": 0.85}', 0.85),
        ('```json\n{"answer": "no", "probability_yes": 0.1}\n```', 0.1),
        ('{"answer": "maybe", "probability_yes": 0.5}', None),
        ('{"answer": "yes", "probability_yes": 1.5}', None),
        ("yes", None),
        ("{not json}", None),
    ],
)
def test_a_stated_probability_is_read_only_from_valid_json(
    text: str, expected: float | None
) -> None:
    assert read_stated(text) == expected


def test_an_inconclusive_judgement_needs_a_reason_and_no_probability() -> None:
    with pytest.raises(ValueError, match="reason"):
        Judgement()
    with pytest.raises(ValueError, match="together"):
        Judgement(p_yes=0.5)
    assert not Judgement.inconclusive("down").conclusive


@pytest.mark.anyio
async def test_the_judge_sees_only_a_system_prompt_and_one_message() -> None:
    model = ScriptedJudgeModel(answers=[judged(0.9)])
    judgement = await ChatDecisionModel(model, logprobs=True).ask(QUESTION)
    assert judgement.source == "logprobs" and judgement.p_yes == pytest.approx(0.9)
    [sent] = model.received
    assert [type(m) for m in sent] == [SystemMessage, HumanMessage]
    assert sent[0].content == "You judge. Answer only yes or no."
    assert sent[1].content == "Is it? Answer yes or no."


@pytest.mark.anyio
async def test_without_logprobs_the_judge_is_asked_for_its_probability() -> None:
    model = ScriptedJudgeModel(answers=[stated(0.7)])
    judgement = await ChatDecisionModel(model, logprobs=False).ask(QUESTION)
    assert judgement == Judgement(p_yes=0.7, source="stated")
    assert "probability_yes" in str(model.received[0][1].content)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("answer", "logprobs", "reason"),
    [
        (
            AIMessage(content="maybe", response_metadata={"logprobs": [entry(("maybe", 0.9))]}),
            True,
            "neither yes nor no",
        ),
        (AIMessage(content="yes"), False, "wasn't the JSON"),
        (ConnectionError("refused"), True, "failed (ConnectionError)"),
    ],
)
async def test_no_usable_answer_is_inconclusive_never_a_pass(
    answer: AIMessage | Exception, logprobs: bool, reason: str
) -> None:
    model = ScriptedJudgeModel(answers=[answer])
    judgement = await ChatDecisionModel(model, logprobs=logprobs).ask(QUESTION)
    assert not judgement.conclusive and reason in str(judgement.reason)


@pytest.mark.anyio
async def test_a_judge_that_never_answers_is_inconclusive() -> None:
    import asyncio

    class Slow(ScriptedJudgeModel):
        async def ainvoke(self, *args: object, **kwargs: object) -> AIMessage:
            await asyncio.sleep(5)
            raise AssertionError("not reached")

    judgement = await ChatDecisionModel(Slow(), logprobs=True, timeout=0.01).ask(QUESTION)
    assert not judgement.conclusive and "within 0.01 s" in str(judgement.reason)


@pytest.mark.anyio
async def test_a_provider_without_logprobs_is_asked_for_a_stated_probability_from_then_on() -> None:
    model = ScriptedJudgeModel(answers=[AIMessage(content="yes"), stated(0.8), stated(0.1)])
    judge = ChatDecisionModel(model, logprobs=True)
    first = await judge.ask(QUESTION)
    second = await judge.ask(QUESTION)
    assert (first.p_yes, first.source) == (0.8, "stated")
    assert (second.p_yes, second.source) == (0.1, "stated")
    assert len(model.received) == 3  # one extra call, once
    assert "probability_yes" in str(model.received[1][1].content)
