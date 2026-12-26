"""The ``get_package_metadata`` and ``list_versions`` checks.

Both read PyPI's project JSON. Anything a package author wrote (summary, README, author
names, licence text, URL labels, yank reasons) is returned as ``UntrustedContent``.
"""

from datetime import UTC, datetime
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from depscout_core.checks import failed_check, unexpected_format_check
from depscout_core.http import FetchError, NotFoundError
from depscout_core.models import (
    MAX_SOURCE_LENGTH,
    CheckResult,
    CheckStatus,
    Confidence,
    Evidence,
    Finding,
    PackageName,
    RawModel,
    Severity,
    StrictModel,
    UntrustedContent,
    version_key,
)
from depscout_core.registry.pypi import PyPIClient, PyPIDocument

CHECK_METADATA = "get_package_metadata"
CHECK_VERSIONS = "list_versions"

README_CHARS = 2000
SHORT_TEXT_CHARS = 300
URL_LABEL_CHARS = 100

# Code-hosting sites whose URLs we can turn into a canonical repository address.
CODE_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org", "codeberg.org"})
# project_urls labels that usually point at the source code, checked first.
SOURCE_LABELS = frozenset({"source", "sourcecode", "repository", "code", "github", "gitlab"})


# --- Inputs and outputs ---------------------------------------------------------------------


class MetadataRequest(StrictModel):
    name: PackageName


class ProjectUrl(StrictModel):
    label: UntrustedContent
    url: str = Field(max_length=MAX_SOURCE_LENGTH)


class PackageMetadata(StrictModel):
    """Project-level facts from PyPI. PyPI no longer publishes download counts."""

    name: PackageName
    latest_version: str = Field(max_length=100)
    release_count: int = Field(ge=0)
    summary: UntrustedContent | None
    description: UntrustedContent | None
    author: UntrustedContent | None
    maintainer: UntrustedContent | None
    license: UntrustedContent | None
    project_urls: tuple[ProjectUrl, ...]
    claimed_repository_url: str | None = Field(
        description=(
            "Source repository the author points to. A claim, not proof: anyone can link "
            "any repository, so provenance checks must verify it."
        ),
        max_length=MAX_SOURCE_LENGTH,
    )


class VersionsRequest(StrictModel):
    name: PackageName
    limit: int = Field(default=20, ge=1, le=200)


class ReleaseFile(StrictModel):
    filename: str = Field(max_length=255)
    package_type: str = Field(max_length=50)
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    uploaded_at: AwareDatetime
    url: str = Field(max_length=MAX_SOURCE_LENGTH)
    yanked: bool


class VersionInfo(StrictModel):
    version: str = Field(max_length=100)
    uploaded_at: AwareDatetime | None = Field(
        description="Earliest upload time of the version's files; None if it has no files."
    )
    yanked: bool
    yanked_reason: UntrustedContent | None
    files: tuple[ReleaseFile, ...]


class VersionList(StrictModel):
    name: PackageName
    total_versions: int = Field(ge=0)
    versions: tuple[VersionInfo, ...] = Field(
        description="The most recent versions, oldest first. Versions without files sort first."
    )
    truncated: bool = Field(description="True if older versions were left out by the limit.")


# --- PyPI's response shape (only the fields we use; anything else is ignored) ----------------


class RawFile(RawModel):
    filename: str
    packagetype: str
    size: int
    digests: dict[str, str]
    upload_time_iso_8601: AwareDatetime
    url: str
    yanked: bool = False
    yanked_reason: str | None = None


class RawInfo(RawModel):
    name: str
    version: str
    summary: str | None = None
    description: str | None = None
    author: str | None = None
    author_email: str | None = None
    maintainer: str | None = None
    maintainer_email: str | None = None
    license: str | None = None
    license_expression: str | None = None
    home_page: str | None = None
    project_urls: dict[str, str] | None = None


class RawProject(RawModel):
    info: RawInfo
    releases: dict[str, list[RawFile]] = Field(default_factory=dict)


# --- Checks ---------------------------------------------------------------------------------


async def get_package_metadata(
    client: PyPIClient, request: MetadataRequest
) -> CheckResult[PackageMetadata]:
    """Who publishes a package, what it says it is, and where its source supposedly lives."""
    try:
        document = await client.get_project(request.name)
        project = RawProject.model_validate(document.data)
    except NotFoundError as error:
        return not_found_result(CHECK_METADATA, request.name, error)
    except FetchError as error:
        return failed_check(CHECK_METADATA, error)
    except ValidationError:
        return unexpected_format_check(CHECK_METADATA, "PyPI")

    info = project.info
    urls = project_urls(info, request.name)
    metadata = PackageMetadata(
        name=request.name,
        latest_version=info.version[:100],
        release_count=len(project.releases),
        summary=_wrap(info.summary, f"summary of {request.name}", SHORT_TEXT_CHARS),
        description=_wrap(info.description, f"README of {request.name}", README_CHARS),
        author=_wrap(_person(info.author, info.author_email), "author field", SHORT_TEXT_CHARS),
        maintainer=_wrap(
            _person(info.maintainer, info.maintainer_email), "maintainer field", SHORT_TEXT_CHARS
        ),
        license=_wrap(info.license_expression or info.license, "licence field", SHORT_TEXT_CHARS),
        project_urls=urls,
        claimed_repository_url=repository_url(info, urls),
    )
    evidence = document_evidence(
        document, f"PyPI project data for {request.name}: {metadata.release_count} releases"
    )
    return CheckResult(
        check=CHECK_METADATA, status=CheckStatus.COMPLETED, data=metadata, evidence=(evidence,)
    )


async def list_versions(client: PyPIClient, request: VersionsRequest) -> CheckResult[VersionList]:
    """Release history: when each version was uploaded, its files and digests, and yanks."""
    try:
        document = await client.get_project(request.name)
        project = RawProject.model_validate(document.data)
        versions = sorted(
            (
                version_info(version, files, request.name)
                for version, files in project.releases.items()
            ),
            key=upload_order,
        )
    except NotFoundError as error:
        return not_found_result(CHECK_VERSIONS, request.name, error)
    except FetchError as error:
        return failed_check(CHECK_VERSIONS, error)
    except ValidationError:
        return unexpected_format_check(CHECK_VERSIONS, "PyPI")

    kept = versions[-request.limit :]
    data = VersionList(
        name=request.name,
        total_versions=len(versions),
        versions=tuple(kept),
        truncated=len(kept) < len(versions),
    )
    evidence = document_evidence(
        document, f"PyPI release history for {request.name}: {len(versions)} versions"
    )
    return CheckResult(
        check=CHECK_VERSIONS, status=CheckStatus.COMPLETED, data=data, evidence=(evidence,)
    )


# --- Helpers --------------------------------------------------------------------------------


def not_found_result[T: BaseModel](check: str, name: str, error: NotFoundError) -> CheckResult[T]:
    """A package that does not exist is a real answer, and a warning sign.

    Code (often AI-generated) that depends on a non-existent name invites an attacker to
    register it ("slopsquatting"), so this completes with a high-severity finding.
    """
    finding = Finding(
        code="registry.not_found",
        title=f"No package named {name!r} exists on PyPI",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        evidence=(
            Evidence(
                source=error.url,
                retrieved_at=datetime.now(UTC),
                observation=f"PyPI answered: {error.reason}",
            ),
        ),
    )
    return CheckResult(check=check, status=CheckStatus.COMPLETED, findings=(finding,))


def missing_release_reason(name: str, version: str) -> str:
    return f"{name} has no release {version} on PyPI"[:200]


async def release_missing(pypi: PyPIClient, name: str, version: str) -> str | None:
    """Why ``name`` has no release ``version`` with files on PyPI, or None if it has one, or if
    the project itself is missing or couldn't be read (the checks then say so themselves).

    From the full project document (cached by the client), not the version list, which keeps only
    recent releases. ``3.2`` and ``3.2.0`` are the same release (DS-71, DS-66).
    """
    try:
        document = await pypi.get_project(name)
        project = RawProject.model_validate(document.data)
    except (FetchError, ValidationError):
        return None
    released = {version_key(v) for v, files in project.releases.items() if files}
    return None if version_key(version) in released else missing_release_reason(name, version)


def version_not_found_result[T: BaseModel](
    check: str, name: str, version: str, source: str
) -> CheckResult[T]:
    """The package exists but this version does not (or has no files): a real answer."""
    finding = Finding(
        code="registry.version_not_found",
        title=f"{name} has no release {version} with files on PyPI",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        evidence=(
            Evidence(
                source=source,
                retrieved_at=datetime.now(UTC),
                observation=f"Version {version} is not in PyPI's release list for {name}",
            ),
        ),
    )
    return CheckResult(check=check, status=CheckStatus.COMPLETED, findings=(finding,))


def document_evidence(document: PyPIDocument, observation: str) -> Evidence:
    return Evidence(
        source=document.url, retrieved_at=document.retrieved_at, observation=observation
    )


def _wrap(text: str | None, source: str, max_chars: int) -> UntrustedContent | None:
    if text is None or not text.strip():
        return None
    return UntrustedContent.wrap(text, source=source, max_chars=max_chars)


def _person(name: str | None, email: str | None) -> str | None:
    parts = [part.strip() for part in (name, email and f"<{email}>") if part and part.strip()]
    return " ".join(parts) or None


def _is_web_url(url: str) -> bool:
    if len(url) > MAX_SOURCE_LENGTH:
        return False
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def project_urls(info: RawInfo, name: str) -> tuple[ProjectUrl, ...]:
    """Author-supplied links. Non-web URLs (javascript:, file:, ...) are dropped."""
    urls = [
        ProjectUrl(
            label=UntrustedContent.wrap(
                label, source=f"project URL label of {name}", max_chars=URL_LABEL_CHARS
            ),
            url=url.strip(),
        )
        for label, url in (info.project_urls or {}).items()
        if _is_web_url(url.strip())
    ]
    if info.home_page and _is_web_url(info.home_page.strip()):
        home = info.home_page.strip()
        if all(existing.url != home for existing in urls):
            urls.append(
                ProjectUrl(
                    label=UntrustedContent.wrap("Homepage", source="PyPI home_page field"), url=home
                )
            )
    return tuple(urls)


def repository_url(info: RawInfo, urls: tuple[ProjectUrl, ...]) -> str | None:
    """The canonical repository address the author claims, e.g. https://github.com/psf/requests."""

    def label_key(project_url: ProjectUrl) -> str:
        return "".join(ch for ch in project_url.label.text.lower() if ch.isalnum())

    ordered = sorted(urls, key=lambda u: label_key(u) not in SOURCE_LABELS)
    for project_url in ordered:
        canonical = _canonical_repository(project_url.url)
        if canonical is not None:
            return canonical
    return None


def _canonical_repository(url: str) -> str | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host not in CODE_HOSTS:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 2:
        return None
    owner, repo = segments[0], segments[1].removesuffix(".git")
    if not owner or not repo:
        return None
    return f"https://{host}/{owner}/{repo}"


def version_info(version: str, files: list[RawFile], name: str) -> VersionInfo:
    release_files = tuple(
        ReleaseFile(
            filename=f.filename,
            package_type=f.packagetype,
            size=f.size,
            sha256=f.digests.get("sha256", ""),
            uploaded_at=f.upload_time_iso_8601,
            url=f.url,
            yanked=f.yanked,
        )
        for f in files
    )
    yanked = bool(files) and all(f.yanked for f in files)
    reason = next((f.yanked_reason for f in files if f.yanked_reason), None) if yanked else None
    return VersionInfo(
        version=version[:100],
        uploaded_at=min((f.uploaded_at for f in release_files), default=None),
        yanked=yanked,
        yanked_reason=_wrap(reason, f"yank reason for {name} {version[:100]}", SHORT_TEXT_CHARS),
        files=release_files,
    )


def upload_order(version: VersionInfo) -> tuple[bool, datetime]:
    # Versions with no files have no upload time; treat them as oldest.
    return (
        version.uploaded_at is not None,
        version.uploaded_at or datetime.min.replace(tzinfo=UTC),
    )
