"""Running GuardDog, Datadog's malicious-package scanner, as a separate, contained program.

GuardDog is installed in its own locked environment (``tools/scanners``), never imported. It
is started as a child process:

- with an argument list, never a shell, so nothing in a path can become a command;
- in its own process group, so on a timeout it *and anything it started* is killed;
- with a fresh, minimal environment, so no token or secret from DepScout's environment
  (``GITHUB_TOKEN``, cloud credentials, ...) is visible to it;
- with a time limit and a cap on how much output is read.

GuardDog adds its own kernel-level sandbox (network blocked, file access limited) around its
analysis; that is an extra layer, not something DepScout relies on.
"""

import asyncio
import contextlib
import json
import os
import shutil
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

ENV_VAR = "DEPSCOUT_GUARDDOG"
DEFAULT_TIMEOUT = 120.0
MAX_OUTPUT_BYTES = 20 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
ABORT_TIMEOUT = 10.0  # seconds allowed for cleaning up after a failed scan


class ScannerError(Exception):
    """GuardDog did not produce a usable result. ``reason`` is safe to show to users."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class GuardDogScanner:
    executable: Path
    timeout: float = DEFAULT_TIMEOUT
    max_output_bytes: int = MAX_OUTPUT_BYTES

    @property
    def work_root(self) -> Path | None:
        return None  # runs here, so packages can be unpacked anywhere

    @classmethod
    def locate(cls) -> Self | None:
        """Find GuardDog: ``$DEPSCOUT_GUARDDOG`` if set, else ``guarddog`` on the PATH."""
        configured = os.environ.get(ENV_VAR, "").strip()
        candidate = Path(configured) if configured else _which("guarddog")
        if candidate is None or not candidate.is_file() or not os.access(candidate, os.X_OK):
            return None
        return cls(executable=candidate.resolve())

    async def scan(self, directory: Path, workdir: Path) -> dict[str, Any]:
        """Scan an already-extracted package directory and return GuardDog's JSON report.

        Only source-code rules run: GuardDog's metadata rules are enabled only by
        ``--metadata``, which is never passed (they make network calls and repeat other
        DepScout checks). Raises ``ScannerError`` on timeout, crash or unusable output.
        """
        argv = [str(self.executable), "pypi", "scan", str(directory), "--output-format", "json"]
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_clean_environment(self.executable, workdir, _seed_cache(self.executable, workdir)),
            cwd=workdir,
            start_new_session=True,  # its own process group, so it can be killed as a whole
        )
        if process.stdout is None or process.stderr is None:  # cannot happen with PIPE
            _kill_group(process)
            raise ScannerError("could not read GuardDog's output")
        readers = (
            asyncio.create_task(_read_capped(process.stdout, self.max_output_bytes)),
            asyncio.create_task(_read_capped(process.stderr, MAX_STDERR_BYTES, truncate=True)),
        )
        try:
            async with asyncio.timeout(self.timeout):
                stdout, stderr = await asyncio.gather(*readers)
                returncode = await process.wait()
        except TimeoutError as exc:
            await _abort(process, readers)
            raise ScannerError(f"GuardDog did not finish within {self.timeout:g} seconds") from exc
        except ScannerError:
            await _abort(process, readers)
            raise
        if returncode != 0:
            detail = _last_line(stderr)
            raise ScannerError(
                f"GuardDog exited with status {returncode}" + (f": {detail}" if detail else "")
            )
        try:
            report = json.loads(stdout)
        except ValueError as exc:
            raise ScannerError("GuardDog's output was not valid JSON") from exc
        if not isinstance(report, dict):
            raise ScannerError("GuardDog's output was not a JSON object")
        return report


def _which(name: str) -> Path | None:
    found = shutil.which(name)
    return Path(found) if found else None


# A proxy that can't exist: `.invalid` names never resolve (RFC 6761), so any download GuardDog
# tries fails at once, on every network. Not a closed local port: under WSL's mirrored networking
# a connection to one hangs instead of being refused, and every scan waited out its time limit
# (DS-70).
NO_INTERNET = "http://no-internet.invalid:9"
# Where a GuardDog installation keeps its bundled lists of popular packages.
_BUNDLED_LISTS = "lib/python3*/site-packages/guarddog/analyzer/metadata/resources"


def _seed_cache(executable: Path, workdir: Path) -> Path:
    """A copy of GuardDog's bundled lists of popular packages, in the scan's own folder.

    GuardDog loads these lists on start-up (for metadata rules DepScout never runs), refreshes
    the stale ones from the internet, and saves them back. By default it saves into its own
    installed package, which would change the scanner on every machine and fails on a read-only
    worker; and it can't start without the lists (the Go one has no download). So each scan gets
    its own copy to start from, and nothing GuardDog writes leaves the scan's folder.
    """
    cache = workdir / "guarddog-lists"
    cache.mkdir(exist_ok=True)
    for bundled in executable.parent.parent.glob(_BUNDLED_LISTS):
        for item in bundled.iterdir():
            if item.is_file() and item.suffix in {".json", ".txt"}:
                shutil.copyfile(item, cache / item.name)
        break
    return cache


def _clean_environment(executable: Path, workdir: Path, lists: Path) -> dict[str, str]:
    """A minimal environment built from scratch: nothing is inherited from DepScout's own.

    Everything GuardDog writes stays in the scan's own folder, including its lists of popular
    packages (``_seed_cache``). And it gets no internet: a source-code scan needs none, but on
    start-up GuardDog refreshes those lists from three websites with no time limit, so one slow
    site stalled a scan until DepScout's limit killed it. Its proxy is a name that never resolves
    (``NO_INTERNET``), so every download fails at once and the copied lists are used. (A program
    could ignore proxy settings: in the Compose stack, GuardDog runs in a container with no network
    at all, DS-43.)
    """
    return {
        "HTTP_PROXY": NO_INTERNET,
        "HTTPS_PROXY": NO_INTERNET,
        "ALL_PROXY": NO_INTERNET,
        "http_proxy": NO_INTERNET,
        "https_proxy": NO_INTERNET,
        "all_proxy": NO_INTERNET,
        "PATH": os.pathsep.join([str(executable.parent), "/usr/bin", "/bin"]),
        "HOME": str(workdir),
        "TMPDIR": str(workdir),
        "GUARDDOG_TOP_PACKAGES_CACHE_LOCATION": str(lists),
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_COLOR": "1",
    }


async def _read_capped(
    stream: asyncio.StreamReader, limit: int, *, truncate: bool = False
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := await stream.read(64 * 1024):
        total += len(chunk)
        if total > limit:
            if truncate:
                continue  # keep draining so the process isn't blocked; drop the excess
            raise ScannerError(f"GuardDog produced more than {limit} bytes of output")
        chunks.append(chunk)
    return b"".join(chunks)


async def _abort(
    process: asyncio.subprocess.Process, readers: tuple["asyncio.Task[bytes]", ...]
) -> None:
    """Stop a scan that failed: cancel the readers, kill the process group, then drain the
    pipes so they close and the exit can be collected.

    Without draining, unread output left in a pipe keeps it open, and waiting for the process
    then never returns (asyncio waits for the pipes to close too). The clean-up has its own
    time limit so it cannot hang either.
    """
    for reader in readers:
        reader.cancel()
    await asyncio.gather(*readers, return_exceptions=True)
    _kill_group(process)
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(ABORT_TIMEOUT):
            await asyncio.gather(_drain(process.stdout), _drain(process.stderr))
            await process.wait()


async def _drain(stream: asyncio.StreamReader | None) -> None:
    if stream is not None:
        while await stream.read(64 * 1024):
            pass


def _kill_group(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):  # already gone
        os.killpg(process.pid, signal.SIGKILL)


def _last_line(stderr: bytes) -> str:
    lines = [line.strip() for line in stderr.decode("utf-8", errors="replace").splitlines()]
    text = next((line for line in reversed(lines) if line), "")
    printable = "".join(ch for ch in text if ch.isprintable())
    return printable[:300]
