"""Shared handling of release files (wheels and sdists) for checks that download them.

``diff_versions`` and ``static_scan`` both download package files, verify them against the
SHA-256 digests PyPI publishes, and report tampered or unsafe archives the same way.
"""

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from depscout_core.http import DownloadedFile
from depscout_core.models import (
    MAX_SOURCE_LENGTH,
    CheckResult,
    CheckStatus,
    Confidence,
    Evidence,
    Finding,
    Severity,
    StrictModel,
)
from depscout_core.registry.metadata import ReleaseFile
from depscout_core.registry.pypi import PyPIClient
from depscout_core.registry.release_cache import ReleaseCopy


class ArtifactInfo(StrictModel):
    """A release file that was downloaded and checked."""

    version: str = Field(max_length=100)
    filename: str = Field(max_length=255)
    package_type: Literal["wheel", "sdist"]
    size: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$", description="Verified against PyPI.")
    url: str = Field(max_length=MAX_SOURCE_LENGTH)


class DigestMismatchError(Exception):
    """The downloaded bytes are not the file PyPI lists."""

    def __init__(self, actual: str) -> None:
        super().__init__(f"downloaded file has SHA-256 {actual}")
        self.actual = actual


def artifact_info(version: str, file: ReleaseFile) -> ArtifactInfo:
    return ArtifactInfo(
        version=version,
        filename=file.filename,
        package_type="wheel" if file.package_type == "bdist_wheel" else "sdist",
        size=file.size,
        sha256=file.sha256,
        url=file.url,
    )


async def download_verified(
    client: PyPIClient, file: ReleaseFile, dest: Path, *, max_bytes: int
) -> DownloadedFile:
    """Download ``file`` to ``dest`` and confirm it matches PyPI's SHA-256.

    Raises ``FetchError`` if the download fails and ``DigestMismatchError`` (after deleting
    the file) if it doesn't match.
    """
    downloaded = await client.download_file(file.url, dest, max_bytes=max_bytes)
    if downloaded.sha256 != file.sha256:
        dest.unlink(missing_ok=True)
        raise DigestMismatchError(downloaded.sha256)
    return downloaded


@asynccontextmanager
async def open_release(
    client: PyPIClient, file: ReleaseFile, workdir: Path, *, max_bytes: int
) -> AsyncIterator[ReleaseCopy]:
    """A verified copy of ``file``, for as long as the ``with`` block runs.

    From the client's release cache if it has one (downloaded once, reused while cached, checked
    against PyPI's SHA-256 each time); otherwise downloaded into ``workdir``, which the caller
    removes. Raises ``FetchError`` or ``DigestMismatchError`` like ``download_verified``.
    """
    cache = client.releases
    if cache is None or file.size > cache.max_bytes:
        dest = workdir / f"{secrets.token_hex(8)}.archive"  # never the package's own filename
        downloaded = await download_verified(client, file, dest, max_bytes=max_bytes)
        yield ReleaseCopy(dest, downloaded.retrieved_at, reused=False)
        return

    async def download(dest: Path) -> datetime:
        return (await download_verified(client, file, dest, max_bytes=max_bytes)).retrieved_at

    async with cache.use(file.sha256, download) as copy:
        yield copy


def digest_mismatch_result[T: BaseModel](
    check: str, name: str, version: str, file: ReleaseFile, actual: str
) -> CheckResult[T]:
    finding = Finding(
        code="artifact.digest_mismatch",
        title=f"The downloaded {file.filename} does not match the file PyPI lists",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        evidence=(
            Evidence(
                source=file.url,
                retrieved_at=datetime.now(UTC),
                observation=f"Expected SHA-256 {file.sha256}, got {actual}",
            ),
        ),
    )
    return CheckResult(
        check=check,
        status=CheckStatus.FAILED,
        reason=f"downloaded file for {name} {version} did not match PyPI's digest",
        findings=(finding,),
    )


def unsafe_archive_result[T: BaseModel](
    check: str, name: str, version: str, file: ReleaseFile, reason: str
) -> CheckResult[T]:
    finding = Finding(
        code="artifact.unsafe_archive",
        title=f"{file.filename} contains entries no normal build tool produces",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        evidence=(
            Evidence(source=file.url, retrieved_at=datetime.now(UTC), observation=reason[:1000]),
        ),
    )
    return CheckResult(
        check=check,
        status=CheckStatus.FAILED,
        reason=f"refused to read {name} {version}: {reason}"[:1000],
        findings=(finding,),
    )
