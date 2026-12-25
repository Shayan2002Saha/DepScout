"""Shared types for every DepScout check and assessment.

These models decide how evidence, uncertainty and untrusted text are represented before any
tool is written. The central rule: missing or failed data must never look like a clean result.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from packaging.utils import canonicalize_version
from packaging.version import InvalidVersion, Version
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

# Upper bounds keep every input and output a predictable size, whatever a package contains.
MAX_NAME_LENGTH = 200
MAX_VERSION_LENGTH = 100
MAX_SOURCE_LENGTH = 2048
MAX_TEXT_LENGTH = 1000
MAX_UNTRUSTED_CHARS = 4000
DEFAULT_UNTRUSTED_CHARS = 2000

# PEP 508 name rule: letters, digits, ".", "_" and "-", starting and ending alphanumeric.
_VALID_NAME = re.compile(r"^([A-Z0-9]|[A-Z0-9][A-Z0-9._-]*[A-Z0-9])$", re.IGNORECASE)
_SEPARATORS = re.compile(r"[-_.]+")


class StrictModel(BaseModel):
    """Base for all models: immutable, and unknown fields are rejected rather than ignored."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class RawModel(BaseModel):
    """Base for parsing upstream JSON (PyPI, OSV, GitHub): reads only the fields we declare
    and ignores the rest, so new upstream fields don't break us. Not used for our outputs."""

    model_config = ConfigDict(extra="ignore")


def normalize_name(name: str) -> str:
    """Return the PEP 503 normalized form of a PyPI project name.

    PyPI treats ``Foo_Bar``, ``foo-bar`` and ``FOO.bar`` as the same project; normalizing
    means every check compares and looks up names the same way.
    """
    if not name or len(name) > MAX_NAME_LENGTH or not _VALID_NAME.match(name):
        raise ValueError(f"not a valid PyPI project name: {name!r}")
    return _SEPARATORS.sub("-", name).lower()


def normalize_version(version: str) -> str:
    """Return the PEP 440 normalized form of a version string, e.g. ``1.0RC1`` -> ``1.0rc1``."""
    if not version or len(version) > MAX_VERSION_LENGTH:
        raise ValueError(f"not a valid version: {version!r}")
    try:
        return str(Version(version))
    except InvalidVersion as exc:
        raise ValueError(f"not a valid PEP 440 version: {version!r}") from exc


def arguments_hash(arguments: Mapping[str, Any]) -> str:
    """SHA-256 of a tool call's arguments as canonical JSON: part of a run step's idempotency key
    (DS-63), and what the MCP server logs for each call (DS-65), so the two can be matched."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def version_key(version: str) -> str | None:
    """A key under which equal versions match, or None if ``version`` is not valid.

    PEP 440 treats ``3.2`` and ``3.2.0`` as the same version, but PyPI lists only the spelling
    the project uploaded, so versions must be compared by this key, not as strings.
    """
    try:
        return canonicalize_version(Version(version))
    except InvalidVersion:
        return None


PackageName = Annotated[str, AfterValidator(normalize_name)]
PackageVersion = Annotated[str, AfterValidator(normalize_version)]


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


# An optional version: empty or blank text means "not given", as some clients (the MCP Inspector,
# models filling a form) send "" for an optional field rather than leaving it out.
OptionalVersion = Annotated[PackageVersion | None, BeforeValidator(_blank_to_none)]


class PackageRef(StrictModel):
    """A PyPI project, optionally pinned to one version. Both parts are stored normalized."""

    name: PackageName
    version: OptionalVersion = None


class Severity(StrEnum):
    """How bad a finding would be if it is true."""

    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Confidence(StrEnum):
    """How sure we are that a finding is true. Kept separate from severity on purpose."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class CheckStatus(StrEnum):
    """Whether a check actually ran to the end. Only ``completed`` means "we looked"."""

    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    INCONCLUSIVE = "inconclusive"


class Outcome(StrEnum):
    """The overall result of an assessment.

    ``no_blocking_findings`` means the checks that completed found nothing blocking. It is
    not a safety guarantee. ``needs_review`` is used whenever an essential check failed or was
    skipped, so missing data can never produce a clean outcome.
    """

    AVOID = "avoid"
    ADOPT_WITH_CAUTION = "adopt_with_caution"
    NO_BLOCKING_FINDINGS = "no_blocking_findings"
    NEEDS_REVIEW = "needs_review"


# Least to most strict (ADR-0005): a report may move up this list from the rules' floor, never
# down. `needs_review` ranks above `adopt_with_caution`: "incomplete" must not pass for "a known,
# bounded risk".
OUTCOME_ORDER = (
    Outcome.NO_BLOCKING_FINDINGS,
    Outcome.ADOPT_WITH_CAUTION,
    Outcome.NEEDS_REVIEW,
    Outcome.AVOID,
)


def at_least(outcome: Outcome, floor: Outcome) -> bool:
    """Whether ``outcome`` is as strict as ``floor`` or stricter (ADR-0005)."""
    return OUTCOME_ORDER.index(outcome) >= OUTCOME_ORDER.index(floor)


def stricter(a: Outcome, b: Outcome) -> Outcome:
    """The stricter of two outcomes."""
    return a if at_least(a, b) else b


def _strip_control_chars(text: str) -> str:
    # Keep newlines and tabs; drop other control and format characters (including
    # zero-width and bidirectional overrides) that can hide or disguise text.
    return "".join(
        ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf")
    )


class UntrustedContent(StrictModel):
    """Text that came from a package or registry and must not be trusted.

    README text, descriptions, advisory text and code snippets are written by whoever
    published the package, possibly an attacker. Wrapping them here labels them clearly for
    any LLM that reads our output, caps their length, and records whether they were cut.
    """

    kind: Literal["untrusted_content"] = "untrusted_content"
    source: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    text: str = Field(max_length=MAX_UNTRUSTED_CHARS)
    truncated: bool
    original_length: int = Field(ge=0)

    @classmethod
    def wrap(cls, text: str, *, source: str, max_chars: int = DEFAULT_UNTRUSTED_CHARS) -> Self:
        """Clean, cap and label ``text``. ``source`` says where it came from."""
        if not 0 < max_chars <= MAX_UNTRUSTED_CHARS:
            raise ValueError(f"max_chars must be between 1 and {MAX_UNTRUSTED_CHARS}")
        cleaned = _strip_control_chars(text)
        return cls(
            source=source,
            text=cleaned[:max_chars],
            truncated=len(cleaned) > max_chars,
            original_length=len(text),
        )


class Evidence(StrictModel):
    """One observation that a finding or result rests on, and where it came from."""

    source: str = Field(min_length=1, max_length=MAX_SOURCE_LENGTH)
    retrieved_at: AwareDatetime
    observation: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)


class Finding(StrictModel):
    """Something a check noticed, with how serious it is, how sure we are, and why."""

    code: str = Field(pattern=r"^[a-z0-9_]+(\.[a-z0-9_]+)*$", max_length=100)
    title: str = Field(min_length=1, max_length=200)
    severity: Severity
    confidence: Confidence
    evidence: tuple[Evidence, ...] = Field(min_length=1)
    excerpt: UntrustedContent | None = None


class CheckResult[T: BaseModel](StrictModel):
    """What every check returns: its status, why, any data, findings and evidence.

    A check that did not complete must say why, and a failed or skipped check carries no
    data, so an empty result can never be mistaken for "nothing found".
    """

    check: str = Field(pattern=r"^[a-z0-9_]+$", max_length=100)
    status: CheckStatus
    reason: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT_LENGTH)
    data: T | None = None
    findings: tuple[Finding, ...] = ()
    evidence: tuple[Evidence, ...] = ()

    @model_validator(mode="after")
    def _status_rules(self) -> Self:
        if self.status is not CheckStatus.COMPLETED and self.reason is None:
            raise ValueError(f"a {self.status.value} check must give a reason")
        if self.status in (CheckStatus.FAILED, CheckStatus.SKIPPED) and self.data is not None:
            raise ValueError(f"a {self.status.value} check cannot carry data")
        return self


class AssessmentOutcome(StrictModel):
    """An outcome together with the reasons for it."""

    outcome: Outcome
    rationale: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
