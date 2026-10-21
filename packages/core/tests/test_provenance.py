"""check_provenance against small, synthetic release histories.

Each scenario is a list of releases (oldest first) saying whether each one was attested on
PyPI and tagged on GitHub; the fake server then serves matching PyPI and GitHub responses.
"""

import json
import time
from dataclasses import dataclass, field

import httpx
import pytest
from core_testing import FakeSleep, RoutedServer, Step, raises

from depscout_core.github import GitHubClient
from depscout_core.models import CheckResult, CheckStatus, Confidence
from depscout_core.registry.provenance import (
    ProvenanceReport,
    ProvenanceRequest,
    check_provenance,
    tag_version,
)
from depscout_core.registry.pypi import PyPIClient

pytestmark = pytest.mark.anyio

PROJECT_URL = "https://pypi.org/pypi/demo/json"
SIMPLE_URL = "https://pypi.org/simple/demo/"
TAGS_URL = "https://api.github.com/repos/demo-org/demo/tags?per_page=100&page=1"
REPO = "demo-org/demo"


@dataclass
class Release:
    version: str
    attested: bool = True
    tagged: bool = True
    workflow: str = "release.yml"
    repository: str = REPO


@dataclass
class Scenario:
    releases: list[Release]
    source_url: str | None = f"https://github.com/{REPO}"
    overrides: dict[str, Step] = field(default_factory=dict)

    def filename(self, release: Release) -> str:
        return f"demo-{release.version}-py3-none-any.whl"

    def provenance_url(self, release: Release) -> str:
        return (
            f"https://pypi.org/integrity/demo/{release.version}/{self.filename(release)}/provenance"
        )

    def routes(self) -> dict[str, Step]:
        releases = {
            r.version: [
                {
                    "filename": self.filename(r),
                    "packagetype": "bdist_wheel",
                    "size": 100,
                    "digests": {"sha256": "a" * 64},
                    "upload_time_iso_8601": f"2025-01-{i + 1:02d}T00:00:00Z",
                    "url": f"https://files.pythonhosted.org/x/{self.filename(r)}",
                }
            ]
            for i, r in enumerate(self.releases)
        }
        urls = {"Source": self.source_url} if self.source_url else {}
        project = {
            "info": {"name": "demo", "version": self.releases[-1].version, "project_urls": urls},
            "releases": releases,
        }
        simple = {
            "files": [
                {
                    "filename": self.filename(r),
                    "provenance": self.provenance_url(r) if r.attested else None,
                }
                for r in self.releases
            ]
        }
        tags = [{"name": f"v{r.version}"} for r in reversed(self.releases) if r.tagged]
        routes: dict[str, Step] = {
            PROJECT_URL: json_response(project),
            SIMPLE_URL: json_response(simple),
            TAGS_URL: json_response(tags),
        }
        for r in self.releases:
            if r.attested:
                publisher = {
                    "kind": "GitHub",
                    "repository": r.repository,
                    "workflow": r.workflow,
                    "environment": "pypi",
                }
                routes[self.provenance_url(r)] = json_response(
                    {
                        "version": 1,
                        "attestation_bundles": [{"publisher": publisher, "attestations": [{}]}],
                    }
                )
        routes.update(self.overrides)
        return routes


def json_response(data: object) -> httpx.Response:
    return httpx.Response(200, content=json.dumps(data).encode())


def steady(count: int = 6) -> list[Release]:
    return [Release(f"1.{i}.0") for i in range(count)]


async def run(
    scenario: Scenario, version: str | None = None
) -> tuple[CheckResult[ProvenanceReport], RoutedServer]:
    server = RoutedServer(scenario.routes())
    async with server.fetcher(FakeSleep()) as fetcher:
        result = await check_provenance(
            PyPIClient(fetcher),
            GitHubClient(fetcher),
            ProvenanceRequest(name="demo", version=version or scenario.releases[-1].version),
        )
    return result, server


def codes(result: CheckResult[ProvenanceReport]) -> set[str]:
    return {f.code for f in result.findings}


# --- Consistent history ----------------------------------------------------------------------


async def test_consistent_release_has_no_findings() -> None:
    result, _ = await run(Scenario(steady()))
    assert result.status is CheckStatus.COMPLETED
    assert result.findings == ()
    report = result.data
    assert report is not None
    assert report.history == "consistent"
    assert report.target.attested is True and report.target.tagged is True
    assert report.target.tag == "v1.5.0"
    assert report.target.publisher is not None and report.target.publisher.workflow == "release.yml"
    assert [p.version for p in report.previous] == ["1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"]
    assert report.tag_repository == f"https://github.com/{REPO}"


async def test_typical_check_uses_one_github_request() -> None:
    _, server = await run(Scenario(steady()))
    assert server.hits("api.github.com") == 1


async def test_only_the_last_five_releases_are_compared() -> None:
    result, _ = await run(Scenario(steady(9)))
    assert result.data is not None
    assert [p.version for p in result.data.previous] == [
        "1.3.0",
        "1.4.0",
        "1.5.0",
        "1.6.0",
        "1.7.0",
    ]


# --- The litellm 1.82.8 pattern ------------------------------------------------------------


async def test_release_breaking_the_projects_habit_is_a_deviation() -> None:
    # Every earlier release was attested and tagged; the new one is neither, as with a
    # version uploaded straight to PyPI with stolen credentials.
    releases = [*steady(5), Release("1.5.0", attested=False, tagged=False)]
    result, _ = await run(Scenario(releases))
    assert result.status is CheckStatus.COMPLETED
    assert codes(result) == {"provenance.attestation_missing", "provenance.tag_missing"}
    missing = next(f for f in result.findings if f.code == "provenance.attestation_missing")
    assert missing.confidence is Confidence.HIGH  # every earlier release was attested
    assert result.data is not None
    assert result.data.history == "deviation"
    # Tags were read from the repository the earlier attestations name.
    assert result.data.tag_repository == f"https://github.com/{REPO}"


async def test_partly_attested_history_lowers_confidence() -> None:
    releases = [Release("1.0.0", attested=False), *steady(5)[1:], Release("1.5.0", attested=False)]
    result, _ = await run(Scenario(releases))
    missing = next(f for f in result.findings if f.code == "provenance.attestation_missing")
    assert missing.confidence is Confidence.MEDIUM


async def test_workflow_rename_in_the_same_repository_is_low_confidence() -> None:
    # pluggy 1.7.0 moved publishing from main.yml to deploy.yml: routine, and only possible
    # with write access to the repository.
    releases = [*steady(5), Release("1.5.0", workflow="totally-new.yml")]
    result, _ = await run(Scenario(releases))
    assert codes(result) == {"provenance.publisher_changed"}
    assert result.findings[0].confidence is Confidence.LOW
    assert "same repository" in result.findings[0].title


async def test_publishing_from_another_repository_is_medium_confidence() -> None:
    releases = [*steady(5), Release("1.5.0", repository="someone-else/demo")]
    scenario = Scenario(releases, source_url=None)
    other_tags = TAGS_URL.replace("demo-org/demo", "someone-else/demo")
    scenario.overrides[other_tags] = json_response([])
    result, _ = await run(scenario)
    changed = next(f for f in result.findings if f.code == "provenance.publisher_changed")
    assert changed.confidence is Confidence.MEDIUM
    assert "different repository" in changed.title


async def test_repository_capitalisation_change_is_not_a_publisher_change() -> None:
    # GitHub treats Demo-Org/Demo and demo-org/demo as the same repository.
    releases = [*steady(5), Release("1.5.0", repository="Demo-Org/Demo")]
    scenario = Scenario(releases)
    # Like the real API, the fake GitHub answers the repository under either capitalisation.
    scenario.overrides[TAGS_URL.replace("demo-org/demo", "Demo-Org/Demo")] = scenario.routes()[
        TAGS_URL
    ]
    result, _ = await run(scenario)
    assert "provenance.publisher_changed" not in codes(result)


async def test_linked_repository_that_did_not_publish_is_flagged() -> None:
    # The package points at a famous repository, but its attestations say demo-org published it.
    result, _ = await run(Scenario(steady(), source_url="https://github.com/famous/project"))
    mismatch = next(f for f in result.findings if f.code == "provenance.repository_mismatch")
    assert mismatch.confidence is Confidence.MEDIUM


async def test_release_repository_of_the_same_owner_is_low_confidence() -> None:
    # numpy links numpy/numpy but publishes from numpy/numpy-release.
    result, _ = await run(Scenario(steady(), source_url="https://github.com/Demo-Org/website"))
    mismatch = next(f for f in result.findings if f.code == "provenance.repository_mismatch")
    assert mismatch.confidence is Confidence.LOW
    assert "same GitHub owner" in mismatch.title


async def test_rarely_tagged_project_is_not_flagged_for_a_missing_tag() -> None:
    releases = [Release(f"1.{i}.0", tagged=(i == 0)) for i in range(5)] + [
        Release("1.5.0", tagged=False)
    ]
    result, _ = await run(Scenario(releases))
    assert "provenance.tag_missing" not in codes(result)


# --- Never had provenance ------------------------------------------------------------------


async def test_project_without_any_provenance_is_unverifiable_not_suspicious() -> None:
    releases = [Release(f"1.{i}.0", attested=False, tagged=False) for i in range(6)]
    result, _ = await run(Scenario(releases))
    assert result.status is CheckStatus.COMPLETED
    assert result.findings == ()
    assert result.data is not None and result.data.history == "unverifiable"


async def test_project_with_no_repository_link_and_no_attestations_is_unverifiable() -> None:
    releases = [Release(f"1.{i}.0", attested=False, tagged=False) for i in range(3)]
    result, server = await run(Scenario(releases, source_url=None))
    assert result.data is not None
    assert result.data.tag_repository is None
    assert result.data.target.tagged is None  # unknown, not "missing"
    assert result.data.history == "unverifiable"
    assert server.hits("api.github.com") == 0


# --- GitHub unavailable --------------------------------------------------------------------


def rate_limited() -> httpx.Response:
    reset = str(int(time.time()) + 3600)
    return httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset})


async def test_github_rate_limit_makes_the_check_inconclusive_not_tag_missing() -> None:
    releases = [*steady(5), Release("1.5.0", attested=False, tagged=False)]
    result, _ = await run(Scenario(releases, overrides={TAGS_URL: rate_limited()}))
    assert result.status is CheckStatus.INCONCLUSIVE
    assert result.reason is not None and "GitHub tags unavailable: rate limited" in result.reason
    assert result.data is not None and result.data.target.tagged is None
    # The tag finding needs GitHub; the attestation finding does not, so it is still reported.
    assert codes(result) == {"provenance.attestation_missing"}


async def test_github_unreachable_makes_the_check_inconclusive() -> None:
    overrides: dict[str, Step] = {TAGS_URL: raises(httpx.ConnectError)}
    result, _ = await run(Scenario(steady(), overrides=overrides))
    assert result.status is CheckStatus.INCONCLUSIVE
    assert result.reason is not None and "GitHub tags unavailable" in result.reason


async def test_pypi_attestation_index_down_makes_the_check_inconclusive() -> None:
    result, _ = await run(Scenario(steady(), overrides={SIMPLE_URL: httpx.Response(404)}))
    assert result.status is CheckStatus.INCONCLUSIVE
    assert result.data is not None and result.data.target.attested is None


# --- Missing package or version --------------------------------------------------------------


async def test_unknown_version_is_reported() -> None:
    result, _ = await run(Scenario(steady()), version="9.9.9")
    assert result.status is CheckStatus.COMPLETED
    assert codes(result) == {"registry.version_not_found"}


async def test_unknown_package_is_reported() -> None:
    result, _ = await run(Scenario(steady(), overrides={PROJECT_URL: httpx.Response(404)}))
    assert codes(result) == {"registry.not_found"}


async def test_pypi_down_fails_the_check() -> None:
    overrides: dict[str, Step] = {PROJECT_URL: raises(httpx.ConnectError)}
    result, _ = await run(Scenario(steady(), overrides=overrides))
    assert result.status is CheckStatus.FAILED


# --- Tag names ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("v2.0.5", "2.0.5"),
        ("2.8.0", "2.8.0"),
        ("release-1.2", "1.2"),
        ("demo-3.0.0rc1", "3.0.0rc1"),
        ("v1.82.6-stable", "1.82.6"),
        ("V1.0.POST2", "1.0.post2"),
        ("latest", None),
        ("nightly-build", None),
    ],
)
def test_tag_names_map_to_versions(tag: str, version: str | None) -> None:
    assert tag_version(tag) == version
