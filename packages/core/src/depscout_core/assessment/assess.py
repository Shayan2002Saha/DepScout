"""``assess_package``: run every Phase 1 check on one release and apply the outcome rules.

Plain Python, no LLM. It is slow (it downloads and scans the release), so the MCP server runs
it as a job (``depscout_core.jobs``). The name ``run_assessment`` is reserved for the Phase 3
LLM pipeline, which will start from this function's result.
"""

import asyncio
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Awaitable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import Field

from depscout_core.analysis.guarddog import GuardDogScanner
from depscout_core.analysis.handoff import HandoffScanner, Scanner
from depscout_core.analysis.static_scan import ScanRequest, static_scan
from depscout_core.analysis.typosquat import PopularProjects, TyposquatRequest, typosquat_check
from depscout_core.assessment.compact import compact_advisories, compact_versions
from depscout_core.assessment.rules import (
    RULES_VERSION,
    AssessmentChecks,
    Decision,
    Reason,
    WeighedFinding,
    decide,
)
from depscout_core.github import GitHubClient, github_token_from_env
from depscout_core.http import HttpFetcher
from depscout_core.models import (
    AssessmentOutcome,
    CheckResult,
    CheckStatus,
    OptionalVersion,
    PackageName,
    StrictModel,
    normalize_version,
)
from depscout_core.registry.diff import DiffReport, DiffRequest, OldSources, diff_with_sources
from depscout_core.registry.metadata import (
    CHECK_METADATA,
    CHECK_VERSIONS,
    MetadataRequest,
    VersionsRequest,
    get_package_metadata,
    list_versions,
)
from depscout_core.registry.provenance import ProvenanceRequest, check_provenance
from depscout_core.registry.pypi import PyPIClient
from depscout_core.registry.release_cache import (
    DEFAULT_LOCAL_SIZE,
    DIR_ENV_VAR,
    SIZE_ENV_VAR,
    ReleaseCache,
    parse_size,
)
from depscout_core.vuln.osv import OsvClient, OsvRequest, osv_lookup

logger = logging.getLogger(__name__)


# --- Inputs and outputs ---------------------------------------------------------------------


class AssessRequest(StrictModel):
    name: PackageName
    version: OptionalVersion = Field(
        default=None, description="Release to assess. Defaults to the latest on PyPI."
    )
    compare_to: OptionalVersion = Field(
        default=None,
        description="Release to diff against. Defaults to the one uploaded just before.",
    )


class AssessmentReport(StrictModel):
    name: PackageName
    version: str | None = Field(
        max_length=100, description="The release assessed; None if it could not be determined."
    )
    compared_with: str | None = Field(
        max_length=100, description="The release diff_versions compared against, if any."
    )
    rules_version: str = Field(
        max_length=20, description="Version of the outcome rules that produced this result."
    )
    outcome: AssessmentOutcome
    reasons: tuple[Reason, ...] = Field(description="The rules that matched, strictest first.")
    notes: tuple[str, ...] = Field(
        description="Supporting checks that did not complete; they do not change the outcome."
    )
    findings: tuple[WeighedFinding, ...] = Field(
        description="Every finding, with how the rules weighed it."
    )
    checks: AssessmentChecks = Field(description="Each check's full result and evidence.")


@dataclass(frozen=True)
class Checkers:
    """What the checks need to reach the outside world."""

    pypi: PyPIClient
    github: GitHubClient
    osv: OsvClient
    scanner: Scanner | None
    popular: PopularProjects | None = None  # None: the bundled snapshot


def locate_scanner() -> Scanner | None:
    """With ``DEPSCOUT_SCAN_DIR`` set, scans are handed to a scanner with no network (DS-43);
    otherwise GuardDog runs here, if it is installed."""
    return HandoffScanner.from_env() or GuardDogScanner.locate()


@contextmanager
def release_cache() -> Iterator[ReleaseCache]:
    """Where downloaded release files are kept for reuse (DS-44).

    ``DEPSCOUT_RELEASE_CACHE`` names a folder that outlives the process (the worker's volume in
    the Compose stack), capped at ``DEPSCOUT_RELEASE_CACHE_SIZE`` (default 2g). Without it, a
    temporary folder capped at 500 MB, removed when the process stops: nothing is left behind.
    """
    size_text = os.environ.get(SIZE_ENV_VAR, "").strip()
    configured = os.environ.get(DIR_ENV_VAR, "").strip()
    if configured:
        yield ReleaseCache(Path(configured), parse_size(size_text or "2g"))
        return
    max_bytes = parse_size(size_text) if size_text else DEFAULT_LOCAL_SIZE
    with tempfile.TemporaryDirectory(prefix="depscout-releases-") as folder:
        yield ReleaseCache(Path(folder), max_bytes)


@asynccontextmanager
async def live_checkers() -> AsyncIterator[Checkers]:
    """The real PyPI, GitHub and OSV clients and GuardDog (if installed); closed afterwards.

    The MCP server and the workers both build theirs here, so they reach the outside world in the
    same way. A GitHub token, if set in ``GITHUB_TOKEN``, is the process's own.
    """
    with release_cache() as releases:
        async with HttpFetcher() as fetcher:
            yield Checkers(
                pypi=PyPIClient(fetcher, releases=releases),
                github=GitHubClient(fetcher, token=github_token_from_env()),
                osv=OsvClient(fetcher),
                scanner=locate_scanner(),
            )


# --- The assessment -------------------------------------------------------------------------


async def assess_package(checkers: Checkers, request: AssessRequest) -> AssessmentReport:
    name = request.name
    typosquat = _guarded(
        "typosquat_check",
        asyncio.to_thread(typosquat_check, TyposquatRequest(name=name), checkers.popular),
    )
    versions = _guarded(CHECK_VERSIONS, list_versions(checkers.pypi, VersionsRequest(name=name)))
    metadata = await _guarded(
        CHECK_METADATA, get_package_metadata(checkers.pypi, MetadataRequest(name=name))
    )

    version, unresolved = request.version, None
    if version is None:
        version, unresolved = _latest(metadata)
    sources = OldSources()  # the old text of changed files, once the diff has run

    if version is None:
        reason = unresolved or "the version to assess could not be determined"
        typosquat_result, versions_result = await asyncio.gather(typosquat, versions)
        checks = AssessmentChecks(
            metadata=metadata,
            versions=compact_versions(versions_result),
            typosquat=typosquat_result,
            osv=_skipped("osv_lookup", reason),
            provenance=_skipped("check_provenance", reason),
            diff=_skipped("diff_versions", reason),
            static_scan=_skipped("static_scan", reason),
        )
    else:
        diff_request = DiffRequest(name=name, to_version=version, from_version=request.compare_to)

        async def diff() -> CheckResult[DiffReport]:
            nonlocal sources
            result, sources = await diff_with_sources(checkers.pypi, diff_request)
            return result

        (
            typosquat_result,
            versions_result,
            osv_result,
            provenance_result,
            diff_result,
            scan_result,
        ) = await asyncio.gather(
            typosquat,
            versions,
            _guarded(
                "osv_lookup", osv_lookup(checkers.osv, OsvRequest(name=name, version=version))
            ),
            _guarded(
                "check_provenance",
                check_provenance(
                    checkers.pypi, checkers.github, ProvenanceRequest(name=name, version=version)
                ),
            ),
            _guarded("diff_versions", diff()),
            _guarded(
                "static_scan",
                static_scan(
                    checkers.pypi, checkers.scanner, ScanRequest(name=name, version=version)
                ),
            ),
        )
        checks = AssessmentChecks(
            metadata=metadata,
            versions=compact_versions(versions_result),
            typosquat=typosquat_result,
            osv=compact_advisories(osv_result),
            provenance=provenance_result,
            diff=diff_result,
            static_scan=scan_result,
        )
    return report(name, version, checks, sources)


def report(
    name: str, version: str | None, checks: AssessmentChecks, sources: OldSources | None = None
) -> AssessmentReport:
    """Apply the rules to finished checks. Pure: the same inputs give the same report."""
    decision: Decision = decide(checks, sources)
    diff = checks.diff.data
    return AssessmentReport(
        name=name,
        version=version,
        compared_with=diff.from_version if diff else None,
        rules_version=RULES_VERSION,
        outcome=AssessmentOutcome(outcome=decision.outcome, rationale=decision.rationale),
        reasons=decision.reasons,
        notes=decision.notes,
        findings=decision.findings,
        checks=checks,
    )


# --- Helpers --------------------------------------------------------------------------------


def _latest(metadata: CheckResult[Any]) -> tuple[str | None, str | None]:
    """The latest version from the metadata check, or why there isn't one."""
    if metadata.data is None:
        if metadata.status is CheckStatus.COMPLETED:  # the package does not exist
            return None, "the package is not on PyPI"
        return None, f"the latest version could not be determined ({metadata.reason})"
    latest: str = metadata.data.latest_version
    try:
        return normalize_version(latest), None
    except ValueError:
        return None, f"PyPI's latest version {latest[:50]!r} is not a valid version"


async def _guarded[T: Any](check: str, call: Awaitable[CheckResult[T]]) -> CheckResult[T]:
    """Run one check; a crash (a bug: checks report problems in their result) fails only that
    check, not the whole assessment. Details go to the log, which may quote package text."""
    try:
        return await call
    except Exception as exc:
        logger.exception("check %s crashed", check)
        return CheckResult(
            check=check, status=CheckStatus.FAILED, reason=f"internal error ({type(exc).__name__})"
        )


def _skipped(check: str, reason: str) -> CheckResult[Any]:
    return CheckResult(check=check, status=CheckStatus.SKIPPED, reason=reason[:1000])
