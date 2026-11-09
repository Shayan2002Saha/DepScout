"""The depscout-scanner program: what it needs to start, a scan through it, and stopping."""

import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from test_static_scan import fake_guarddog, guarddog_report

from depscout_core.analysis.handoff import WORK, HandoffScanner

# The scanner reads hostile packages: it carries no MCP server, web server, queue or LLM code.
FORBIDDEN = {"fastmcp", "mcp", "starlette", "uvicorn", "arq", "redis", "litellm", "langchain"}


def environment(**extra: str) -> dict[str, str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("DEPSCOUT_")}
    return {**clean, **extra}


def start(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "depscout_scanner"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_it_refuses_to_start_without_a_scan_folder() -> None:
    done = start(environment())
    assert done.returncode == 2
    assert "DEPSCOUT_SCAN_DIR" in done.stderr


def test_it_refuses_to_start_without_guarddog(tmp_path: Path) -> None:
    done = start(environment(DEPSCOUT_SCAN_DIR=str(tmp_path), DEPSCOUT_GUARDDOG="/missing"))
    assert done.returncode == 2
    assert "GuardDog not found" in done.stderr


def test_a_bad_concurrency_is_refused(tmp_path: Path) -> None:
    guarddog = fake_guarddog(tmp_path, guarddog_report([]))
    done = start(
        environment(
            DEPSCOUT_SCAN_DIR=str(tmp_path / "scans"),
            DEPSCOUT_GUARDDOG=str(guarddog.executable),
            DEPSCOUT_SCANNER_CONCURRENCY="0",
        )
    )
    assert done.returncode == 2
    assert "DEPSCOUT_SCANNER_CONCURRENCY must be at least 1" in done.stderr


def test_the_scanner_never_loads_network_service_code() -> None:
    probe = (
        "import sys, depscout_scanner.__main__; "
        f"print(sorted(m for m in sys.modules if m.split('.')[0] in {sorted(FORBIDDEN)!r}))"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=60
    )
    assert done.stdout.strip() == "[]"


@pytest.mark.anyio
async def test_it_answers_a_scan_and_stops_on_sigterm(tmp_path: Path) -> None:
    scan_dir = tmp_path / "scans"
    guarddog = fake_guarddog(tmp_path, guarddog_report([]))
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "depscout_scanner",
        env=environment(
            DEPSCOUT_SCAN_DIR=str(scan_dir), DEPSCOUT_GUARDDOG=str(guarddog.executable)
        ),
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        handoff = HandoffScanner(scan_dir, pickup_timeout=30, poll=0.05)
        source = handoff.work_root / "scan-1"
        source.mkdir()
        report = await handoff.scan(source, source)
        assert report["issues"] == 0
    finally:
        process.send_signal(signal.SIGTERM)
        _, stderr = await asyncio.wait_for(process.communicate(), 30)
    assert process.returncode == 0
    assert b"answered" in stderr and b"stopped" in stderr
    assert (scan_dir / WORK).exists()
