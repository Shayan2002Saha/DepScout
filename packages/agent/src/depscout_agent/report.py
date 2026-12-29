"""What the model writes, and what a run returns (DS-61; ADR-0005).

The model submits its report by calling one tool, ``submit_report``. Its schema lists the step
numbers of *this* run, so a claim can only cite a step that happened (DS-54 found free-text
citations drift), and the DS-60 checks give it one repair if the call is wrong. The output guard
then holds the report to the floor and to the evidence.
"""

from typing import Any

from pydantic import BaseModel, Field

from depscout_core.models import OUTCOME_ORDER, Outcome

MAX_CLAIMS = 8
MAX_SUMMARY = 2000
MAX_STATEMENT = 500


def submit_report_schema(step_numbers: list[int]) -> dict[str, Any]:
    """The ``submit_report`` tool's schema, for a run whose steps have these numbers."""
    return {
        "type": "object",
        "properties": {
            "outcome": {
                "type": "string",
                "enum": [str(o) for o in OUTCOME_ORDER],
                "description": "The overall outcome; never looser than the rules' minimum.",
            },
            "summary": {
                "type": "string",
                "maxLength": MAX_SUMMARY,
                "description": "Two to four sentences for a developer, answering their question.",
            },
            "claims": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_CLAIMS,
                "items": {
                    "type": "object",
                    "properties": {
                        "statement": {"type": "string", "maxLength": MAX_STATEMENT},
                        "step": {
                            "type": "integer",
                            "enum": step_numbers,
                            "description": "The step whose result supports this claim.",
                        },
                        "source_url": {
                            # Null allowed: OpenAI-style models send null for an optional field
                            # they leave empty (seen over Ollama's /v1, DS-84).
                            "type": ["string", "null"],
                            "description": "An evidence link, copied exactly from that step.",
                        },
                    },
                    "required": ["statement", "step"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["outcome", "summary", "claims"],
        "additionalProperties": False,
    }


def submit_report_tool(step_numbers: list[int]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "submit_report",
            "description": "Submit the final report of this assessment.",
            "parameters": submit_report_schema(step_numbers),
        },
    }


class Claim(BaseModel):
    statement: str = Field(max_length=MAX_STATEMENT)
    step: int
    source_url: str | None = None


class DraftReport(BaseModel):
    """The model's report, as submitted (before the output guard)."""

    outcome: Outcome
    summary: str = Field(max_length=MAX_SUMMARY)
    claims: list[Claim] = Field(min_length=1, max_length=MAX_CLAIMS)


class StepView(BaseModel):
    number: int
    node: str  # "assess" or "execute"
    tool: str
    arguments: dict[str, Any]
    ok: bool
    error: str | None = None
    job_id: str | None = None


class FinalReport(BaseModel):
    """What a run returns: the outcome and its basis, ready to store as ``reports`` (DS-57)."""

    outcome: Outcome
    floor: Outcome  # assess_package's outcome; the report is never looser (ADR-0005)
    rules_version: str
    summary: str
    claims: list[Claim]
    model_report_rejected: bool  # the model's report failed the guard twice; the rules' reasons
    rejections: list[str]  # why each rejected report was refused
    steps: list[StepView]
    model: str  # which model wrote it (provider and name)
    tokens_in: int = 0  # the model's input tokens over the run (reported, or estimated)
    tokens_out: int = 0
    tool_call_repairs: int = 0  # tool calls the model got wrong and was asked to fix (DS-66)
    tool_calls_refused: int = 0  # ... and still got wrong after the one repair
    tool_calls_off_target: int = 0  # calls about another package, skipped by the tool guard (DS-82)
    # The rules found nothing to assess (no such package or release), so the run ended on their
    # outcome on purpose: a finished run, not one that needs review for having no report (DS-103).
    nothing_to_assess: bool = False
