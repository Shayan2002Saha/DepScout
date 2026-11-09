"""Handing scans to a scanner with no network, through a shared folder (DS-43).

In the Compose stack, GuardDog runs in its own ``scanner`` container with no network at all: no
internet, no Redis, no secrets. The worker, which has all three, never runs GuardDog itself. It
unpacks the package into the shared scan folder (``DEPSCOUT_SCAN_DIR``) and hands the scan over
through files in that folder:

1. The worker writes ``requests/<id>.json``, naming the unpacked package's folder. It writes it
   under a temporary name first and renames it, so the scanner never sees half a request.
2. A scanner claims it by renaming it to ``claimed/<id>.json``. A rename either works or finds the
   file gone, so two scanners can't both take one scan.
3. The scanner runs GuardDog (``GuardDogScanner``, with its time limit and process-group kill) and
   writes ``results/<id>.json``, also through a rename: the report, or a reason it failed.
4. The worker reads the result (size-capped; checked like any GuardDog output) and removes it.

If no scanner takes a request within ``pickup_timeout``, the worker withdraws it and the scan fails
with that reason; the check is then ``failed``, never "nothing found". Results nobody collected
(say, the worker's job was cancelled) are removed by the scanner after ``max_age``.

What the folder trusts: the worker trusts a result only as much as GuardDog's own output (it is
validated by ``static_scan``). The scanner accepts only well-formed request names and folders
inside the work area.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from depscout_core.analysis.guarddog import MAX_OUTPUT_BYTES, ScannerError

ENV_VAR = "DEPSCOUT_SCAN_DIR"
REQUESTS, CLAIMED, RESULTS, WORK = "requests", "claimed", "results", "work"
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESULT_BYTES = MAX_OUTPUT_BYTES + 64 * 1024  # the report, plus its JSON wrapping
_NAME = re.compile(r"^[0-9a-f]{32}\.json$")

logger = logging.getLogger("depscout_core.analysis.handoff")


class Scanner(Protocol):
    """Something that scans an unpacked package folder and returns GuardDog's JSON report."""

    @property
    def work_root(self) -> Path | None:
        """Where scans must be unpacked (None: anywhere, such as the system's temp folder)."""
        ...

    async def scan(self, directory: Path, workdir: Path) -> dict[str, Any]: ...


def prepare(scan_dir: Path) -> None:
    for name in (REQUESTS, CLAIMED, RESULTS, WORK):
        (scan_dir / name).mkdir(mode=0o700, parents=True, exist_ok=True)


def _write_atomically(path: Path, data: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    os.replace(temporary, path)


def _read_capped(path: Path, limit: int) -> dict[str, Any]:
    with path.open("rb") as handle:
        content = handle.read(limit + 1)
    if len(content) > limit:
        raise ValueError(f"over {limit} bytes")
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


# --- The worker's side ----------------------------------------------------------------------


@dataclass(frozen=True)
class HandoffScanner:
    """Hands each scan to a scanner process through ``scan_dir``; runs nothing itself."""

    scan_dir: Path
    pickup_timeout: float = 30.0
    result_timeout: float = 180.0  # from pickup; GuardDog's own limit is 120 s
    poll: float = 0.1

    @classmethod
    def from_env(cls) -> "HandoffScanner | None":
        configured = os.environ.get(ENV_VAR, "").strip()
        return cls(Path(configured)) if configured else None

    @property
    def work_root(self) -> Path:
        prepare(self.scan_dir)  # the folders exist before anything is unpacked there
        return self.scan_dir / WORK

    async def scan(self, directory: Path, workdir: Path) -> dict[str, Any]:
        try:
            source = directory.resolve().relative_to(self.work_root.resolve())
            home = workdir.resolve().relative_to(self.work_root.resolve())
        except ValueError:
            raise ScannerError("the package was not unpacked in the shared scan folder") from None
        name = f"{secrets.token_hex(16)}.json"
        request = self.scan_dir / REQUESTS / name
        result = self.scan_dir / RESULTS / name
        _write_atomically(request, {"source": str(source), "home": str(home)})
        try:
            return await self._wait(request, result)
        finally:
            request.unlink(missing_ok=True)  # withdrawn, if no scanner took it
            result.unlink(missing_ok=True)

    async def _wait(self, request: Path, result: Path) -> dict[str, Any]:
        started = time.monotonic()
        picked_up: float | None = None
        while not result.exists():
            now = time.monotonic()
            if picked_up is None:
                if not request.exists():
                    picked_up = now
                elif now - started > self.pickup_timeout:
                    raise ScannerError(
                        f"no scanner took the scan within {self.pickup_timeout:g} seconds"
                    )
            elif now - picked_up > self.result_timeout:
                raise ScannerError(
                    f"the scanner did not answer within {self.result_timeout:g} seconds"
                )
            await asyncio.sleep(self.poll)
        try:
            answer = await asyncio.to_thread(_read_capped, result, MAX_RESULT_BYTES)
        except (OSError, ValueError) as error:
            raise ScannerError("the scanner's answer could not be read") from error
        report = answer.get("report")
        if isinstance(report, dict):
            return report
        reason = answer.get("error")
        if isinstance(reason, str) and reason:
            raise ScannerError("".join(ch for ch in reason if ch.isprintable())[:500])
        raise ScannerError("the scanner's answer had an unexpected format")


# --- The scanner's side ---------------------------------------------------------------------


async def serve_scans(
    scan_dir: Path,
    scanner: Scanner,
    stop: asyncio.Event,
    *,
    concurrency: int = 2,
    poll: float = 0.2,
    max_age: float = 600.0,
) -> None:
    """Take scan requests from ``scan_dir`` and answer them, until ``stop`` is set."""
    prepare(scan_dir)
    slots = asyncio.Semaphore(concurrency)
    running: set[asyncio.Task[None]] = set()
    last_sweep = 0.0
    while not stop.is_set():
        for request in sorted((scan_dir / REQUESTS).iterdir()):
            if not _NAME.match(request.name):
                continue
            if slots.locked():
                break
            claimed = scan_dir / CLAIMED / request.name
            try:
                os.rename(request, claimed)  # only one scanner can win this
            except FileNotFoundError:
                continue  # withdrawn, or another scanner took it
            await slots.acquire()
            task = asyncio.create_task(_answer(scan_dir, scanner, claimed, slots))
            running.add(task)
            task.add_done_callback(running.discard)
        if time.monotonic() - last_sweep > 60:
            _sweep(scan_dir, max_age)
            last_sweep = time.monotonic()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(poll):
                await stop.wait()
    await asyncio.gather(*running, return_exceptions=True)


async def _answer(
    scan_dir: Path, scanner: Scanner, claimed: Path, slots: asyncio.Semaphore
) -> None:
    result = scan_dir / RESULTS / claimed.name
    try:
        try:
            request = _read_capped(claimed, MAX_REQUEST_BYTES)
            source = _inside(scan_dir / WORK, request.get("source"))
            home = _inside(scan_dir / WORK, request.get("home"))
            answer: dict[str, Any] = {"report": await scanner.scan(source, home)}
        except ScannerError as error:
            answer = {"error": error.reason}
        except (OSError, ValueError) as error:
            logger.warning("scan %s: unusable request (%s)", claimed.stem, type(error).__name__)
            answer = {"error": "the scan request could not be used"}
        except Exception:
            logger.exception("scan %s: the scanner failed", claimed.stem)
            answer = {"error": "the scanner failed"}
        _write_atomically(result, answer)
        logger.info("scan %s answered", claimed.stem)
    except Exception:
        logger.exception("scan %s: could not write the answer", claimed.stem)
    finally:
        claimed.unlink(missing_ok=True)
        slots.release()


def _inside(root: Path, relative: object) -> Path:
    """A folder named by a request, which must be inside the work area."""
    if not isinstance(relative, str) or not relative:
        raise ValueError("no folder named")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_dir():
        raise ValueError("folder outside the work area, or missing")
    return path


def _sweep(scan_dir: Path, max_age: float) -> None:
    """Remove answers nobody collected and leftovers older than ``max_age``."""
    cutoff = time.time() - max_age
    for folder in (RESULTS, CLAIMED, REQUESTS):
        for path in (scan_dir / folder).iterdir():
            with contextlib.suppress(OSError):
                if path.stat().st_mtime < cutoff:
                    path.unlink()
