"""The release-file cache (DS-44): one download per file, verified on every reuse, bounded."""

import asyncio
import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from core_testing import FakeSleep, RoutedServer
from test_assess import CODE, POPULAR, release, scenario
from test_static_scan import fake_guarddog, guarddog_report

from depscout_core.assessment.assess import (
    AssessRequest,
    Checkers,
    assess_package,
    release_cache,
)
from depscout_core.github import GitHubClient
from depscout_core.models import CheckStatus, Outcome
from depscout_core.registry.pypi import PyPIClient
from depscout_core.registry.release_cache import ReleaseCache, parse_size
from depscout_core.vuln.osv import OsvClient

pytestmark = pytest.mark.anyio

FILES_HOST = "files.pythonhosted.org"
WHEN = datetime(2026, 11, 9, 12, 30, tzinfo=UTC)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Downloads:
    """A stand-in for the verified download: writes ``data`` and counts calls."""

    def __init__(self, data: bytes, delay: float = 0.0) -> None:
        self.data = data
        self.delay = delay
        self.calls = 0

    async def __call__(self, dest: Path) -> datetime:
        self.calls += 1
        await asyncio.sleep(self.delay)
        dest.write_bytes(self.data)
        return WHEN


# --- The cache ------------------------------------------------------------------------------


async def test_a_file_is_downloaded_once_and_then_reused(tmp_path: Path) -> None:
    cache = ReleaseCache(tmp_path, 10 * 1024 * 1024)
    data = b"wheel bytes"
    downloads = Downloads(data)
    async with cache.use(digest(data), downloads) as first:
        assert not first.reused and first.path.read_bytes() == data
    async with cache.use(digest(data), downloads) as second:
        assert second.reused and second.retrieved_at == WHEN  # the original download's time
    assert downloads.calls == 1
    assert first.observation("x.whl") == "Downloaded x.whl; SHA-256 matches PyPI"
    assert second.observation("x.whl") == (
        "Reused a copy of x.whl downloaded at 2026-11-09 12:30 UTC; SHA-256 matches PyPI"
    )


async def test_a_corrupted_copy_is_thrown_away_and_downloaded_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cache = ReleaseCache(tmp_path, 10 * 1024 * 1024)
    data = b"the real file"
    downloads = Downloads(data)
    async with cache.use(digest(data), downloads) as copy:
        path = copy.path
    path.write_bytes(b"tampered with on disk")
    async with cache.use(digest(data), downloads) as again:
        assert not again.reused and again.path.read_bytes() == data
    assert downloads.calls == 2
    assert "failed verification; downloading again" in caplog.text


async def test_jobs_asking_at_once_share_one_download(tmp_path: Path) -> None:
    cache = ReleaseCache(tmp_path, 10 * 1024 * 1024)
    data = b"popular"
    downloads = Downloads(data, delay=0.05)

    async def use() -> bool:
        async with cache.use(digest(data), downloads) as copy:
            return copy.reused

    reused = await asyncio.gather(*(use() for _ in range(5)))
    assert downloads.calls == 1
    assert sorted(reused) == [False, True, True, True, True]


async def test_the_least_recently_used_files_go_first_never_one_in_use(tmp_path: Path) -> None:
    cache = ReleaseCache(tmp_path, 2500)
    files = [bytes([n]) * 1000 for n in range(3)]
    for data in files[:2]:
        async with cache.use(digest(data), Downloads(data)):
            pass
    os.utime(tmp_path / f"{digest(files[0])}.archive", (1, 1))  # the oldest
    async with cache.use(digest(files[2]), Downloads(files[2])):
        # Over the cap: the oldest file goes, not the one in use.
        pass
    kept = {path.name.removesuffix(".archive") for path in tmp_path.glob("*.archive")}
    assert kept == {digest(files[1]), digest(files[2])}
    assert not (tmp_path / f"{digest(files[0])}.json").exists()


async def test_a_failed_download_leaves_nothing_behind(tmp_path: Path) -> None:
    cache = ReleaseCache(tmp_path, 10 * 1024 * 1024)

    async def failing(dest: Path) -> datetime:
        dest.write_bytes(b"half a fi")
        raise ConnectionError("dropped")

    with pytest.raises(ConnectionError):
        async with cache.use("a" * 64, failing):
            pass
    assert list(tmp_path.iterdir()) == []


def test_sizes_and_settings() -> None:
    assert parse_size("2g") == 2 * 1024**3
    assert parse_size("500m") == 500 * 1024**2
    assert parse_size(" 1048576 ") == 1024**2
    with pytest.raises(ValueError, match="DEPSCOUT_RELEASE_CACHE_SIZE"):
        parse_size("lots")
    with pytest.raises(ValueError, match="at least 1m"):
        parse_size("10k")


def test_without_a_cache_folder_a_temporary_one_is_removed_at_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEPSCOUT_RELEASE_CACHE", raising=False)
    monkeypatch.delenv("DEPSCOUT_RELEASE_CACHE_SIZE", raising=False)
    with release_cache() as cache:
        folder = cache.root
        assert folder.is_dir() and cache.max_bytes == 500 * 1024**2
    assert not folder.exists()


def test_a_configured_folder_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEPSCOUT_RELEASE_CACHE", str(tmp_path / "releases"))
    monkeypatch.setenv("DEPSCOUT_RELEASE_CACHE_SIZE", "1g")
    with release_cache() as cache:
        assert cache.max_bytes == 1024**3
    assert (tmp_path / "releases").is_dir()


# --- In an assessment -----------------------------------------------------------------------


async def run_assessments(tmp_path: Path, cache: ReleaseCache | None, times: int) -> RoutedServer:
    files = {**CODE, "demo/util.py": b"X = 1\n"}
    server = RoutedServer(scenario(release("1.0", CODE), release("1.1", files)).routes())
    tmp_path.mkdir(parents=True, exist_ok=True)
    scanner = fake_guarddog(tmp_path, guarddog_report([]))
    async with server.fetcher(FakeSleep()) as fetcher:
        checkers = Checkers(
            pypi=PyPIClient(fetcher, releases=cache),
            github=GitHubClient(fetcher),
            osv=OsvClient(fetcher),
            scanner=scanner,
            popular=POPULAR,
        )
        for _ in range(times):
            report = await assess_package(checkers, AssessRequest(name="demo"))
            assert report.outcome.outcome is Outcome.NO_BLOCKING_FINDINGS
            assert all(r.status is CheckStatus.COMPLETED for r in report.checks.all())
    return server


async def test_the_diff_and_the_scan_share_one_download(tmp_path: Path) -> None:
    without = await run_assessments(tmp_path / "a", None, 1)
    cache = ReleaseCache(tmp_path / "cache", 100 * 1024 * 1024)
    with_cache = await run_assessments(tmp_path / "b", cache, 1)
    # The diff takes 1.0 and 1.1; the scan takes 1.1's wheel and sdist. 1.1's wheel is shared.
    assert without.hits(FILES_HOST) == 4
    assert with_cache.hits(FILES_HOST) == 3


async def test_a_repeated_assessment_downloads_nothing(tmp_path: Path) -> None:
    cache = ReleaseCache(tmp_path / "cache", 100 * 1024 * 1024)
    server = await run_assessments(tmp_path, cache, 3)
    assert server.hits(FILES_HOST) == 3  # all from the first assessment
