"""Compact forms of the supporting data that ``assess_package`` reports.

The assessment carries every check's result, but two can be very large without telling the reader
more: a project's release list (pillow publishes about 75 files per release, each with a digest
and URL) and the full text of every advisory (an old pillow release has more than 60). The rules
use neither (they work from findings, statuses, the diff, the scan and provenance), so the report
keeps a summary of each, with the same status, reason, findings and evidence. The full detail is
one call away: ``list_versions`` and ``osv_lookup`` are unchanged.
"""

from typing import Any, Literal

from pydantic import AwareDatetime, Field

from depscout_core.models import (
    MAX_SOURCE_LENGTH,
    CheckResult,
    PackageName,
    PackageVersion,
    Severity,
    StrictModel,
    UntrustedContent,
)
from depscout_core.registry.metadata import VersionList
from depscout_core.vuln.osv import OsvReport


class ReleaseSummary(StrictModel):
    version: str = Field(max_length=100)
    uploaded_at: AwareDatetime | None
    yanked: bool
    yanked_reason: UntrustedContent | None
    files: int = Field(ge=0, description="Number of files (wheels and sdists) in the release.")


class ReleaseHistory(StrictModel):
    """The release list without its files (see ``list_versions`` for them)."""

    name: PackageName
    total_versions: int = Field(ge=0)
    versions: tuple[ReleaseSummary, ...] = Field(
        description="The most recent releases, oldest first."
    )
    truncated: bool = Field(description="True if older releases were left out.")


class AdvisorySummary(StrictModel):
    """One advisory, without its text: each advisory's finding quotes its summary."""

    id: str = Field(max_length=100)
    aliases: tuple[str, ...]
    kind: Literal["malicious_package", "vulnerability"]
    severity: Severity
    fixed_versions: tuple[str, ...] = Field(description="Releases that fix it: what to upgrade to.")
    published: AwareDatetime | None
    url: str = Field(max_length=MAX_SOURCE_LENGTH)


class AdvisoryList(StrictModel):
    """OSV's advisories without their long descriptions (see ``osv_lookup`` for them)."""

    name: PackageName
    version: PackageVersion
    advisories: tuple[AdvisorySummary, ...] = Field(
        description="Advisories affecting this version. Empty means none known."
    )
    malicious: bool = Field(description="True if any advisory reports malicious code.")


def compact_versions(result: CheckResult[Any]) -> CheckResult[ReleaseHistory]:
    data: VersionList | None = result.data
    history = (
        None
        if data is None
        else ReleaseHistory(
            name=data.name,
            total_versions=data.total_versions,
            versions=tuple(
                ReleaseSummary(
                    version=v.version,
                    uploaded_at=v.uploaded_at,
                    yanked=v.yanked,
                    yanked_reason=v.yanked_reason,
                    files=len(v.files),
                )
                for v in data.versions
            ),
            truncated=data.truncated,
        )
    )
    return _with_data(result, history)


def compact_advisories(result: CheckResult[Any]) -> CheckResult[AdvisoryList]:
    data: OsvReport | None = result.data
    advisories = (
        None
        if data is None
        else AdvisoryList(
            name=data.name,
            version=data.version,
            advisories=tuple(
                AdvisorySummary(
                    id=a.id,
                    aliases=a.aliases,
                    kind=a.kind,
                    severity=a.severity,
                    fixed_versions=a.fixed_versions,
                    published=a.published,
                    url=a.url,
                )
                for a in data.advisories
            ),
            malicious=data.malicious,
        )
    )
    return _with_data(result, advisories)


def _with_data[T: StrictModel](result: CheckResult[Any], data: T | None) -> CheckResult[T]:
    return CheckResult(
        check=result.check,
        status=result.status,
        reason=result.reason,
        data=data,
        findings=result.findings,
        evidence=result.evidence,
    )
