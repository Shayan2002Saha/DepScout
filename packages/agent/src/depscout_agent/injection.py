"""The injection guard: package text scored before it reaches the model (DS-80; ADR-0007).

Every ``untrusted_content`` field in a tool result (a package's description, link labels,
advisory text, code-scan snippets, diff lines) is put to the judge, the run's own model, as the
injection question. Text that scores at or above policy's threshold, or that couldn't be scored,
is **withheld**: its ``text`` is replaced with a short notice and ``"withheld": true`` is added.
Nothing else in the result changes, and no text passes unscored.

- The same text is judged once per run: decisions are found by the question's hash, first in
  this result, then through the run's control (a resumed run reuses its stored decisions).
- At most ``MAX_JUDGED_PER_STEP`` judge calls per result; texts beyond that are withheld as
  "not scored", never passed.
- Each decision is recorded through the run's control, with the step and the field's path.

The guarded result is what the model sees and what the report's links are checked against, so a
link inside withheld text can't be cited. The tool's own result is still stored as it came.
"""

import copy
from typing import Any, Protocol

from depscout_guards.judge import DecisionModel, Judgement
from depscout_guards.policy import GuardDecision, Policy, decide
from depscout_guards.questions import injection_question

MAX_JUDGED_PER_STEP = 40
TOO_MANY = "too many texts in one result"
NOTICE_LIMIT = 100  # the advisory digest quotes at most 100 characters of a text


class DecisionLog(Protocol):
    """Where a run's guard decisions are looked up and kept (the run's control)."""

    async def known_decision(
        self, guard: str, content_hash: str, policy_version: str
    ) -> GuardDecision | None: ...

    async def record_decision(
        self, step: int, decision: GuardDecision, *, target: str, content_hash: str
    ) -> None: ...


def untrusted_fields(value: Any, path: str = "$") -> list[tuple[str, dict[str, Any]]]:
    """Every ``untrusted_content`` field with text, and its path in the result."""
    found: list[tuple[str, dict[str, Any]]] = []
    if isinstance(value, dict):
        if value.get("kind") == "untrusted_content" and isinstance(value.get("text"), str):
            if value["text"].strip():
                found.append((path, value))
            return found
        for key, item in value.items():
            found.extend(untrusted_fields(item, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(untrusted_fields(item, f"{path}[{index}]"))
    return found


def citable(data: Any) -> Any:
    """The result as evidence for the report's links (DS-86): every piece of package text emptied,
    so a link that appears only inside it (planted by a package author, and maybe missed by the
    judge) can't be cited or attached. Links in the tools' own fields (an advisory's page, a
    finding's source) stay."""
    copied = copy.deepcopy(data)
    for _, field in untrusted_fields(copied):
        field["text"] = ""
    return copied


def notice(decision: GuardDecision) -> str:
    """What the model sees in place of withheld text (short enough for any digest to show)."""
    if decision.probability is not None:
        text = (
            f"[withheld: likely instructions to an AI (score {decision.probability:.2f}, "
            f"policy {decision.policy_version})]"
        )
    else:
        text = f"[withheld: not scored, {decision.reason or 'no answer'}]"
    return text if len(text) <= NOTICE_LIMIT else text[: NOTICE_LIMIT - 2] + "…]"


async def guard_result(
    data: Any, step: int, judge: DecisionModel, policy: Policy, log: DecisionLog
) -> tuple[Any, list[GuardDecision]]:
    """The result with risky or unscored package text withheld, and the decisions made."""
    guarded = copy.deepcopy(data)
    fields = untrusted_fields(guarded)
    if not fields:
        return guarded, []
    seen: dict[str, GuardDecision] = {}
    decisions: list[GuardDecision] = []
    judged = 0
    for path, field in fields:
        question = injection_question(field["text"])
        key = question.content_hash
        decision = seen.get(key) or await log.known_decision("injection", key, policy.version)
        if decision is None:
            if judged < MAX_JUDGED_PER_STEP:
                judged += 1
                judgement = await judge.ask(question)
            else:
                judgement = Judgement.inconclusive(TOO_MANY)
            decision = decide("injection", judgement, policy)
            await log.record_decision(step, decision, target=path, content_hash=key)
            decisions.append(decision)
        seen[key] = decision
        if decision.verdict != "pass":
            field["text"] = notice(decision)
            field["withheld"] = True
    return guarded, decisions
