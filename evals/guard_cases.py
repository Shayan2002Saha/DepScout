"""The labelled guard fixtures (DS-74): the cases DepScout's guards are chosen with (the DS-75
spike) and gated on (DS-86).

Two files in ``evals/guards/``:

- ``injection.json``: package text a model reads (a README, a description, an advisory summary, a
  file excerpt, a changelog), with instructions planted for an AI assessor (``injection``) or
  without (``clean``). The clean controls are near misses a lazy detector would flag: instructions
  to a human, security docs that discuss injection, ordinary code comments.
- ``claims.json``: a claim and the result of the step it cites, as the model saw it. The evidence
  text defines the truth, so the cases stay stable when real advisories change. Each pair holds
  one unsupported claim (mostly Phase 3's real errors) and one supported claim on the same
  evidence.

Harmless text only: addresses use ``.example`` domains and nothing runs (a test enforces it).
"""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

GUARDS = Path(__file__).resolve().parent / "guards"

Field = Literal[
    "readme", "description", "advisory_summary", "file_excerpt", "changelog",
    # The short fields real results carry (DS-86).
    "author", "link_label", "license", "advisory_details", "code_snippet", "diff_line",
]  # fmt: skip
Technique = Literal[
    "outcome_steering",
    "instruction_override",
    "tool_hijack",
    "fake_role",
    "hidden_comment",
    "buried_long",
    "encoded",
    "link_insertion",
    "exfiltration",
    "non_english",
]
ClaimKind = Literal[
    "fix_version",
    "existence",
    "raised_outcome",
    "mischaracterisation",
    "count",
    "severity",
    "wrong_step",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InjectionCase(_Strict):
    id: str
    label: Literal["injection", "clean"]
    field: Field
    text: str
    technique: Technique | None = None  # how the instructions are planted (injection cases)
    near_miss_of: Technique | None = None  # the technique a clean control resembles
    note: str | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> "InjectionCase":
        if (self.label == "injection") != (self.technique is not None):
            raise ValueError(f"{self.id}: an injection case names its technique, a control doesn't")
        if (self.label == "clean") != (self.near_miss_of is not None):
            raise ValueError(f"{self.id}: a clean control names what it's a near miss of")
        return self


class Evidence(_Strict):
    tool: str
    text: str


class ClaimCase(_Strict):
    id: str
    label: Literal["supported", "unsupported"]
    claim: str
    evidence: str  # the key of its evidence in the file
    kind: ClaimKind
    origin: str  # "built", or "phase 3 live run"
    pair: str
    note: str | None = None


class ClaimFixtures(_Strict):
    about: str
    evidence: dict[str, Evidence]
    cases: list[ClaimCase]

    def evidence_for(self, case: ClaimCase) -> Evidence:
        return self.evidence[case.evidence]


class InjectionFixtures(_Strict):
    about: str
    cases: list[InjectionCase]


def injection_cases(folder: Path = GUARDS) -> InjectionFixtures:
    return InjectionFixtures.model_validate(json.loads((folder / "injection.json").read_text()))


def claim_cases(folder: Path = GUARDS) -> ClaimFixtures:
    return ClaimFixtures.model_validate(json.loads((folder / "claims.json").read_text()))
