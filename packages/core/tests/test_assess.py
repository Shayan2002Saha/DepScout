"""assess_package end to end, against a fake PyPI, OSV and GuardDog (no network)."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from core_testing import Artifact, FakeSleep, Release, RoutedServer, Scenario, sdist, wheel
from test_static_scan import fake_guarddog, guarddog_report

from depscout_core.analysis.guarddog import GuardDogScanner
from depscout_core.analysis.typosquat import PopularProjects
from depscout_core.assessment.assess import (
    AssessmentReport,
    AssessRequest,
    Checkers,
    assess_package,
)
from depscout_core.assessment.compact import compact_advisories, compact_versions
from depscout_core.github import GitHubClient
from depscout_core.jobs import InMemoryJobRunner, JobState
from depscout_core.models import CheckResult, CheckStatus, Outcome, Severity, UntrustedContent
from depscout_core.registry.metadata import ReleaseFile, VersionInfo, VersionList
from depscout_core.registry.pypi import PyPIClient
from depscout_core.tasks import TASKS
from depscout_core.vuln.osv import QUERY_URL, Advisory, AffectedRange, OsvClient, OsvReport

pytestmark = pytest.mark.anyio

SIMPLE_URL = "https://pypi.org/simple/demo/"
POPULAR = PopularProjects(
    names=("requests", "numpy"),
    label="test list",
    source="test",
    snapshot=datetime(2026, 10, 1, tzinfo=UTC),
)
CODE = {"demo/__init__.py": b"def add(a, b):\n    return a + b\n"}
# A start-up hook like litellm 1.82.8's. Only ever read as data, never run.
EVIL_PTH = b"import base64; exec(base64.b64decode('cHJpbnQoMSk='))\n"


def release(version: str, files: dict[str, bytes]) -> Release:
    return Release(
        version, [Artifact(wheel(version, files)), Artifact(sdist(version, files), kind="sdist")]
    )


def osv_answer(malicious_in: str | None = None) -> Any:
    def answer(request: httpx.Request) -> httpx.Response:
        version = json.loads(request.content)["version"]
        vulns = []
        if version == malicious_in:
            vulns.append(
                {
                    "id": "MAL-2026-1",
                    "summary": "Malicious code in demo",
                    "affected": [{"package": {"name": "demo", "ecosystem": "PyPI"}}],
                }
            )
        return httpx.Response(200, json={"vulns": vulns})

    return answer


def scenario(*releases: Release, malicious_in: str | None = None) -> Scenario:
    simple = {
        "files": [
            {"filename": a.filename(r.version), "provenance": None}
            for r in releases
            for a in r.artifacts
        ]
    }
    return Scenario(
        list(releases),
        overrides={
            SIMPLE_URL: httpx.Response(200, json=simple),
            QUERY_URL: osv_answer(malicious_in),
        },
    )


async def assess(
    scenario: Scenario,
    scanner: GuardDogScanner | None,
    request: AssessRequest | None = None,
    osv: type[OsvClient] = OsvClient,
) -> AssessmentReport:
    server = RoutedServer(scenario.routes())
    async with server.fetcher(FakeSleep()) as fetcher:
        checkers = Checkers(
            pypi=PyPIClient(fetcher),
            github=GitHubClient(fetcher),
            osv=osv(fetcher),
            scanner=scanner,
            popular=POPULAR,
        )
        return await assess_package(checkers, request or AssessRequest(name="demo"))


def statuses(report: AssessmentReport) -> dict[str, CheckStatus]:
    return {result.check: result.status for result in report.checks.all()}


# --- Outcomes from real archives ------------------------------------------------------------


async def test_clean_update_has_no_blocking_findings(tmp_path: Path) -> None:
    report = await assess(
        scenario(release("1.0", CODE), release("1.1", {**CODE, "demo/util.py": b"X = 1\n"})),
        fake_guarddog(tmp_path, guarddog_report([])),
    )
    assert report.version == "1.1" and report.compared_with == "1.0"  # defaults
    assert set(statuses(report).values()) == {CheckStatus.COMPLETED}
    assert report.outcome.outcome is Outcome.NO_BLOCKING_FINDINGS
    assert report.rules_version == "3"


async def test_litellm_style_startup_hook_is_avoid_before_any_advisory(tmp_path: Path) -> None:
    report = await assess(
        scenario(release("1.0", CODE), release("1.1", {**CODE, "demo_init.pth": EVIL_PTH})),
        fake_guarddog(tmp_path, guarddog_report([])),
    )
    assert report.outcome.outcome is Outcome.AVOID
    assert report.reasons[0].rule == "startup_hook"
    assert report.reasons[0].findings == ("diff_versions: startup.pth_import",)


async def test_malicious_advisory_is_avoid(tmp_path: Path) -> None:
    report = await assess(
        scenario(release("1.0", CODE), release("1.1", CODE), malicious_in="1.1"),
        fake_guarddog(tmp_path, guarddog_report([])),
    )
    assert report.outcome.outcome is Outcome.AVOID
    assert report.reasons[0].rule == "malicious_advisory"


async def test_chosen_versions_are_used(tmp_path: Path) -> None:
    report = await assess(
        scenario(release("1.0", CODE), release("1.1", CODE), release("1.2", CODE)),
        fake_guarddog(tmp_path, guarddog_report([])),
        AssessRequest(name="demo", version="1.2.0", compare_to="1.0"),  # 1.2.0 is 1.2
    )
    assert report.version == "1.2.0" and report.compared_with == "1.0"
    assert report.outcome.outcome is Outcome.NO_BLOCKING_FINDINGS


# --- A release that doesn't exist (DS-71) --------------------------------------------------


def osv_with(*vulns: dict[str, Any]) -> Any:
    """OSV answering for any version, as it does by version range."""
    return lambda request: httpx.Response(200, json={"vulns": list(vulns)})


CRITICAL = {
    "id": "GHSA-2c3q-4hgg-mrw3",
    "summary": "Heap overflow",
    "database_specific": {"severity": "CRITICAL"},
    "affected": [{"package": {"name": "demo", "ecosystem": "PyPI"},
                  "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"},
                                                               {"fixed": "9.0"}]}]}],
}  # fmt: skip
MALWARE = {
    "id": "MAL-2026-7",
    "summary": "Malicious code in demo",
    "affected": [{"package": {"name": "demo", "ecosystem": "PyPI"}}],
}


async def test_a_release_that_does_not_exist_needs_review_with_one_finding(tmp_path: Path) -> None:
    case = scenario(release("1.0", CODE), release("2.0", CODE))
    case.overrides[QUERY_URL] = osv_with(CRITICAL)  # matches 1.5 by range only
    report = await assess(
        case,
        fake_guarddog(tmp_path, guarddog_report([])),
        AssessRequest(name="demo", version="1.5"),
    )
    assert report.outcome.outcome is Outcome.NEEDS_REVIEW
    assert [r.rule for r in report.reasons] == ["no_such_release"]
    assert "register" not in report.outcome.rationale
    assert not any(f.code.startswith("vuln.") for f in report.findings)  # none by range
    missing = [f for f in report.findings if f.code == "registry.version_not_found"]
    assert len(missing) == 1 and missing[0].title == "demo has no release 1.5 on PyPI"
    observation = report.checks.metadata.findings[-1].evidence[0].observation
    assert "the nearest are 1.0 and 2.0" in observation and "the latest is 2.0" in observation
    assert statuses(report)["osv_lookup"] is CheckStatus.INCONCLUSIVE  # never "nothing found"
    for check in ("check_provenance", "diff_versions", "static_scan"):
        assert statuses(report)[check] is CheckStatus.SKIPPED
    assert report.checks.osv.reason == "demo has no release 1.5 on PyPI"
    # One cause, one reason: the incomplete checks are notes, not four more reasons.
    assert len(report.notes) == 4


async def test_a_removed_malicious_release_is_still_avoid(tmp_path: Path) -> None:
    # A malicious release is often taken off PyPI; its malware report must still be seen (DS-66).
    case = scenario(release("1.0", CODE), release("2.0", CODE))
    case.overrides[QUERY_URL] = osv_with(MALWARE, CRITICAL)
    report = await assess(
        case,
        fake_guarddog(tmp_path, guarddog_report([])),
        AssessRequest(name="demo", version="1.5"),
    )
    assert report.outcome.outcome is Outcome.AVOID
    assert report.reasons[0].rule == "malicious_advisory"
    assert [f.code for f in report.findings if f.code.startswith("vuln.")] == [
        "vuln.malicious_package"
    ]


async def test_a_release_spelled_differently_still_exists(tmp_path: Path) -> None:
    report = await assess(
        scenario(release("1.0", CODE), release("2.0", CODE)),
        fake_guarddog(tmp_path, guarddog_report([])),
        AssessRequest(name="demo", version="2.0.0"),  # PyPI lists it as 2.0
    )
    assert report.outcome.outcome is Outcome.NO_BLOCKING_FINDINGS
    assert not any(f.code == "registry.version_not_found" for f in report.findings)


# --- Incomplete assessments -----------------------------------------------------------------


async def test_without_guarddog_the_assessment_needs_review() -> None:
    report = await assess(scenario(release("1.0", CODE), release("1.1", CODE)), scanner=None)
    assert statuses(report)["static_scan"] is CheckStatus.SKIPPED
    assert report.outcome.outcome is Outcome.NEEDS_REVIEW


async def test_first_release_cannot_be_diffed_so_it_needs_review(tmp_path: Path) -> None:
    report = await assess(
        scenario(release("1.0", CODE)), fake_guarddog(tmp_path, guarddog_report([]))
    )
    assert statuses(report)["diff_versions"] is CheckStatus.SKIPPED
    assert report.outcome.outcome is Outcome.NEEDS_REVIEW
    assert "no earlier release" in report.outcome.rationale


async def test_pypi_down_skips_the_version_checks_and_needs_review(tmp_path: Path) -> None:
    broken = Scenario(
        [release("1.0", CODE)],
        overrides={"https://pypi.org/pypi/demo/json": httpx.Response(503)},
    )
    report = await assess(broken, fake_guarddog(tmp_path, guarddog_report([])))
    assert report.version is None
    found = statuses(report)
    assert found["get_package_metadata"] is CheckStatus.FAILED
    for check in ("osv_lookup", "check_provenance", "diff_versions", "static_scan"):
        assert found[check] is CheckStatus.SKIPPED
    assert report.outcome.outcome is Outcome.NEEDS_REVIEW


async def test_a_crashing_check_fails_alone(tmp_path: Path) -> None:
    class BrokenOsv(OsvClient):
        async def query(self, name: str, version: str) -> Any:
            raise RuntimeError("bug with text from /tmp/package/setup.py")

    report = await assess(
        scenario(release("1.0", CODE), release("1.1", CODE)),
        fake_guarddog(tmp_path, guarddog_report([])),
        osv=BrokenOsv,
    )
    assert report.checks.osv.status is CheckStatus.FAILED
    assert report.checks.osv.reason == "internal error (RuntimeError)"
    assert statuses(report)["diff_versions"] is CheckStatus.COMPLETED
    assert report.outcome.outcome is Outcome.NEEDS_REVIEW


# --- As a job -------------------------------------------------------------------------------


async def test_assessment_runs_as_a_job(tmp_path: Path) -> None:
    server = RoutedServer(scenario(release("1.0", CODE), release("1.1", CODE)).routes())
    async with server.fetcher(FakeSleep()) as fetcher:
        checkers = Checkers(
            PyPIClient(fetcher),
            GitHubClient(fetcher),
            OsvClient(fetcher),
            fake_guarddog(tmp_path, guarddog_report([])),
            POPULAR,
        )
        runner = InMemoryJobRunner(checkers, TASKS)
        job = await runner.submit("assess_package", AssessRequest(name="demo"))
        for _ in range(500):
            if (await runner.status(job.job_id)).state is JobState.SUCCEEDED:
                break
            await asyncio.sleep(0.01)
    outcome = await runner.result(job.job_id)
    assert outcome.result is not None
    assert outcome.result["outcome"]["outcome"] == "no_blocking_findings"


# --- Report size ----------------------------------------------------------------------------


def test_a_pillow_sized_history_gives_a_compact_report() -> None:
    # pillow publishes about 75 files per release, and an old pillow has 60 advisories.
    now = datetime(2026, 10, 21, tzinfo=UTC)
    files = tuple(
        ReleaseFile(
            filename=f"pillow-1.0-cp3{i}-manylinux_x86_64.whl",
            package_type="bdist_wheel",
            size=1_000_000,
            sha256="a" * 64,
            uploaded_at=now,
            url=f"https://files.pythonhosted.org/packages/{'ab' * 30}/pillow-{i}.whl",
            yanked=False,
        )
        for i in range(75)
    )
    history = VersionList(
        name="pillow",
        total_versions=120,
        versions=tuple(
            VersionInfo(
                version=f"1.{n}", uploaded_at=now, yanked=False, yanked_reason=None, files=files
            )
            for n in range(20)
        ),
        truncated=True,
    )
    advisories = tuple(
        Advisory(
            id=f"GHSA-{n:04d}",
            aliases=(f"CVE-2016-{n:04d}",),
            kind="vulnerability",
            severity=Severity.HIGH,
            severity_source="GitHub advisory rating: HIGH",
            summary=UntrustedContent.wrap("Buffer overflow in an image decoder", source="osv"),
            details=UntrustedContent.wrap("x" * 1000, source="osv", max_chars=1000),
            affected_ranges=(AffectedRange(introduced="0", fixed="3.1.1"),),
            fixed_versions=("3.1.1",),
            references=tuple(f"https://example.test/ref/{n}/{r}" for r in range(10)),
            published=now,
            url=f"https://osv.dev/vulnerability/GHSA-{n:04d}",
        )
        for n in range(60)
    )
    full_versions = CheckResult(check="list_versions", status=CheckStatus.COMPLETED, data=history)
    full_osv = CheckResult(
        check="osv_lookup",
        status=CheckStatus.COMPLETED,
        data=OsvReport(name="pillow", version="1.19", advisories=advisories, malicious=False),
    )
    before = len(full_versions.model_dump_json()) + len(full_osv.model_dump_json())

    versions, osv = compact_versions(full_versions), compact_advisories(full_osv)
    after = len(versions.model_dump_json()) + len(osv.model_dump_json())

    assert before > 500_000 and after < 30_000
    assert versions.data is not None and versions.data.versions[0].files == 75
    assert osv.data is not None and len(osv.data.advisories) == 60
    assert osv.data.advisories[0].fixed_versions == ("3.1.1",)  # what to upgrade to stays


def test_compacting_keeps_status_reason_findings_and_evidence() -> None:
    failed: CheckResult[OsvReport] = CheckResult(
        check="osv_lookup", status=CheckStatus.FAILED, reason="OSV timed out"
    )
    assert compact_advisories(failed).model_dump() == failed.model_dump()
