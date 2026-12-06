"""Capability profiles: what each model may be trusted with (DS-60; values from DS-54).

Small models call tools less reliably than large ones, so each model carries a profile, and the
agent stays within it: how much text it gets at once, whether it calls tools natively and may
call several at once, how many steps it may take, and whether it gets a "thinking" phase.

A model DepScout hasn't measured gets a cautious profile: it can't silently be given more
freedom than it has earned.
"""

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class CapabilityProfile:
    context_window: int  # tokens of text the model considers at once
    native_tool_calls: bool  # calls tools through the API, not by writing JSON in its text
    parallel_tool_calls: bool  # may ask for several tool calls in one answer
    max_steps: int  # tool-calling turns the agent allows before writing the report
    thinking: bool = False  # a reasoning phase before answering (slower; off for DS-54's choice)
    measured: bool = True  # False: a cautious default for a model DepScout hasn't measured


PROFILES: dict[str, CapabilityProfile] = {
    # DS-54 on a 6 GB GPU: 0 invalid calls in 38 runs; ~33 s per assessment.
    "qwen3.5:4b": CapabilityProfile(16384, True, True, 8),
    # DS-54: the best judgement, but needs at least 8 GB of GPU memory.
    "qwen3:8b": CapabilityProfile(16384, True, True, 8),
}
CAUTIOUS = CapabilityProfile(8192, True, False, 6, measured=False)


def profile_for(model: str, context: int | None = None) -> CapabilityProfile:
    """The model's profile; ``context`` (DEPSCOUT_LLM_CONTEXT) overrides its context window."""
    profile = PROFILES.get(model, CAUTIOUS)
    return replace(profile, context_window=context) if context else profile
