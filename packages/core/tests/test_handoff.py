"""Handing scans to a scanner through a shared folder (DS-43), with the scanner served in-process.

In the Compose stack the two sides are separate containers, the scanner with no network; here
they share a temporary folder, which is all the handoff relies on.
"""

import asyncio
import json
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from core_testing import Scenario
from test_static_scan import (
    CLEAN,
    CLEAN_SETUP,
    EVIL_CODE,
    fake_guarddog,
    guarddog_report,
    release,
    risk,
    scan,
)

from depscout_core.analysis.guarddog import GuardDogScanner, ScannerError
from depscout_core.analysis.handoff import (
    CLAIMED,
    REQUESTS,
    RESULTS,
    WORK,
    HandoffScanner,
    Scanner,
    _sweep,
    prepare,
    serve_scans,
)
from depscout_core.models import CheckStatus

pytestmark = pytest.mark.anyio


class FakeScanner:
    """Answers each scan with ``answer`` (a report, or an exception to raise)."""

    def __init__(self, answer: dict[str, Any] | Exception, delay: float = 0.0) -> None:
        self.answer = answer
        self.delay = delay
        self.scanned: list[Path] = []

    @property
    def work_root(self) -> Path | None:
        return None

    async def scan(self, directory: Path, workdir: Path) -> dict[str, Any]:
        self.scanned.append(directory)
        await asyncio.sleep(self.delay)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@asynccontextmanager
async def scanner_serving(
    scan_dir: Path, scanner: Scanner, **options: Any
) -> AsyncIterator[asyncio.Task[None]]:
    stop = asyncio.Event()
    task = asyncio.create_task(serve_scans(scan_dir, scanner, stop, poll=0.02, **options))
    try:
        yield task
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)


def handoff(scan_dir: Path, **options: Any) -> HandoffScanner:
    return HandoffScanner(scan_dir, poll=0.02, **options)


def unpacked(scan_dir: Path) -> tuple[Path, Path]:
    prepare(scan_dir)
    source = scan_dir / WORK / "scan-1" / "src"
    home = scan_dir / WORK / "scan-1" / "home"
    source.mkdir(parents=True)
    home.mkdir()
    return source, home


def leftovers(scan_dir: Path) -> list[str]:
    return [
        p.name for folder in (REQUESTS, CLAIMED, RESULTS) for p in (scan_dir / folder).iterdir()
    ]


# --- The handoff itself ---------------------------------------------------------------------


async def test_a_report_comes_back_and_nothing_is_left_behind(tmp_path: Path) -> None:
    fake = FakeScanner({"issues": 0, "results": {}})
    source, home = unpacked(tmp_path)
    async with scanner_serving(tmp_path, fake):
        report = await handoff(tmp_path).scan(source, home)
    assert report == {"issues": 0, "results": {}}
    assert fake.scanned == [source.resolve()]
    assert leftovers(tmp_path) == []


async def test_the_scanners_failure_reason_comes_back(tmp_path: Path) -> None:
    source, home = unpacked(tmp_path)
    fake = FakeScanner(ScannerError("GuardDog did not finish within 120 seconds"))
    async with scanner_serving(tmp_path, fake):
        with pytest.raises(ScannerError, match="did not finish within 120 seconds"):
            await handoff(tmp_path).scan(source, home)


async def test_an_unexpected_scanner_crash_is_reported_without_details(tmp_path: Path) -> None:
    source, home = unpacked(tmp_path)
    async with scanner_serving(tmp_path, FakeScanner(RuntimeError("/secret/path/x.py"))):
        with pytest.raises(ScannerError) as failed:
            await handoff(tmp_path).scan(source, home)
    assert failed.value.reason == "the scanner failed"


async def test_without_a_scanner_the_scan_fails_and_is_withdrawn(tmp_path: Path) -> None:
    source, home = unpacked(tmp_path)
    with pytest.raises(ScannerError, match=r"no scanner took the scan within 0\.3 seconds"):
        await handoff(tmp_path, pickup_timeout=0.3).scan(source, home)
    assert leftovers(tmp_path) == []  # a scanner arriving later finds nothing to do


async def test_a_scanner_that_never_answers_fails_the_scan(tmp_path: Path) -> None:
    source, home = unpacked(tmp_path)
    async with scanner_serving(tmp_path, FakeScanner({}, delay=5)):
        with pytest.raises(ScannerError, match=r"did not answer within 0\.3 seconds"):
            await handoff(tmp_path, result_timeout=0.3).scan(source, home)


async def test_packages_must_be_unpacked_in_the_shared_folder(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with pytest.raises(ScannerError, match="not unpacked in the shared scan folder"):
        await handoff(tmp_path / "scans").scan(elsewhere, elsewhere)


async def test_the_scanner_refuses_folders_outside_the_work_area(tmp_path: Path) -> None:
    prepare(tmp_path)
    (tmp_path / REQUESTS / ("a" * 32 + ".json")).write_text(
        json.dumps({"source": "../../etc", "home": "../.."})
    )
    (tmp_path / REQUESTS / "not-a-scan.json").write_text("{}")  # ignored: not a scan's name
    fake = FakeScanner({})
    async with scanner_serving(tmp_path, fake):
        result = tmp_path / RESULTS / ("a" * 32 + ".json")
        async with asyncio.timeout(5):
            while not result.exists():
                await asyncio.sleep(0.02)
    assert json.loads(result.read_text()) == {"error": "the scan request could not be used"}
    assert fake.scanned == []
    assert (tmp_path / REQUESTS / "not-a-scan.json").exists()


async def test_two_scanners_never_take_the_same_scan(tmp_path: Path) -> None:
    one, two = FakeScanner({"n": 1}, delay=0.05), FakeScanner({"n": 2}, delay=0.05)
    prepare(tmp_path)
    folders = []
    for index in range(6):
        source = tmp_path / WORK / f"scan-{index}"
        source.mkdir()
        folders.append(source)
    async with scanner_serving(tmp_path, one), scanner_serving(tmp_path, two):
        reports = await asyncio.gather(*(handoff(tmp_path).scan(f, f) for f in folders))
    assert len(reports) == 6
    assert len(one.scanned) + len(two.scanned) == 6
    assert not set(one.scanned) & set(two.scanned)


async def test_answers_nobody_collected_are_swept(tmp_path: Path) -> None:
    prepare(tmp_path)
    old, new = tmp_path / RESULTS / "old.json", tmp_path / RESULTS / "new.json"
    old.write_text("{}")
    new.write_text("{}")
    an_hour_ago = time.time() - 3600
    os.utime(old, (an_hour_ago, an_hour_ago))
    _sweep(tmp_path, max_age=600)
    assert not old.exists() and new.exists()


# --- static_scan through the handoff --------------------------------------------------------


async def test_static_scan_works_the_same_through_the_handoff(tmp_path: Path) -> None:
    scan_dir = tmp_path / "scans"
    report = guarddog_report([risk("threat-filesystem-read", "high", "demo/__init__.py:3")])
    guarddog = fake_guarddog(tmp_path, report)
    async with scanner_serving(scan_dir, guarddog):
        result, _ = await scan(Scenario([release("1.0", CLEAN)]), handoff(scan_dir))
    assert result.status is CheckStatus.COMPLETED, result.reason
    assert {f.code for f in result.findings} == {"static.threat_filesystem_read"}
    assert list((scan_dir / WORK).iterdir()) == []  # the unpacked package is removed
    assert leftovers(scan_dir) == []


async def test_static_scan_without_a_scanner_running_is_failed_not_clean(tmp_path: Path) -> None:
    result, _ = await scan(Scenario([release("1.0", CLEAN)]), handoff(tmp_path, pickup_timeout=0.2))
    assert result.status is CheckStatus.FAILED
    assert result.reason == "no scanner took the scan within 0.2 seconds"
    assert result.findings == ()


@pytest.mark.guarddog
async def test_real_guarddog_through_the_handoff(
    tmp_path: Path, real_guarddog: GuardDogScanner
) -> None:
    files = {"setup.py": CLEAN_SETUP["setup.py"], "demo/__init__.py": EVIL_CODE}
    async with scanner_serving(tmp_path, real_guarddog):
        result, _ = await scan(Scenario([release("1.0", files)]), handoff(tmp_path))
    assert result.status is CheckStatus.COMPLETED, result.reason
    assert "static.threat_runtime_obfuscation_base64exec" in {f.code for f in result.findings}
