"""A cache of downloaded release files, keyed by the SHA-256 PyPI lists for them (DS-44).

An assessment downloads the new release for both ``diff_versions`` and ``static_scan``, and a
repeated assessment downloads everything again. With this cache, each file is downloaded once and
reused while it stays in the cache:

- **Keyed by PyPI's SHA-256.** A file is asked for by the digest in PyPI's current listing, so a
  file PyPI removed or replaced is never asked for again.
- **Verified on every reuse.** The cached copy is hashed again before each use; if it no longer
  matches, it is deleted and downloaded afresh.
- **Honest about where a file came from.** A reused copy keeps the time it was downloaded, and the
  evidence says it was reused.
- **One download at a time per file.** Jobs asking for the same file at once wait for one download.
- **Bounded.** Over ``max_bytes``, the least recently used files are removed (never one in use).
  A file bigger than the whole cache is downloaded and used as before, without being kept.

The files are hostile data like any download: stored under their digest (never the package's own
filename), never imported or run, and read only by the archive code.
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import time
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DIR_ENV_VAR = "DEPSCOUT_RELEASE_CACHE"
SIZE_ENV_VAR = "DEPSCOUT_RELEASE_CACHE_SIZE"
DEFAULT_LOCAL_SIZE = 500 * 1024 * 1024  # local mode: a temporary folder for the process's life
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_STALE_PARTS = 3600.0  # unfinished downloads older than this are removed

logger = logging.getLogger("depscout_core.registry.release_cache")


@dataclass(frozen=True)
class ReleaseCopy:
    """A verified copy of a release file, valid while it is being used."""

    path: Path
    retrieved_at: datetime
    reused: bool

    def observation(self, filename: str) -> str:
        if self.reused:
            when = self.retrieved_at.strftime("%Y-%m-%d %H:%M UTC")
            return f"Reused a copy of {filename} downloaded at {when}; SHA-256 matches PyPI"
        return f"Downloaded {filename}; SHA-256 matches PyPI"


Download = Callable[[Path], Awaitable[datetime]]  # downloads and verifies; returns its time


def parse_size(text: str) -> int:
    """``2147483648``, ``2048m`` or ``2g`` (binary units)."""
    match = re.fullmatch(r"\s*(\d+)\s*([kmg]?)b?\s*", text.lower())
    if match is None:
        raise ValueError(f"{SIZE_ENV_VAR} must be a size such as 2g or 500m, not {text!r}")
    number, unit = int(match[1]), match[2]
    value = number * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[unit]
    if value < 1024 * 1024:
        raise ValueError(f"{SIZE_ENV_VAR} must be at least 1m")
    return value


class ReleaseCache:
    def __init__(self, root: Path, max_bytes: int) -> None:
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        self.root = root
        self.max_bytes = max_bytes
        self._locks: dict[str, asyncio.Lock] = {}
        self._in_use: Counter[str] = Counter()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)

    @asynccontextmanager
    async def use(self, sha256: str, download: Download) -> AsyncIterator[ReleaseCopy]:
        """A verified copy of the file with this digest: the cached one, or a fresh download."""
        if not _DIGEST.match(sha256):
            raise ValueError("not a SHA-256 digest")
        lock = self._locks.setdefault(sha256, asyncio.Lock())
        async with lock:
            copy = await asyncio.to_thread(self._reuse, sha256)
            if copy is None:
                copy = await self._download(sha256, download)
            self._in_use[sha256] += 1
        try:
            yield copy
        finally:
            self._in_use[sha256] -= 1
            if self._in_use[sha256] <= 0:
                del self._in_use[sha256]
            await asyncio.to_thread(self._evict)

    def _paths(self, sha256: str) -> tuple[Path, Path]:
        return self.root / f"{sha256}.archive", self.root / f"{sha256}.json"

    def _reuse(self, sha256: str) -> ReleaseCopy | None:
        archive, meta = self._paths(sha256)
        if not archive.exists():
            return None
        try:
            retrieved_at = datetime.fromisoformat(json.loads(meta.read_text())["retrieved_at"])
            with archive.open("rb") as handle:
                actual = hashlib.file_digest(handle, "sha256").hexdigest()
        except (OSError, ValueError, KeyError, TypeError):
            actual, retrieved_at = "", None
        if actual != sha256 or retrieved_at is None:
            logger.warning("cached release file %s… failed verification; downloading again",
                           sha256[:12])  # fmt: skip
            archive.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            return None
        os.utime(archive)  # most recently used
        return ReleaseCopy(archive, retrieved_at, reused=True)

    async def _download(self, sha256: str, download: Download) -> ReleaseCopy:
        archive, meta = self._paths(sha256)
        part = self.root / f".{sha256}.{secrets.token_hex(4)}.part"
        try:
            retrieved_at = await download(part)  # verified against sha256, or raises
            meta.write_text(json.dumps({"retrieved_at": retrieved_at.isoformat()}))
            os.replace(part, archive)
        finally:
            part.unlink(missing_ok=True)
        return ReleaseCopy(archive, retrieved_at, reused=False)

    def _evict(self) -> None:
        """Remove the least recently used files until the cache fits; and old leftovers."""
        files = []
        for path in self.root.glob("*.archive"):
            with contextlib.suppress(OSError):
                stat = path.stat()
                files.append((stat.st_mtime, stat.st_size, path))
        total = sum(size for _, size, _ in files)
        for _, size, path in sorted(files):
            if total <= self.max_bytes:
                break
            digest = path.name.removesuffix(".archive")
            if digest in self._in_use:
                continue
            path.unlink(missing_ok=True)
            self._paths(digest)[1].unlink(missing_ok=True)
            total -= size
        cutoff = time.time() - _STALE_PARTS
        for part in self.root.glob(".*.part"):
            with contextlib.suppress(OSError):
                if part.stat().st_mtime < cutoff:
                    part.unlink()
