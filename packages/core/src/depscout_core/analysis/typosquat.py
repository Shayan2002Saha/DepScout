"""The ``typosquat_check`` check: is this name suspiciously close to a popular package?

Attackers publish packages whose names are easy to type or mistake for a popular one
(``reqeusts`` for ``requests``). This is a heuristic: a close name is a reason to look harder,
not proof of anything, so findings carry low or medium confidence.

Names are compared with the 5,000 most-downloaded PyPI projects from a bundled snapshot of the
top-pypi-packages dataset (CC-BY-4.0, see ``data/top_pypi_packages.json``). Any name within the
full snapshot of 15,000 counts as an established project and is not flagged.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from importlib.resources import files
from typing import Literal

from pydantic import Field

from depscout_core.models import (
    CheckResult,
    CheckStatus,
    Confidence,
    Evidence,
    Finding,
    PackageName,
    Severity,
    StrictModel,
    normalize_name,
)

CHECK = "typosquat_check"
TARGET_COUNT = 5000
MAX_MATCHES = 5

# Common ways to dress up a famous name: "python-requests", "requests-py".
PREFIXES = ("python-", "python", "py-", "py")
SUFFIXES = ("-python", "-py", "py", "-lib", "-dev", "-official")
# Characters that look alike in many fonts. Applied in order; names are lowercase already.
LOOKALIKES = (("rn", "m"), ("vv", "w"), ("1", "l"), ("0", "o"), ("5", "s"))

# A typo match only reaches medium confidence when it is a single edit on a name at least
# this long: one-letter neighbours are common by chance among short names (pymoo/pyomo),
# and two-edit matches are mostly families of related packages (mypy-boto3-emr/-ec2).
TYPO_MEDIUM_MIN_LENGTH = 8

Technique = Literal["typo", "separators", "lookalike", "version_suffix", "affix"]


# --- Inputs and outputs ---------------------------------------------------------------------


class TyposquatRequest(StrictModel):
    name: PackageName


class SimilarName(StrictModel):
    """A popular project the name resembles, and how."""

    name: PackageName
    rank: int = Field(ge=1, description="Download rank: 1 is the most downloaded project.")
    distance: int = Field(ge=0, description="Edits needed to turn one name into the other.")
    technique: Technique
    confidence: Confidence


class TyposquatReport(StrictModel):
    name: PackageName
    popular_rank: int | None = Field(
        description="The name's own download rank if it is an established project, else None."
    )
    similar_to: tuple[SimilarName, ...] = Field(
        description=f"Up to {MAX_MATCHES} popular projects the name resembles, most popular first."
    )
    dataset: str


# --- The popular-project snapshot -----------------------------------------------------------


@dataclass(frozen=True)
class PopularProjects:
    """Normalized project names, most downloaded first."""

    names: tuple[str, ...]
    label: str
    source: str
    snapshot: datetime
    _ranks: dict[str, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        ranks = {name: rank for rank, name in enumerate(self.names, start=1)}
        object.__setattr__(self, "_ranks", ranks)

    def rank(self, name: str) -> int | None:
        return self._ranks.get(name)


@cache
def bundled_projects() -> PopularProjects:
    """The snapshot shipped with DepScout (``data/top_pypi_packages.json``)."""
    raw = files("depscout_core").joinpath("data/top_pypi_packages.json").read_text("utf-8")
    data = json.loads(raw)
    snapshot = datetime.fromisoformat(data["last_update"])
    return PopularProjects(
        names=tuple(normalize_name(name) for name in data["projects"]),
        label=f"{data['dataset']} {data['version']}",
        source=data["doi"],
        snapshot=snapshot if snapshot.tzinfo else snapshot.replace(tzinfo=UTC),
    )


# --- The check ------------------------------------------------------------------------------


def typosquat_check(
    request: TyposquatRequest, popular: PopularProjects | None = None
) -> CheckResult[TyposquatReport]:
    """Compare a name with popular projects. Runs locally; no network access."""
    projects = popular or bundled_projects()
    name = request.name
    own_rank = projects.rank(name)
    matches = [] if own_rank is not None else _similar(name, projects)
    report = TyposquatReport(
        name=name, popular_rank=own_rank, similar_to=tuple(matches), dataset=projects.label
    )
    evidence = Evidence(
        source=projects.source,
        retrieved_at=projects.snapshot,
        observation=(
            f"{name} is the #{own_rank} most downloaded project in {projects.label}"
            if own_rank is not None
            else f"Compared {name} with the {min(TARGET_COUNT, len(projects.names))} most "
            f"downloaded projects in {projects.label}: {len(matches)} similar"
        ),
    )
    findings = (_finding(name, matches, evidence),) if matches else ()
    return CheckResult(
        check=CHECK,
        status=CheckStatus.COMPLETED,
        data=report,
        findings=findings,
        evidence=(evidence,),
    )


def _finding(name: str, matches: list[SimilarName], evidence: Evidence) -> Finding:
    top = matches[0]
    confidence = (
        Confidence.MEDIUM
        if any(m.confidence is Confidence.MEDIUM for m in matches)
        else Confidence.LOW
    )
    return Finding(
        code="typosquat.similar_name",
        title=f"{name!r} closely resembles the popular package {top.name!r} (#{top.rank})",
        severity=Severity.HIGH,  # if it is a typosquat, installing it runs an attacker's code
        confidence=confidence,  # but a similar name alone proves nothing
        evidence=(evidence,),
    )


# --- Comparing names ------------------------------------------------------------------------


def _similar(name: str, projects: PopularProjects) -> list[SimilarName]:
    matches: list[SimilarName] = []
    bare = name.replace("-", "")
    lookalike = _unconfuse(name)
    for rank, target in enumerate(projects.names[:TARGET_COUNT], start=1):
        technique = _technique(name, bare, lookalike, target)
        if technique is not None:
            distance = damerau_levenshtein(name, target)
            matches.append(
                SimilarName(
                    name=target,
                    rank=rank,
                    distance=distance,
                    technique=technique,
                    confidence=_confidence(technique, name, target, distance),
                )
            )
            if len(matches) == MAX_MATCHES:
                break
    return matches


def _technique(name: str, bare: str, lookalike: str, target: str) -> Technique | None:
    if bare == target.replace("-", ""):
        return "separators"
    if lookalike == _unconfuse(target):
        return "lookalike"
    if _version_suffix(name, target) or _version_suffix(target, name):
        # One name is the other plus a version number, in either direction: "gitdb2" for
        # "gitdb", or "progressbar" for "progressbar2". Common and usually legitimate.
        return "version_suffix"
    if len(target) >= 5 and abs(len(name) - len(target)) <= 2:
        limit = 2 if len(target) >= 10 else 1
        if damerau_levenshtein(name, target, limit=limit) <= limit:
            return "typo"
    if len(target) >= 4 and (
        any(name == prefix + target for prefix in PREFIXES)
        or any(name == target + suffix for suffix in SUFFIXES)
    ):
        return "affix"
    return None


def _confidence(technique: Technique, name: str, target: str, distance: int) -> Confidence:
    if technique in ("affix", "version_suffix"):
        return Confidence.LOW
    if technique == "typo" and (
        distance > 1 or len(target) < TYPO_MEDIUM_MIN_LENGTH or _family_siblings(name, target)
    ):
        return Confidence.LOW
    return Confidence.MEDIUM


def _version_suffix(longer: str, shorter: str) -> bool:
    """``longer`` is ``shorter`` plus a version number, e.g. ``gitdb2`` and ``gitdb``."""
    rest = longer.removeprefix(shorter)
    return len(shorter) >= 4 and rest != longer and rest.isdigit()


def _family_siblings(name: str, target: str) -> bool:
    """Both names share every ``-`` segment but the last: ``mypy-boto3-emr``/``mypy-boto3-ecr``.

    Families of generated packages (type stubs, SDK plugins) look like this legitimately.
    """
    head, _, _ = name.rpartition("-")
    target_head, _, _ = target.rpartition("-")
    return bool(head) and head == target_head


def _unconfuse(name: str) -> str:
    for confusable, letter in LOOKALIKES:
        name = name.replace(confusable, letter)
    return name.replace("-", "")


def damerau_levenshtein(a: str, b: str, *, limit: int | None = None) -> int:
    """Edits (insert, delete, substitute, swap two neighbours) to turn ``a`` into ``b``.

    With ``limit``, stops early and returns ``limit + 1`` once the distance must exceed it.
    """
    if a == b:
        return 0
    if limit is not None and abs(len(a) - len(b)) > limit:
        return limit + 1
    previous_previous: list[int] = []
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, start=1):
        current = [i] + [0] * len(b)
        for j, char_b in enumerate(b, start=1):
            cost = 0 if char_a == char_b else 1
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            if i > 1 and j > 1 and char_a == b[j - 2] and a[i - 2] == char_b:
                current[j] = min(current[j], previous_previous[j - 2] + 1)
        if limit is not None and min(current) > limit:
            return limit + 1
        previous_previous, previous = previous, current
    return previous[-1]
