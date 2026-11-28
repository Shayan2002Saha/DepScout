"""The GuardDog runner, tested against small fake scanners (Python scripts) that misbehave on
purpose: hang, crash, print garbage, flood output, or report what environment they were given.
"""

import os
import stat
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from depscout_core.analysis.guarddog import (
    ENV_VAR,
    NO_INTERNET,
    GuardDogScanner,
    ScannerError,
)

pytestmark = pytest.mark.anyio


def fake_scanner(tmp_path: Path, body: str, name: str = "guarddog") -> Path:
    script = tmp_path / name
    script.write_text(f"#!{sys.executable}\nimport json, os, sys, time\n{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def dirs(tmp_path: Path) -> tuple[Path, Path]:
    target, home = tmp_path / "src", tmp_path / "home"
    target.mkdir()
    home.mkdir()
    return target, home


async def test_report_is_parsed_and_arguments_are_safe(tmp_path: Path) -> None:
    script = fake_scanner(tmp_path, 'print(json.dumps({"argv": sys.argv[1:], "issues": 0}))')
    target, home = dirs(tmp_path)
    report = await GuardDogScanner(script).scan(target, home)
    assert report["argv"] == ["pypi", "scan", str(target), "--output-format", "json"]
    assert "--metadata" not in report["argv"]  # metadata rules (network) never enabled
    assert "--no-sandbox" not in report["argv"]  # GuardDog's own sandbox stays on


def test_the_proxy_is_a_name_that_never_resolves() -> None:
    # Not a closed local port: under WSL's mirrored networking, connecting to one hangs instead
    # of being refused, so every GuardDog download waited out the scan's time limit (DS-70).
    host = urlsplit(NO_INTERNET).hostname
    assert host is not None and host.endswith(".invalid")


async def test_secrets_in_the_environment_are_not_passed_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_fake")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "fake")
    script = fake_scanner(tmp_path, "print(json.dumps(dict(os.environ)))")
    target, home = dirs(tmp_path)
    env = await GuardDogScanner(script).scan(target, home)
    assert "GITHUB_TOKEN" not in env and "AWS_SECRET_ACCESS_KEY" not in env
    assert env["HOME"] == str(home) and env["TMPDIR"] == str(home)
    # GuardDog's cache of popular packages goes to the scan's folder, not its own install.
    assert env["GUARDDOG_TOP_PACKAGES_CACHE_LOCATION"] == str(home / "guarddog-lists")
    # No internet: a source scan needs none, and GuardDog's list downloads have no time limit.
    assert env["HTTPS_PROXY"] == env["HTTP_PROXY"] == env["ALL_PROXY"] == NO_INTERNET
    assert set(env) <= {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "PATH",
        "HOME",
        "TMPDIR",
        "GUARDDOG_TOP_PACKAGES_CACHE_LOCATION",
        "LANG",
        "PYTHONDONTWRITEBYTECODE",
        "NO_COLOR",
        "LC_CTYPE",
    }


async def test_each_scan_starts_from_a_copy_of_the_bundled_lists(tmp_path: Path) -> None:
    """GuardDog's lists of popular packages are copied into the scan's folder, and only there."""
    install = tmp_path / "venv"
    bundled = install / "lib/python3.12/site-packages/guarddog/analyzer/metadata/resources"
    bundled.mkdir(parents=True)
    (bundled / "top_go_packages.json").write_text('{"packages": ["fmt"]}')
    (install / "bin").mkdir()
    script = fake_scanner(
        install / "bin",
        "lists = os.environ['GUARDDOG_TOP_PACKAGES_CACHE_LOCATION']\n"
        "open(os.path.join(lists, 'top_go_packages.json'), 'w').write('refreshed')\n"
        "print(json.dumps({'lists': lists, 'files': sorted(os.listdir(lists))}))",
    )
    target, home = dirs(tmp_path)
    report = await GuardDogScanner(script).scan(target, home)
    assert report == {"lists": str(home / "guarddog-lists"), "files": ["top_go_packages.json"]}
    assert (bundled / "top_go_packages.json").read_text() == '{"packages": ["fmt"]}'  # untouched


async def test_hanging_scanner_and_its_children_are_killed(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    body = (
        "import subprocess\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)"
    )
    script = fake_scanner(tmp_path, body)
    target, home = dirs(tmp_path)
    started = time.monotonic()
    with pytest.raises(ScannerError, match="did not finish within 1 seconds"):
        await GuardDogScanner(script, timeout=1).scan(target, home)
    assert time.monotonic() - started < 10
    child = int(pid_file.read_text())
    for _ in range(50):  # the kill is immediate; allow a moment for the OS to reap it
        if not _alive(child):
            break
        time.sleep(0.05)
    assert not _alive(child), "a process started by the scanner survived the timeout"


async def test_crash_is_reported_with_its_last_message(tmp_path: Path) -> None:
    script = fake_scanner(
        tmp_path,
        "print('noise', file=sys.stderr)\n"
        "print('Sandbox unavailable', file=sys.stderr)\n"
        "sys.exit(2)",
    )
    target, home = dirs(tmp_path)
    with pytest.raises(ScannerError, match="exited with status 2: Sandbox unavailable"):
        await GuardDogScanner(script).scan(target, home)


@pytest.mark.parametrize(
    ("output", "reason"), [("not json", "not valid JSON"), ("[1, 2]", "not a JSON object")]
)
async def test_unusable_output_is_an_error(tmp_path: Path, output: str, reason: str) -> None:
    script = fake_scanner(tmp_path, f"print({output!r})")
    target, home = dirs(tmp_path)
    with pytest.raises(ScannerError, match=reason):
        await GuardDogScanner(script).scan(target, home)


async def test_flood_of_output_is_cut_off(tmp_path: Path) -> None:
    script = fake_scanner(tmp_path, "sys.stdout.write('x' * 3_000_000)")
    target, home = dirs(tmp_path)
    with pytest.raises(ScannerError, match="more than 1000000 bytes"):
        await GuardDogScanner(script, max_output_bytes=1_000_000).scan(target, home)


def test_locate_uses_the_configured_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = fake_scanner(tmp_path, "pass")
    monkeypatch.setenv(ENV_VAR, str(script))
    located = GuardDogScanner.locate()
    assert located is not None and located.executable == script.resolve()


@pytest.mark.parametrize("problem", ["missing", "not-executable"])
def test_locate_rejects_unusable_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    path = tmp_path / "guarddog"
    if problem == "not-executable":
        path.write_text("#!/bin/sh\n")
    monkeypatch.setenv(ENV_VAR, str(path))
    assert GuardDogScanner.locate() is None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed child of an exited parent may linger as a zombie until reaped by init.
    try:
        status = Path(f"/proc/{pid}/stat").read_text().split()[2]
    except OSError:
        return True
    return status != "Z"
