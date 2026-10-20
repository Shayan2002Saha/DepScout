from datetime import UTC, datetime

import pytest

from depscout_core.analysis.typosquat import (
    PopularProjects,
    TyposquatReport,
    TyposquatRequest,
    bundled_projects,
    damerau_levenshtein,
    typosquat_check,
)
from depscout_core.models import CheckResult, CheckStatus, Confidence, Severity

# A small, fixed popularity list so these tests don't depend on the bundled snapshot.
POPULAR = PopularProjects(
    names=(
        "requests",
        "urllib3",
        "python-dateutil",
        "colorama",
        "django",
        "jellyfish",
        "numpy",
        "boto3",
        "boto",
        "six",
        "djangorestframework",
    ),
    label="test-list 1",
    source="https://example.org/test-list",
    snapshot=datetime(2026, 10, 1, tzinfo=UTC),
)


def check(name: str) -> CheckResult[TyposquatReport]:
    return typosquat_check(TyposquatRequest(name=name), POPULAR)


# --- Known typosquats are caught ------------------------------------------------------------


@pytest.mark.parametrize(
    ("squat", "target", "technique"),
    [
        ("reqeusts", "requests", "typo"),  # swapped letters
        ("requets", "requests", "typo"),  # dropped letter
        ("urlib3", "urllib3", "typo"),
        ("colourama", "colorama", "typo"),  # a real 2018 squat
        ("python3-dateutil", "python-dateutil", "typo"),  # a real 2019 squat
        ("djanga", "django", "typo"),
        ("pythondateutil", "python-dateutil", "separators"),
        ("django-rest-framework", "djangorestframework", "separators"),
        ("jeIlyfish", "jellyfish", "typo"),  # capital I for l: a real 2019 squat
        ("nurnpy", "numpy", "lookalike"),  # "rn" looks like "m"
        ("python-requests", "requests", "affix"),
        ("requests-py", "requests", "affix"),
    ],
)
def test_known_typosquat_patterns_are_flagged(squat: str, target: str, technique: str) -> None:
    result = check(squat)
    assert result.status is CheckStatus.COMPLETED
    assert result.data is not None
    match = result.data.similar_to[0]
    assert (match.name, match.technique) == (target, technique)
    (finding,) = result.findings
    assert finding.code == "typosquat.similar_name"
    assert finding.severity is Severity.HIGH
    assert finding.confidence in (Confidence.LOW, Confidence.MEDIUM)


def test_affix_only_matches_have_low_confidence() -> None:
    (finding,) = check("python-requests").findings
    assert finding.confidence is Confidence.LOW


def test_typo_matches_have_medium_confidence() -> None:
    (finding,) = check("reqeusts").findings
    assert finding.confidence is Confidence.MEDIUM


# --- Known-good names are not flagged -------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["requests", "Requests", "boto", "boto3", "six", "python_dateutil"]
)
def test_established_projects_are_never_flagged(name: str) -> None:
    result = check(name)
    assert result.findings == ()
    assert result.data is not None and result.data.popular_rank is not None


@pytest.mark.parametrize(
    "name", ["httpx", "fastapi", "my-internal-tool", "sqlmodel", "sx", "nampy-tools"]
)
def test_unrelated_names_are_not_flagged(name: str) -> None:
    result = check(name)
    assert result.findings == ()
    assert result.data is not None and result.data.similar_to == ()


def test_short_popular_names_are_not_typo_targets() -> None:
    # "six" is too short: nearly every three-letter name is one edit away from it.
    assert check("sax").findings == ()


# --- Output ---------------------------------------------------------------------------------


def test_report_and_evidence() -> None:
    result = check("reqeusts")
    assert result.data is not None
    assert result.data.name == "reqeusts"
    assert result.data.popular_rank is None
    assert result.data.dataset == "test-list 1"
    assert result.data.similar_to[0].rank == 1
    assert result.data.similar_to[0].distance == 1
    evidence = result.evidence[0]
    assert evidence.source == "https://example.org/test-list"
    assert "1 similar" in evidence.observation


# --- Edit distance --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "distance"),
    [
        ("requests", "requests", 0),
        ("reqeusts", "requests", 1),  # one swap, not two substitutions
        ("requets", "requests", 1),
        ("abc", "", 3),
        ("kitten", "sitting", 3),
        ("ca", "abc", 3),  # this simpler variant does not chain a swap with an insertion
    ],
)
def test_damerau_levenshtein(a: str, b: str, distance: int) -> None:
    assert damerau_levenshtein(a, b) == distance
    assert damerau_levenshtein(b, a) == distance


@pytest.mark.parametrize(
    ("a", "b"), [("kitten", "sitting"), ("abcdefgh", "badcfehg"), ("x" * 20, "y")]
)
def test_limited_distance_agrees_with_full_distance(a: str, b: str) -> None:
    full = damerau_levenshtein(a, b)
    for limit in range(0, full + 2):
        limited = damerau_levenshtein(a, b, limit=limit)
        assert limited == (full if full <= limit else limit + 1)


# --- The bundled snapshot -------------------------------------------------------------------


def test_bundled_snapshot_loads_and_is_well_formed() -> None:
    projects = bundled_projects()
    assert len(projects.names) == 15000
    assert len(set(projects.names)) == len(projects.names)
    assert projects.label == "top-pypi-packages 2026.10.1"
    assert projects.source.startswith("https://doi.org/")
    assert projects.snapshot.tzinfo is not None
    assert projects.rank("requests") is not None


def test_bundled_snapshot_catches_a_classic_typosquat() -> None:
    result = typosquat_check(TyposquatRequest(name="reqeusts"))
    assert result.data is not None
    assert result.data.similar_to[0].name == "requests"


# --- Confidence rules (tuned against 10,000 real, less-popular projects) ---------------------

FAMILY = PopularProjects(
    names=("mypy-boto3-ecr", "gitdb", "progressbar2", "cachecontrol", "pyomo", "langchain-core"),
    label="family-list 1",
    source="https://example.org/family-list",
    snapshot=datetime(2026, 10, 1, tzinfo=UTC),
)


@pytest.mark.parametrize(
    ("name", "technique", "confidence"),
    [
        ("gitdb2", "version_suffix", Confidence.LOW),  # name + version number
        ("progressbar", "version_suffix", Confidence.LOW),  # popular one has the number
        ("mypy-boto3-emr", "typo", Confidence.LOW),  # sibling in a family of packages
        ("pymoo", "typo", Confidence.LOW),  # short names collide by chance
        ("langchain-cohere", "typo", Confidence.LOW),  # two edits apart
        ("cachecontroll", "typo", Confidence.MEDIUM),  # one edit on a long name
    ],
)
def test_confidence_rules(name: str, technique: str, confidence: Confidence) -> None:
    result = typosquat_check(TyposquatRequest(name=name), FAMILY)
    assert result.data is not None
    match = result.data.similar_to[0]
    assert (match.technique, match.confidence) == (technique, confidence)
    assert result.findings[0].confidence is confidence
