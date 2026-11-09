"""The ``static_scan`` check: does the package's code look like malware?

GuardDog (``analysis/guarddog.py``) reads the package's source with 54 rules written for
malicious packages. It reports *risks*: places where a capability (reading files, spawning
programs, making network requests) appears together with a threat indicator (a credential
file path, a known exfiltration domain, decoding and executing hidden code). Each kind of risk
becomes one finding. Capabilities on their own are normal for many packages (``requests`` makes
network requests), so they are only counted, never flagged.

The release's wheel and sdist are downloaded, verified against PyPI's SHA-256 digests and
unpacked with ``depscout_core.archive``'s safe extraction into a private temporary directory,
which is always deleted afterwards. Nothing in them is installed, imported or run.
"""

import asyncio
import errno
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from depscout_core.analysis.guarddog import ScannerError
from depscout_core.analysis.handoff import Scanner
from depscout_core.archive import (
    ArchiveLimits,
    ArchiveTooLargeError,
    InvalidArchiveError,
    UnsafeArchiveError,
    archive_kind,
    extract_archive,
)
from depscout_core.checks import failed_check, unexpected_format_check
from depscout_core.http import FetchError, NotFoundError
from depscout_core.models import (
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
    version_key,
)
from depscout_core.registry.artifacts import (
    ArtifactInfo,
    DigestMismatchError,
    artifact_info,
    digest_mismatch_result,
    open_release,
    unsafe_archive_result,
)
from depscout_core.registry.metadata import (
    RawProject,
    ReleaseFile,
    VersionInfo,
    document_evidence,
    not_found_result,
    upload_order,
    version_info,
    version_not_found_result,
)
from depscout_core.registry.pypi import DEFAULT_MAX_ARTIFACT_BYTES, PyPIClient
from depscout_core.registry.release_cache import ReleaseCopy

CHECK = "static_scan"
MAX_RISKS = 50
EXCERPT_CHARS = 500
_SEVERITY = {
    "low": Severity.LOW,
    "medium": Severity.MEDIUM,
    "high": Severity.HIGH,
    "critical": Severity.CRITICAL,
}
_RANK = list(Severity)
NOT_COUNTED_REASON = (
    "In the sdist but not run at build time (e.g. tests or docs); pip installs the release's "
    "wheel, so this file never reaches the user's machine"
)

# GuardDog rules specific enough that legitimate packages rarely trigger them: hiding code,
# fetching and running programs, or networking from setup.py. They get medium confidence.
# All other rules are broad (reading files, deleting files, lists of "suspicious" domains,
# unusual unicode, dynamic loading) and matched legitimate features in popular packages
# (flask, pyyaml, idna, ...), so they get low confidence.
SPECIFIC_RULES = frozenset(
    {
        "threat-runtime-obfuscation-base64exec",
        "threat-runtime-obfuscation-chr",
        "threat-runtime-obfuscation-hidden-code",
        "threat-runtime-obfuscation-steganography",
        "threat-network-reverse-shell",
        "threat-process-download-exec",
        "threat-setup-network-in-install",
        "threat-setup-suspicious-imports",
        "threat-setup-import-aliasing",
        "threat-network-exfil-messenger",
        "threat-process-cryptomining",
        "threat-network-dns-exfil",
    }
)


# --- Inputs and outputs ---------------------------------------------------------------------


class ScanRequest(StrictModel):
    name: PackageName
    version: PackageVersion


class ScanRisk(StrictModel):
    """One place where GuardDog found a capability together with a threat indicator."""

    rule: str = Field(max_length=100, description="GuardDog threat rule that matched.")
    risk: str = Field(max_length=100, description="GuardDog's risk category.")
    severity: Severity
    tactics: tuple[str, ...] = Field(description="MITRE ATT&CK tactics GuardDog associates.")
    artifact: str = Field(max_length=255)
    file: str = Field(max_length=300)
    line: int | None
    code: UntrustedContent
    counted: bool = Field(
        description=(
            "False for files in the sdist that are neither installed nor run at build time "
            "(tests, docs) when the release also has a wheel; such risks raise no finding."
        )
    )
    not_counted_reason: str | None = Field(
        default=None,
        max_length=200,
        description="Why the risk raised no finding (None if counted).",
    )


class ScanReport(StrictModel):
    name: PackageName
    version: PackageVersion
    artifacts: tuple[ArtifactInfo, ...] = Field(description="The files that were scanned.")
    risk_label: str = Field(max_length=50, description="GuardDog's overall label (worst file).")
    risk_score: float = Field(ge=0, description="GuardDog's 0-10 risk score (worst file).")
    risks: tuple[ScanRisk, ...] = Field(description=f"Up to {MAX_RISKS} risks, worst first.")
    risks_truncated: bool
    capabilities: dict[str, int] = Field(
        description="Capability rules that matched, with counts. Normal on their own."
    )


# --- GuardDog's report shape ----------------------------------------------------------------


class _RawRisk(RawModel):
    name: str = ""
    severity: str = "medium"
    mitre_tactics: list[str] = Field(default_factory=list)
    threat_rule: str
    threat_description: str = ""
    threat_location: str = ""
    threat_code: str = ""
    file_path: str = ""


class _RawRiskScore(RawModel):
    score: float = 0.0
    label: str = ""


class _RawReport(RawModel):
    results: dict[str, Any] = Field(default_factory=dict)
    errors: dict[str, Any] = Field(default_factory=dict)
    risks: list[_RawRisk] = Field(default_factory=list)
    risk_score: _RawRiskScore = Field(default_factory=_RawRiskScore)


# --- The check ------------------------------------------------------------------------------


def _which_copy(copy: ReleaseCopy, filename: str) -> str:
    if not copy.reused:
        return filename
    return f"a copy of {filename} downloaded at {copy.retrieved_at:%Y-%m-%d %H:%M UTC}"


async def static_scan(
    client: PyPIClient,
    scanner: Scanner | None,
    request: ScanRequest,
    *,
    limits: ArchiveLimits | None = None,
    max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> CheckResult[ScanReport]:
    name, version = request.name, request.version
    if scanner is None:
        return CheckResult(
            check=CHECK,
            status=CheckStatus.SKIPPED,
            reason="GuardDog is not installed (see tools/scanners; set DEPSCOUT_GUARDDOG)",
        )
    try:
        document = await client.get_project(name)
        project = RawProject.model_validate(document.data)
        history = sorted(
            (version_info(v, files, name) for v, files in project.releases.items()),
            key=upload_order,
        )
    except NotFoundError as error:
        return not_found_result(CHECK, name, error)
    except FetchError as error:
        return failed_check(CHECK, error)
    except ValidationError:
        return unexpected_format_check(CHECK, "PyPI")
    wanted = version_key(version)
    release = next((v for v in history if v.files and version_key(v.version) == wanted), None)
    if release is None:
        return version_not_found_result(CHECK, name, version, document.url)

    files = choose_files(release)
    too_big = [f for f in files if f.size > max_artifact_bytes]
    files = [f for f in files if f.size <= max_artifact_bytes]
    problems = [
        f"{f.filename} is over the {max_artifact_bytes}-byte download limit" for f in too_big
    ]
    if not files:
        return CheckResult(
            check=CHECK, status=CheckStatus.INCONCLUSIVE, reason="; ".join(problems)[:1000]
        )

    evidence = [document_evidence(document, f"PyPI release list for {name}")]
    scanned: list[tuple[ArtifactInfo, _RawReport]] = []
    # Unpacked where the scanner can read it: anywhere for GuardDog run here, or the shared
    # scan folder when scans are handed to a scanner with no network (DS-43).
    with tempfile.TemporaryDirectory(prefix="depscout-scan-", dir=scanner.work_root) as workdir:
        for index, file in enumerate(files):
            base = Path(workdir) / f"artifact{index}"
            (base / "home").mkdir(parents=True)
            (base / "src").mkdir()
            try:
                # From the release cache if there is one (DS-44); unpacked into the scan folder.
                async with open_release(client, file, base, max_bytes=max_artifact_bytes) as copy:
                    await asyncio.to_thread(
                        extract_archive, copy.path, archive_kind(file.filename), base / "src",
                        limits=limits,
                    )  # fmt: skip
                raw = await scanner.scan(base / "src", base / "home")
            except FetchError as error:
                return failed_check(CHECK, error)
            except DigestMismatchError as error:
                return digest_mismatch_result(CHECK, name, version, file, error.actual)
            except UnsafeArchiveError as error:
                return unsafe_archive_result(CHECK, name, version, file, error.reason)
            except ArchiveTooLargeError as error:
                problems.append(f"{file.filename}: {error.reason}")
                continue
            except InvalidArchiveError as error:
                return CheckResult(
                    check=CHECK,
                    status=CheckStatus.FAILED,
                    reason=f"{file.filename}: {error.reason}",
                )
            except ScannerError as error:
                return CheckResult(check=CHECK, status=CheckStatus.FAILED, reason=error.reason)
            except OSError as error:
                if error.errno != errno.ENOSPC:
                    raise
                return CheckResult(
                    check=CHECK,
                    status=CheckStatus.FAILED,
                    reason=f"{file.filename}: not enough temporary space to unpack and scan it",
                )
            try:
                report = _RawReport.model_validate(raw)
            except ValidationError:
                return CheckResult(
                    check=CHECK,
                    status=CheckStatus.FAILED,
                    reason="GuardDog's report had an unexpected format",
                )
            if report.errors:
                problems.append(
                    f"GuardDog reported errors for {file.filename}: {_keys(report.errors)}"
                )
            info = artifact_info(release.version, file)
            evidence.append(
                Evidence(
                    source=file.url,
                    retrieved_at=copy.retrieved_at,
                    observation=(
                        f"Scanned {_which_copy(copy, file.filename)} (SHA-256 matches PyPI) "
                        f"with GuardDog: {len(report.risks)} risks, "
                        f"label {report.risk_score.label or 'none'}"
                    ),
                )
            )
            scanned.append((info, report))

    if not scanned:
        return CheckResult(
            check=CHECK, status=CheckStatus.INCONCLUSIVE, reason="; ".join(problems)[:1000]
        )
    data, findings = summarize(name, version, scanned)
    return CheckResult(
        check=CHECK,
        status=CheckStatus.INCONCLUSIVE if problems else CheckStatus.COMPLETED,
        reason="; ".join(problems)[:1000] or None,
        data=data,
        findings=tuple(findings),
        evidence=tuple(evidence),
    )


def choose_files(release: VersionInfo) -> list[ReleaseFile]:
    """Scan the sdist (where install-time code lives) and one wheel (what gets installed),
    preferring a pure-Python wheel."""
    wheels = sorted(
        (f for f in release.files if f.package_type == "bdist_wheel"),
        key=lambda f: (not f.filename.endswith("-none-any.whl"), f.filename),
    )
    sdists = sorted(
        (f for f in release.files if f.package_type == "sdist"),
        key=lambda f: (not f.filename.endswith(".tar.gz"), f.filename),
    )
    return [*wheels[:1], *sdists[:1]]


# --- Turning GuardDog's report into findings ------------------------------------------------


def summarize(
    name: str, version: str, scanned: list[tuple[ArtifactInfo, _RawReport]]
) -> tuple[ScanReport, list[Finding]]:
    risks: list[ScanRisk] = []
    capabilities: Counter[str] = Counter()
    has_wheel = any(info.package_type == "wheel" for info, _ in scanned)
    for info, report in scanned:
        for raw in report.risks:
            file, line = _location(raw.threat_location, raw.file_path)
            risks.append(
                ScanRisk(
                    rule=_text(raw.threat_rule, 100),
                    risk=_text(raw.name, 100),
                    severity=_SEVERITY.get(raw.severity.lower(), Severity.MEDIUM),
                    tactics=tuple(_text(t, 50) for t in raw.mitre_tactics[:5]),
                    artifact=info.filename,
                    file=file,
                    line=line,
                    code=UntrustedContent.wrap(
                        raw.threat_code or "(no code shown)",
                        source=f"{info.filename}: {file}",
                        max_chars=EXCERPT_CHARS,
                    ),
                    counted=(counted := _counted(info, file, has_wheel)),
                    not_counted_reason=None if counted else NOT_COUNTED_REASON,
                )
            )
        for rule, hits in report.results.items():
            if rule.startswith("capability-") and isinstance(hits, list) and hits:
                capabilities[_text(rule, 100)] += len(hits)
    risks.sort(key=lambda r: (not r.counted, -_RANK.index(r.severity), r.rule, r.file, r.line or 0))
    worst = max((report.risk_score for _, report in scanned), key=lambda s: s.score)
    data = ScanReport(
        name=name,
        version=version,
        artifacts=tuple(info for info, _ in scanned),
        risk_label=_text(worst.label or "none", 50),
        risk_score=max(0.0, worst.score),
        risks=tuple(risks[:MAX_RISKS]),
        risks_truncated=len(risks) > MAX_RISKS,
        capabilities=dict(sorted(capabilities.items())),
    )
    return data, _findings(version, scanned, risks)


def _findings(
    version: str, scanned: list[tuple[ArtifactInfo, _RawReport]], risks: list[ScanRisk]
) -> list[Finding]:
    descriptions = {
        raw.threat_rule: raw.threat_description for _, report in scanned for raw in report.risks
    }
    findings: list[Finding] = []
    by_rule: dict[str, list[ScanRisk]] = {}
    for risk in risks:
        if risk.counted:
            by_rule.setdefault(risk.rule, []).append(risk)
    for rule, group in by_rule.items():
        worst = max(group, key=lambda r: _RANK.index(r.severity))
        places = len(group)
        description = _text(descriptions.get(rule) or rule, 120)
        where = f"{worst.file}:{worst.line}" if worst.line else worst.file
        findings.append(
            Finding(
                code=finding_code(rule),
                title=(f"{description} ({places} place{'s' if places != 1 else ''}, e.g. {where})")[
                    :200
                ],
                severity=worst.severity,
                confidence=Confidence.MEDIUM if rule in SPECIFIC_RULES else Confidence.LOW,
                evidence=(
                    Evidence(
                        source=next(
                            info.url for info, _ in scanned if info.filename == worst.artifact
                        ),
                        retrieved_at=datetime.now(UTC),
                        observation=f"GuardDog rule {rule} matched in {worst.artifact}: {where}"[
                            :1000
                        ],
                    ),
                ),
                excerpt=worst.code,
            )
        )
    return findings


def finding_code(rule: str) -> str:
    """The finding code for a GuardDog rule, e.g. ``static.threat_filesystem_read``."""
    return "static." + "".join(ch if ch.isalnum() else "_" for ch in rule.lower())


# --- Small helpers --------------------------------------------------------------------------


def _counted(info: ArtifactInfo, file: str, has_wheel: bool) -> bool:
    """Does code in this file reach the user's machine?

    Everything in a wheel is installed. When a release has a wheel, the sdist adds only its
    build-time code: files at the top of the archive such as ``setup.py``. Its tests and docs
    are never installed or run. A release with only an sdist is built from it entirely.
    """
    if info.package_type == "wheel" or not has_wheel:
        return True
    # GuardDog reports sdist paths with the archive's top folder: "pkg-1.0/setup.py".
    return len(file.split("/")) <= 2


def _location(location: str, file_path: str) -> tuple[str, int | None]:
    path, _, line = location.rpartition(":")
    if path and line.isdigit():
        return _text(path, 300), int(line)
    return _text(file_path or location or "?", 300), None


def _text(value: str, limit: int) -> str:
    # GuardDog output can quote package-controlled text (paths); drop hidden characters.
    cleaned = UntrustedContent.wrap(value, source="guarddog", max_chars=limit).text
    return cleaned or "?"


def _keys(errors: dict[str, Any]) -> str:
    return ", ".join(sorted(_text(str(key), 60) for key in errors))[:300]
