"""The ``osv_lookup`` check: known vulnerabilities and malicious-package reports from OSV.dev.

OSV.dev combines GitHub's advisories (GHSA), the PyPA advisory database (PYSEC) and the
OpenSSF malicious-packages list (MAL). The same problem often appears under several IDs that
list each other as aliases; those are merged into one advisory.

"No advisories" is reported explicitly, but it is weak evidence on its own: databases lag
behind attacks. The litellm 1.82.8 malicious-package report reached OSV about 12 hours after
the release was uploaded.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

from pydantic import AwareDatetime, Field, ValidationError

from depscout_core._cache import TTLCache
from depscout_core.checks import failed_check
from depscout_core.http import FetchError, HttpFetcher, InvalidResponseError
from depscout_core.models import (
    MAX_SOURCE_LENGTH,
    CheckResult,
    CheckStatus,
    Confidence,
    Evidence,
    Finding,
    PackageName,
    PackageVersion,
    RawModel,
    Severity,
    StrictModel,
    UntrustedContent,
    normalize_name,
)
from depscout_core.registry.metadata import release_missing
from depscout_core.registry.pypi import PyPIClient

CHECK = "osv_lookup"
OSV_HOST = "api.osv.dev"
QUERY_URL = f"https://{OSV_HOST}/v1/query"
MAX_RESPONSE_BYTES = 20 * 1024 * 1024
MAX_PAGES = 5
SUMMARY_CHARS = 300
DETAILS_CHARS = 1000
MAX_REFERENCES = 5
_ID_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:-")

# GitHub's ratings, as OSV reports them in database_specific.severity.
_GITHUB_SEVERITY = {
    "LOW": Severity.LOW,
    "MODERATE": Severity.MEDIUM,
    "MEDIUM": Severity.MEDIUM,
    "HIGH": Severity.HIGH,
    "CRITICAL": Severity.CRITICAL,
}
_SEVERITY_RANK = list(Severity)


# --- Inputs and outputs ---------------------------------------------------------------------


class OsvRequest(StrictModel):
    name: PackageName
    version: PackageVersion


class AffectedRange(StrictModel):
    """One affected range: from ``introduced`` up to (not including) ``fixed``."""

    introduced: str | None = Field(default=None, max_length=100)
    fixed: str | None = Field(default=None, max_length=100)
    last_affected: str | None = Field(default=None, max_length=100)


class Advisory(StrictModel):
    id: str = Field(max_length=100)
    aliases: tuple[str, ...]
    kind: Literal["malicious_package", "vulnerability"]
    severity: Severity
    severity_source: str = Field(max_length=200)
    summary: UntrustedContent | None
    details: UntrustedContent | None
    affected_ranges: tuple[AffectedRange, ...]
    fixed_versions: tuple[str, ...]
    references: tuple[str, ...]
    published: AwareDatetime | None
    url: str = Field(max_length=MAX_SOURCE_LENGTH)


class OsvReport(StrictModel):
    name: PackageName
    version: PackageVersion
    advisories: tuple[Advisory, ...] = Field(
        description="Advisories affecting this version, aliases merged. Empty means none known."
    )
    malicious: bool = Field(description="True if any advisory reports malicious code.")


# --- OSV's response shape -------------------------------------------------------------------


class _RawEvent(RawModel):
    introduced: str | None = None
    fixed: str | None = None
    last_affected: str | None = None


class _RawRange(RawModel):
    type: str = ""
    events: list[_RawEvent] = Field(default_factory=list)


class _RawPackage(RawModel):
    name: str = ""
    ecosystem: str = ""


class _RawAffected(RawModel):
    package: _RawPackage | None = None
    ranges: list[_RawRange] = Field(default_factory=list)


class _RawReference(RawModel):
    url: str = ""


class _RawVuln(RawModel):
    id: str
    aliases: list[str] = Field(default_factory=list)
    summary: str | None = None
    details: str | None = None
    affected: list[_RawAffected] = Field(default_factory=list)
    references: list[_RawReference] = Field(default_factory=list)
    database_specific: dict[str, Any] | None = None
    published: AwareDatetime | None = None
    withdrawn: AwareDatetime | None = None


class _RawQueryResponse(RawModel):
    vulns: list[_RawVuln] = Field(default_factory=list)
    next_page_token: str | None = None


# --- Client ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class OsvResult:
    retrieved_at: datetime
    vulns: tuple[_RawVuln, ...]
    complete: bool  # False if OSV had more pages than we were willing to read


class OsvClient:
    """Queries OSV.dev for one PyPI package version. Results are cached for 10 minutes."""

    def __init__(
        self,
        fetcher: HttpFetcher,
        *,
        cache_ttl: float = 600.0,
        cache_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetcher = fetcher
        self._cache: TTLCache[tuple[str, str], OsvResult] = TTLCache(
            ttl=cache_ttl, max_entries=cache_entries, clock=clock
        )

    async def query(self, name: str, version: str) -> OsvResult:
        """Raises ``FetchError`` (including ``InvalidResponseError``) on failure."""
        key = (name, version)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        vulns: list[_RawVuln] = []
        token: str | None = None
        complete = False
        retrieved_at = datetime.now(UTC)
        for _ in range(MAX_PAGES):
            payload: dict[str, Any] = {
                "package": {"name": name, "ecosystem": "PyPI"},
                "version": version,
            }
            if token:
                payload["page_token"] = token
            fetched = await self._fetcher.post_json(
                QUERY_URL,
                payload,
                allowed_hosts=frozenset({OSV_HOST}),
                max_bytes=MAX_RESPONSE_BYTES,
            )
            page = _parse(fetched.content)
            vulns.extend(page.vulns)
            token = page.next_page_token
            if not token:
                complete = True
                break
        result = OsvResult(retrieved_at, tuple(vulns), complete)
        self._cache.set(key, result)
        return result


def _parse(content: bytes) -> _RawQueryResponse:
    try:
        return _RawQueryResponse.model_validate(json.loads(content))
    except (ValueError, ValidationError) as exc:  # ValidationError is a ValueError subclass
        raise InvalidResponseError(QUERY_URL, "OSV returned data in an unexpected format") from exc


# --- The check ------------------------------------------------------------------------------


async def osv_lookup(
    client: OsvClient, request: OsvRequest, pypi: PyPIClient | None = None
) -> CheckResult[OsvReport]:
    """Known vulnerabilities and malicious-package reports for one PyPI version.

    With ``pypi``, a release that isn't on PyPI (DS-66) makes the check inconclusive, with that
    reason, and keeps only malicious-package reports: OSV matches other advisories by version range
    alone, so it would list them for a release that doesn't exist, and "no advisories" for a made-up
    one would read as clean. A malicious release is often removed from PyPI, and its report must
    still be seen.
    """
    name, version = request.name, request.version
    try:
        result = await client.query(name, version)
    except FetchError as error:
        return failed_check(CHECK, error)
    missing = await release_missing(pypi, name, version) if pypi is not None else None

    now = datetime.now(UTC)
    live = [v for v in result.vulns if _valid_id(v.id) and not (v.withdrawn and v.withdrawn <= now)]
    advisories = tuple(_merge(group, name) for group in _alias_groups(live))
    if missing is not None:
        advisories = tuple(a for a in advisories if a.kind == "malicious_package")
    report = OsvReport(
        name=name,
        version=version,
        advisories=advisories,
        malicious=any(a.kind == "malicious_package" for a in advisories),
    )
    observation = (
        f"Queried the OSV API ({QUERY_URL}): {len(advisories)} advisories for PyPI {name} {version}"
        if advisories
        else f"Queried the OSV API ({QUERY_URL}): no advisories for PyPI {name} {version} as of "
        "this query"
    )
    # The API only answers POST requests, so the evidence links OSV's search page, which a
    # person can open in a browser.
    query_evidence = Evidence(
        source=search_url(name), retrieved_at=result.retrieved_at, observation=observation
    )
    if missing is not None:
        observation += (
            f"; {missing}, so only malicious-package reports are kept (other advisories would "
            "match it by version range alone)"
        )
        query_evidence = query_evidence.model_copy(update={"observation": observation[:1000]})
    findings = tuple(_finding(a, name, version, result.retrieved_at) for a in advisories)
    if missing is not None:
        status, reason = CheckStatus.INCONCLUSIVE, missing
    elif result.complete:
        status, reason = CheckStatus.COMPLETED, None
    else:
        status, reason = CheckStatus.INCONCLUSIVE, f"OSV had more than {MAX_PAGES} pages of results"
    return CheckResult(
        check=CHECK,
        status=status,
        reason=reason,
        data=report,
        findings=findings,
        evidence=(query_evidence,),
    )


# --- Merging aliases ------------------------------------------------------------------------


def _alias_groups(vulns: list[_RawVuln]) -> list[list[_RawVuln]]:
    """Group records that name each other (GHSA-x lists PYSEC-y as an alias, and so on)."""
    groups: list[tuple[set[str], list[_RawVuln]]] = []
    for vuln in vulns:
        names = {vuln.id, *(a for a in vuln.aliases if _valid_id(a))}
        overlapping = [g for g in groups if g[0] & names]
        merged_names, merged_records = set(names), [vuln]
        for group in overlapping:
            merged_names |= group[0]
            merged_records = group[1] + merged_records
            groups.remove(group)
        groups.append((merged_names, merged_records))
    return [records for _, records in groups]


def _primary(group: list[_RawVuln]) -> _RawVuln:
    # Prefer the malicious-package report, then GitHub's (it carries a severity rating).
    order = ("MAL-", "GHSA-", "PYSEC-")
    return min(
        group,
        key=lambda v: next((i for i, p in enumerate(order) if v.id.startswith(p)), len(order)),
    )


def _merge(group: list[_RawVuln], name: str) -> Advisory:
    primary = _primary(group)
    ids = {primary.id}
    aliases = sorted({x for v in group for x in (v.id, *v.aliases) if _valid_id(x)} - ids)
    malicious = any(v.id.startswith("MAL-") for v in group)
    severity, source = _severity(group, malicious)
    affected = [a for v in group for a in v.affected if _is_this_package(a, name)]
    ranges = tuple(
        AffectedRange(
            introduced=_short(e.introduced),
            fixed=_short(e.fixed),
            last_affected=_short(e.last_affected),
        )
        for a in (a for a in primary.affected if _is_this_package(a, name))
        for r in a.ranges
        if r.type == "ECOSYSTEM"
        for e in r.events
        if e.introduced or e.fixed or e.last_affected
    )
    fixed = sorted(
        {f for a in affected for r in a.ranges for e in r.events if (f := _short(e.fixed))}
    )
    summary = next((v.summary for v in [primary, *group] if v.summary), None)
    details = next((v.details for v in [primary, *group] if v.details), None)
    references = [
        r.url
        for r in primary.references
        if r.url.startswith(("https://", "http://")) and len(r.url) <= MAX_SOURCE_LENGTH
    ][:MAX_REFERENCES]
    return Advisory(
        id=primary.id,
        aliases=tuple(aliases),
        kind="malicious_package" if malicious else "vulnerability",
        severity=severity,
        severity_source=source,
        summary=_wrap(summary, f"OSV summary of {primary.id}", SUMMARY_CHARS),
        details=_wrap(details, f"OSV details of {primary.id}", DETAILS_CHARS),
        affected_ranges=ranges,
        fixed_versions=tuple(fixed),
        references=tuple(references),
        published=min((v.published for v in group if v.published), default=None),
        url=f"https://osv.dev/vulnerability/{primary.id}",
    )


def _severity(group: list[_RawVuln], malicious: bool) -> tuple[Severity, str]:
    if malicious:
        return Severity.CRITICAL, "malicious-package report"
    rated: list[tuple[Severity, str]] = []
    for vuln in group:
        label = (vuln.database_specific or {}).get("severity")
        if isinstance(label, str) and label.upper() in _GITHUB_SEVERITY:
            rated.append((_GITHUB_SEVERITY[label.upper()], label.upper()))
    if not rated:
        return Severity.MEDIUM, "not rated by the database; defaulted to medium"
    severity, label = max(rated, key=lambda pair: _SEVERITY_RANK.index(pair[0]))
    return severity, f"GitHub advisory rating: {label}"


def _finding(advisory: Advisory, name: str, version: str, retrieved_at: datetime) -> Finding:
    malicious = advisory.kind == "malicious_package"
    return Finding(
        code="vuln.malicious_package" if malicious else "vuln.known_vulnerability",
        title=(
            f"{advisory.id}: {name} {version} is reported to contain malicious code"
            if malicious
            else f"{advisory.id}: known vulnerability affecting {name} {version}"
        ),
        severity=advisory.severity,
        confidence=Confidence.HIGH,
        evidence=(
            Evidence(
                source=advisory.url,
                retrieved_at=retrieved_at,
                observation=f"OSV.dev lists {advisory.id} as affecting {name} {version}",
            ),
        ),
        excerpt=advisory.summary,
    )


# --- Small helpers --------------------------------------------------------------------------


def search_url(name: str) -> str:
    """OSV's web page listing advisories for a PyPI project."""
    return f"https://osv.dev/list?ecosystem=PyPI&q={quote(name)}"


def _valid_id(value: str) -> bool:
    return 0 < len(value) <= 100 and set(value) <= _ID_CHARS


def _is_this_package(affected: _RawAffected, name: str) -> bool:
    package = affected.package
    if package is None or package.ecosystem != "PyPI":
        return False
    try:
        return normalize_name(package.name) == name
    except ValueError:
        return False


def _short(value: str | None) -> str | None:
    return value[:100] if value else None


def _wrap(text: str | None, source: str, max_chars: int) -> UntrustedContent | None:
    if not text or not text.strip():
        return None
    return UntrustedContent.wrap(text, source=source, max_chars=max_chars)
