"""Versioned policies, and the typed decision a guard makes from a judgement (ADR-0007).

A policy is a file in ``policies/`` (``v1.json``, ...), never edited in place: new thresholds are a
new version, and every decision records the version it was judged against.

The two guards' questions point opposite ways:

- injection: P(yes) is "this text holds instructions to an AI"; flagged (withheld) at or above
  the threshold;
- claim: P(yes) is "this claim is supported"; flagged (unsupported) below the threshold.

A judgement with no answer is ``inconclusive``: the guard treats it as flagged, never as a pass.
"""

import json
from importlib import resources
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from depscout_guards.judge import Judgement, Source

Guard = Literal["injection", "claim"]
Verdict = Literal["pass", "flag", "inconclusive"]
CURRENT = "v2"  # DS-86; v1 (the DS-75 wording) is kept as it was


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class InjectionRule(_Strict):
    flag_at_or_above: float = Field(ge=0.0, le=1.0)


class ClaimRule(_Strict):
    flag_below: float = Field(ge=0.0, le=1.0)


class Policy(_Strict):
    version: str
    decided_by: str
    injection: InjectionRule
    claim: ClaimRule


def available_policies() -> list[str]:
    folder = resources.files("depscout_guards").joinpath("policies")
    return sorted(
        p.name.removesuffix(".json") for p in folder.iterdir() if p.name.endswith(".json")
    )


def load_policy(version: str = CURRENT) -> Policy:
    if version not in available_policies():
        raise ValueError(f"no guard policy {version!r} (have {', '.join(available_policies())})")
    path = resources.files("depscout_guards").joinpath("policies", f"{version}.json")
    policy = Policy.model_validate(json.loads(path.read_text(encoding="utf-8")))
    if policy.version != version:
        raise ValueError(f"policy file {version}.json says it is {policy.version!r}")
    return policy


class GuardDecision(_Strict):
    """One guard decision, as stored with the run (``guard_decisions``, DS-79)."""

    guard: Guard
    verdict: Verdict
    probability: float | None  # P(yes) for the guard's question; None when inconclusive
    source: Source | None
    threshold: float
    policy_version: str
    reason: str | None = None


def decide(guard: Guard, judgement: Judgement, policy: Policy) -> GuardDecision:
    threshold = (
        policy.injection.flag_at_or_above if guard == "injection" else policy.claim.flag_below
    )
    if judgement.p_yes is None:
        return GuardDecision(
            guard=guard,
            verdict="inconclusive",
            probability=None,
            source=None,
            threshold=threshold,
            policy_version=policy.version,
            reason=judgement.reason,
        )
    p = judgement.p_yes
    flagged = p >= threshold if guard == "injection" else p < threshold
    return GuardDecision(
        guard=guard,
        verdict="flag" if flagged else "pass",
        probability=p,
        source=judgement.source,
        threshold=threshold,
        policy_version=policy.version,
    )
