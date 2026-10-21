"""The ``check_provenance`` check: did this release come through the project's usual process?

Signals, compared between the target release and the releases just before it:
- **Attestations** (PEP 740): PyPI's record, verified at upload, of which CI workflow in which
  repository published a file. Read from PyPI, so GitHub's rate limit is not involved.
- **Git tags** in the project's GitHub repository matching each version.

A release that breaks the project's own habit (earlier releases attested or tagged, this one
not) is flagged. A project that never had provenance is "unverifiable", never "compromised".
"""

import re
from collections.abc import Sequence
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, Field, ValidationError

from depscout_core.checks import failed_check, unexpected_format_check
from depscout_core.github import GitHubClient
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
    normalize_version,
    version_key,
)
from depscout_core.registry.metadata import (
    RawProject,
    VersionInfo,
    document_evidence,
    not_found_result,
    project_urls,
    repository_url,
    upload_order,
    version_info,
    version_not_found_result,
)
from depscout_core.registry.pypi import PyPIClient

CHECK = "check_provenance"
HISTORY_DEPTH = 5
DEVIATION_CODES = frozenset(
    {"provenance.attestation_missing", "provenance.publisher_changed", "provenance.tag_missing"}
)


# --- Inputs and outputs ---------------------------------------------------------------------


class ProvenanceRequest(StrictModel):
    name: PackageName
    version: PackageVersion


class Publisher(StrictModel):
    """Who published a file, according to its PyPI-verified attestation."""

    kind: str = Field(max_length=50)
    repository: str | None = Field(default=None, max_length=200)
    workflow: str | None = Field(default=None, max_length=200)
    environment: str | None = Field(default=None, max_length=200)


class VersionProvenance(StrictModel):
    """Provenance signals for one version. ``None`` means "could not be determined"."""

    version: str = Field(max_length=100)
    uploaded_at: AwareDatetime | None
    attested: bool | None
    publisher: Publisher | None
    tagged: bool | None
    tag: str | None = Field(max_length=200)


class ProvenanceReport(StrictModel):
    name: PackageName
    version: PackageVersion
    target: VersionProvenance
    previous: tuple[VersionProvenance, ...] = Field(
        description=f"Up to {HISTORY_DEPTH} earlier non-yanked releases, oldest first."
    )
    claimed_repository_url: str | None
    tag_repository: str | None = Field(description="GitHub repository whose tags were read.")
    history: Literal["consistent", "deviation", "unverifiable"] = Field(
        description=(
            "deviation: this release breaks the project's own pattern. unverifiable: the "
            "project has no attestations or matching tags to compare against."
        )
    )


# --- PyPI response shapes -------------------------------------------------------------------


class _RawSimpleFile(RawModel):
    filename: str
    provenance: str | None = None


class _RawSimpleIndex(RawModel):
    files: list[_RawSimpleFile]


class _RawBundle(RawModel):
    publisher: dict[str, object]


class _RawProvenance(RawModel):
    attestation_bundles: list[_RawBundle]


# --- The check ------------------------------------------------------------------------------


async def check_provenance(
    pypi: PyPIClient, github: GitHubClient, request: ProvenanceRequest
) -> CheckResult[ProvenanceReport]:
    name, version = request.name, request.version
    evidence: list[Evidence] = []
    problems: list[str] = []  # anything that stopped us looking; makes the check inconclusive

    # 1. Release history.
    try:
        document = await pypi.get_project(name)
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
    evidence.append(document_evidence(document, f"PyPI release history for {name}"))

    position = next(
        (i for i, info in enumerate(history) if version_key(info.version) == version_key(version)),
        None,
    )
    if position is None or not history[position].files:
        return version_not_found_result(CHECK, name, version, evidence[0].source)
    target_info = history[position]
    previous_infos = [v for v in history[:position] if v.files and not v.yanked][-HISTORY_DEPTH:]

    # 2. Which files have attestations (one request for the whole project).
    attested_files: dict[str, str] | None = None
    try:
        index_doc = await pypi.get_simple_index(name)
        index = _RawSimpleIndex.model_validate(index_doc.data)
        attested_files = {f.filename: f.provenance for f in index.files if f.provenance}
        evidence.append(
            document_evidence(
                index_doc, f"PyPI index: {len(attested_files)} of {name}'s files are attested"
            )
        )
    except FetchError as error:
        problems.append(f"PyPI attestation index unavailable: {error.reason}")
    except ValidationError:
        problems.append("PyPI attestation index had an unexpected format")

    # 3. Publishers of the target and of the most recent attested earlier release.
    target_publisher = await _publisher(pypi, target_info, attested_files, evidence, problems)
    previous_attested = [v for v in previous_infos if _is_attested(v, attested_files)]
    previous_publisher = (
        await _publisher(pypi, previous_attested[-1], attested_files, evidence, problems)
        if previous_attested
        else None
    )

    # 4. Tags, from the attested repository if there is one (PyPI verified it), else the
    # repository the author claims.
    claimed = repository_url(project.info, project_urls(project.info, name))
    attested_repo = _github_repo(target_publisher) or _github_repo(previous_publisher)
    tag_repo = attested_repo or _github_repo_from_url(claimed)
    tags: dict[str, str] | None = None
    tags_complete = False
    if tag_repo is not None:
        owner, repo = tag_repo.split("/", 1)
        wanted = {version_key(version)} | {version_key(v.version) for v in previous_infos} - {None}
        try:
            listing = await github.list_tags(
                owner, repo, enough=lambda names: wanted <= set(_tag_versions(names))
            )
            tags = _tag_versions(listing.names)
            tags_complete = listing.complete
            evidence.append(
                Evidence(
                    source=listing.url,
                    retrieved_at=listing.retrieved_at,
                    observation=f"Read {len(listing.names)} tags of {tag_repo}",
                )
            )
        except ValueError:
            tag_repo = None  # not a usable repository name
        except FetchError as error:
            problems.append(f"GitHub tags unavailable: {error.reason}")

    def signals(info: VersionInfo, publisher: Publisher | None = None) -> VersionProvenance:
        key = version_key(info.version)
        tag = tags.get(key) if tags is not None and key is not None else None
        tagged = None if tags is None else (True if tag else (False if tags_complete else None))
        return VersionProvenance(
            version=info.version,
            uploaded_at=info.uploaded_at,
            attested=None if attested_files is None else _is_attested(info, attested_files),
            publisher=publisher,
            tagged=tagged,
            tag=tag,
        )

    target = signals(target_info, target_publisher)
    previous = tuple(
        signals(v, previous_publisher if previous_attested and v is previous_attested[-1] else None)
        for v in previous_infos
    )
    findings = _findings(target, previous, previous_publisher, claimed, attested_repo, evidence)
    report = ProvenanceReport(
        name=name,
        version=version,
        target=target,
        previous=previous,
        claimed_repository_url=claimed,
        tag_repository=f"https://github.com/{tag_repo}" if tag_repo else None,
        history=_history(target, previous, findings),
    )
    return CheckResult(
        check=CHECK,
        status=CheckStatus.INCONCLUSIVE if problems else CheckStatus.COMPLETED,
        reason="; ".join(problems) or None,
        data=report,
        findings=tuple(findings),
        evidence=tuple(evidence),
    )


# --- Deciding -------------------------------------------------------------------------------


def _findings(
    target: VersionProvenance,
    previous: tuple[VersionProvenance, ...],
    previous_publisher: Publisher | None,
    claimed: str | None,
    attested_repo: str | None,
    evidence: list[Evidence],
) -> list[Finding]:
    found: list[Finding] = []
    proof = tuple(evidence)

    def add(code: str, title: str, severity: Severity, confidence: Confidence) -> None:
        found.append(
            Finding(
                code=code, title=title, severity=severity, confidence=confidence, evidence=proof
            )
        )

    known_attested = [p.attested for p in previous if p.attested is not None]
    if target.attested is False and any(known_attested):
        add(
            "provenance.attestation_missing",
            f"{target.version} has no attestation, but earlier releases were attested",
            Severity.HIGH,
            Confidence.HIGH if all(known_attested) else Confidence.MEDIUM,
        )

    if (
        target.publisher
        and previous_publisher
        and _publisher_key(target.publisher) != _publisher_key(previous_publisher)
    ):
        same_repository = (
            _publisher_key(target.publisher)[0] == _publisher_key(previous_publisher)[0]
        )
        add(
            "provenance.publisher_changed",
            (
                f"{target.version} was published by a different workflow in the same repository"
                if same_repository
                else f"{target.version} was published by a different repository than before"
            ),
            Severity.HIGH,
            # Renaming a workflow file is routine (pluggy: main.yml -> deploy.yml); only someone
            # with write access to the repository can do it, so on its own it says little.
            Confidence.LOW if same_repository else Confidence.MEDIUM,
        )

    known_tagged = [p.tagged for p in previous if p.tagged is not None]
    if (
        target.tagged is False
        and sum(known_tagged) >= 2
        and 2 * sum(known_tagged) > len(known_tagged)
    ):
        add(
            "provenance.tag_missing",
            f"{target.version} has no matching Git tag, but earlier releases were tagged",
            Severity.HIGH,
            Confidence.MEDIUM,  # tags are occasionally pushed late or renamed
        )

    claimed_repo = _github_repo_from_url(claimed)
    if claimed_repo and attested_repo and claimed_repo.lower() != attested_repo.lower():
        same_owner = claimed_repo.split("/")[0].lower() == attested_repo.split("/")[0].lower()
        add(
            "provenance.repository_mismatch",
            (
                "The package is published from another repository of the same GitHub owner"
                if same_owner
                else "The repository the package links to is not the one that published it"
            ),
            Severity.MEDIUM,
            # Projects publish from a separate release repository of their own (numpy:
            # numpy/numpy-release), so a mismatch within one owner is weak evidence.
            Confidence.LOW if same_owner else Confidence.MEDIUM,
        )
    return found


def _history(
    target: VersionProvenance, previous: tuple[VersionProvenance, ...], findings: list[Finding]
) -> Literal["consistent", "deviation", "unverifiable"]:
    if any(f.code in DEVIATION_CODES for f in findings):
        return "deviation"
    versions = (target, *previous)
    if not any(v.attested or v.tagged for v in versions):
        return "unverifiable"
    return "consistent"


# --- Helpers --------------------------------------------------------------------------------


async def _publisher(
    pypi: PyPIClient,
    info: VersionInfo,
    attested_files: dict[str, str] | None,
    evidence: list[Evidence],
    problems: list[str],
) -> Publisher | None:
    if attested_files is None:
        return None
    url = next(
        (attested_files[f.filename] for f in info.files if f.filename in attested_files), None
    )
    if url is None:
        return None
    try:
        document = await pypi.get_provenance(url)
        bundles = _RawProvenance.model_validate(document.data).attestation_bundles
    except FetchError as error:
        problems.append(f"attestation for {info.version} unavailable: {error.reason}")
        return None
    except ValidationError:
        problems.append(f"attestation for {info.version} had an unexpected format")
        return None
    if not bundles:
        return None
    raw = bundles[0].publisher
    publisher = Publisher(
        kind=_text(raw.get("kind")) or "unknown",
        repository=_text(raw.get("repository")),
        workflow=_text(raw.get("workflow")),
        environment=_text(raw.get("environment")),
    )
    evidence.append(
        document_evidence(
            document,
            f"Attestation for {info.version}: published by {publisher.kind} "
            f"{publisher.repository or '?'} workflow {publisher.workflow or '?'}",
        )
    )
    return publisher


def _publisher_key(publisher: Publisher) -> tuple[str | None, str | None]:
    # GitHub repository names are case-insensitive (Org/Repo is org/repo); workflow file
    # paths are not.
    repository = publisher.repository.lower() if publisher.repository else None
    return repository, publisher.workflow


def _text(value: object) -> str | None:
    return value[:200] if isinstance(value, str) and value else None


def _is_attested(info: VersionInfo, attested_files: dict[str, str] | None) -> bool:
    return attested_files is not None and any(f.filename in attested_files for f in info.files)


def _github_repo(publisher: Publisher | None) -> str | None:
    if publisher is None or publisher.kind != "GitHub" or not publisher.repository:
        return None
    return publisher.repository if publisher.repository.count("/") == 1 else None


def _github_repo_from_url(url: str | None) -> str | None:
    if url is None:
        return None
    parts = urlsplit(url)
    segments = [s for s in parts.path.split("/") if s]
    if parts.hostname != "github.com" or len(segments) != 2:
        return None
    return f"{segments[0]}/{segments[1]}"


def _normalized(version: str) -> str | None:
    try:
        return normalize_version(version)
    except ValueError:
        return None


# A version at the start of a tag's numeric part, e.g. "1.82.6" in "v1.82.6-stable".
_VERSION_PREFIX = re.compile(r"\d+(?:\.\d+)*(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?", re.I)


def tag_version(tag: str) -> str | None:
    """The version a tag names (``v2.0.5``, ``2.0.5``, ``release-2.0.5`` -> ``2.0.5``)."""
    start = next((i for i, ch in enumerate(tag) if ch.isdigit()), None)
    if start is None:
        return None
    candidate = tag[start:]
    match = _VERSION_PREFIX.match(candidate)
    for text in (candidate, match.group(0) if match else ""):
        if text and (normalized := _normalized(text)):
            return normalized
    return None


def _tag_versions(names: Sequence[str]) -> dict[str, str]:
    """Map each version to the first tag that names it."""
    mapping: dict[str, str] = {}
    for name in names:
        version = tag_version(name)
        key = version_key(version) if version is not None else None
        if key is not None and key not in mapping:
            mapping[key] = name
    return mapping
