"""Reading untrusted package archives (wheels and sdists) as data, never as code.

Package files are written by whoever published the package. A malicious archive can try to
escape the directory it is unpacked into (``../../.bashrc``, absolute paths, links pointing
elsewhere on the system), exhaust memory or disk (millions of entries, a "zip bomb" that expands
enormously), or confuse tools (the same name twice with different contents, which different
readers resolve differently). Every entry is checked before it is used, and reading stops the
moment a limit is passed.

Some legitimate sdists contain links (a ``docs/CONTRIBUTING.md`` linking to the top-level file)
or the same file stored twice with identical contents, so those are accepted: links are never
created or followed, only listed, and only a link whose target leaves the archive is rejected.

``read_archive`` never writes anything to disk. ``extract_archive`` writes only regular files
whose paths have already been validated, below a directory the caller owns.
"""

import gzip
import hashlib
import lzma
import posixpath
import re
import stat
import tarfile
import zipfile
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal

CHUNK = 64 * 1024
MAX_LINK_TARGET = 4096
_DRIVE = re.compile(r"^[A-Za-z]:")

ArchiveKind = Literal["zip", "tar"]


@dataclass(frozen=True)
class ArchiveLimits:
    max_members: int = 20_000
    max_total_bytes: int = 512 * 1024 * 1024  # uncompressed, across all files
    max_member_bytes: int = 100 * 1024 * 1024
    max_text_bytes: int = 1024 * 1024  # files whose contents we keep, e.g. setup.py
    max_kept_text_bytes: int = 32 * 1024 * 1024  # all kept text together


class ArchiveError(Exception):
    """The archive could not be read safely. ``reason`` is safe to show to users."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class InvalidArchiveError(ArchiveError):
    """Not a readable archive: corrupt, truncated, encrypted or an unknown format."""


class UnsafeArchiveError(ArchiveError):
    """The archive contains something no legitimate build tool produces.

    Path traversal, absolute paths, links, device files or duplicate entries are a warning
    sign in themselves, not just a technical problem.
    """


class ArchiveTooLargeError(ArchiveError):
    """Too many entries, or more data than the limits allow (including compression bombs)."""


@dataclass(frozen=True)
class Member:
    path: str  # validated, "/"-separated, relative
    size: int
    sha256: str
    text: str | None = field(default=None, repr=False)  # kept only for wanted files


@dataclass(frozen=True)
class ArchiveContents:
    kind: ArchiveKind
    members: tuple[Member, ...]
    links: tuple[str, ...] = ()  # links found inside the archive: listed, never followed


def safe_member_path(name: str) -> str:
    """Validate an entry name and return it as a clean relative path.

    Raises ``UnsafeArchiveError`` for names that could escape an extraction directory.
    """
    if "\x00" in name:
        raise UnsafeArchiveError(f"entry name contains a NUL byte: {name[:100]!r}")
    path = name.replace("\\", "/")
    if path.startswith("/") or _DRIVE.match(path):
        raise UnsafeArchiveError(f"entry has an absolute path: {name[:100]!r}")
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise UnsafeArchiveError(f"entry escapes the archive with '..': {name[:100]!r}")
    if not parts:
        raise UnsafeArchiveError(f"entry has an empty path: {name[:100]!r}")
    return "/".join(parts)


def archive_kind(filename: str) -> ArchiveKind:
    lower = filename.lower()
    if lower.endswith((".whl", ".zip")):
        return "zip"
    if lower.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")):
        return "tar"
    raise InvalidArchiveError(f"unsupported archive type: {filename[:100]!r}")


def read_archive(
    archive: Path,
    kind: ArchiveKind,
    *,
    keep_text: Callable[[str], bool] | None = None,
    limits: ArchiveLimits | None = None,
) -> ArchiveContents:
    """List every regular file with its size and SHA-256, keeping the text of files for which
    ``keep_text(path)`` is true (``path`` is already validated). Nothing is written to disk."""
    limits = limits or ArchiveLimits()
    wanted = keep_text or (lambda _path: False)
    budget = _Budget(limits)
    members: list[Member] = []
    links: list[str] = []
    digests: dict[str, str] = {}
    kept_total = 0
    with _archive_errors(include_os_errors=True):
        for path, stream in _entries(archive, kind, limits, links):
            digest = hashlib.sha256()
            kept: list[bytes] | None = [] if wanted(path) else None
            size = 0
            for chunk in _chunks(stream):
                size += len(chunk)
                budget.spend(path, len(chunk), size)
                digest.update(chunk)
                if kept is not None:
                    if (
                        size > limits.max_text_bytes
                        or kept_total + size > limits.max_kept_text_bytes
                    ):
                        kept = None  # too big to keep; still hashed and counted
                    else:
                        kept.append(chunk)
            if _is_repeat(path, digest.hexdigest(), digests):
                continue  # the same file stored twice with identical contents
            text = b"".join(kept).decode("utf-8", errors="replace") if kept is not None else None
            kept_total += size if kept is not None else 0
            members.append(Member(path=path, size=size, sha256=digest.hexdigest(), text=text))
    return ArchiveContents(kind=kind, members=tuple(members), links=tuple(links))


def extract_archive(
    archive: Path, kind: ArchiveKind, dest: Path, *, limits: ArchiveLimits | None = None
) -> list[Path]:
    """Write every regular file below ``dest`` (which must be an empty directory).

    Uses the same validation and limits as ``read_archive``. Files are created fresh, never
    overwriting, and never executable.
    """
    limits = limits or ArchiveLimits()
    if not dest.is_dir() or any(dest.iterdir()):
        raise ValueError(f"extraction directory must exist and be empty: {dest}")
    root = dest.resolve()
    budget = _Budget(limits)
    written: list[Path] = []
    # Disk errors while writing (e.g. disk full) are real OS errors, not archive problems,
    # so only decompression and format errors are translated here.
    digests: dict[str, str] = {}
    with _archive_errors(include_os_errors=False):
        for path, stream in _entries(archive, kind, limits, []):
            target = (root / path).resolve()
            if not target.is_relative_to(root):  # belt and braces after safe_member_path
                raise UnsafeArchiveError(f"entry would be written outside the directory: {path!r}")
            digest = hashlib.sha256()
            size = 0
            if path in digests:  # a second copy: only compare it, never overwrite
                for chunk in _chunks(stream):
                    size += len(chunk)
                    budget.spend(path, len(chunk), size)
                    digest.update(chunk)
                _is_repeat(path, digest.hexdigest(), digests)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as out:
                for chunk in _chunks(stream):
                    size += len(chunk)
                    budget.spend(path, len(chunk), size)
                    digest.update(chunk)
                    out.write(chunk)
            target.chmod(0o600)
            digests[path] = digest.hexdigest()
            written.append(target)
    return written


# --- Internals ------------------------------------------------------------------------------


class _Budget:
    def __init__(self, limits: ArchiveLimits) -> None:
        self._limits = limits
        self._total = 0

    def spend(self, path: str, chunk: int, member_so_far: int) -> None:
        self._total += chunk
        if member_so_far > self._limits.max_member_bytes:
            raise ArchiveTooLargeError(
                f"{path!r} is larger than {self._limits.max_member_bytes} bytes uncompressed"
            )
        if self._total > self._limits.max_total_bytes:
            raise ArchiveTooLargeError(
                f"archive expands to more than {self._limits.max_total_bytes} bytes"
            )


def _chunks(stream: IO[bytes]) -> Iterator[bytes]:
    while chunk := stream.read(CHUNK):
        yield chunk


def _entries(
    archive: Path, kind: ArchiveKind, limits: ArchiveLimits, links: list[str]
) -> Iterator[tuple[str, IO[bytes]]]:
    """Yield ``(validated path, open stream)`` for each regular file. Links that stay inside
    the archive are appended to ``links`` and skipped; anything else unusual is rejected."""
    if kind == "zip":
        yield from _zip_entries(archive, limits, links)
    else:
        yield from _tar_entries(archive, limits, links)


@contextmanager
def _archive_errors(*, include_os_errors: bool) -> Iterator[None]:
    """Turn the many ways a broken archive fails into ``InvalidArchiveError``.

    Corruption often only shows up while a file's bytes are being read, so this wraps the
    whole read loop, not just opening the archive.
    """
    try:
        yield
    except ArchiveError:
        raise
    except (
        zipfile.BadZipFile,
        tarfile.TarError,
        zlib.error,
        lzma.LZMAError,
        gzip.BadGzipFile,
        EOFError,
    ) as exc:
        raise InvalidArchiveError(f"corrupt or unreadable archive ({type(exc).__name__})") from exc
    except (NotImplementedError, RuntimeError) as exc:  # unsupported compression, encryption
        raise InvalidArchiveError(f"archive uses an unsupported feature: {exc}") from exc
    except OSError as exc:
        if not include_os_errors:
            raise
        raise InvalidArchiveError(f"archive could not be read ({type(exc).__name__})") from exc


def _zip_entries(
    archive: Path, limits: ArchiveLimits, links: list[str]
) -> Iterator[tuple[str, IO[bytes]]]:
    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        if len(infos) > limits.max_members:
            raise ArchiveTooLargeError(f"archive has more than {limits.max_members} entries")
        for info in infos:
            path = safe_member_path(info.filename)
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                # A zip stores a symlink's target as the entry's contents.
                if info.file_size > MAX_LINK_TARGET:
                    raise UnsafeArchiveError(f"symbolic link {path!r} has an oversized target")
                target = zf.read(info).decode("utf-8", errors="replace")
                _check_symlink(path, target)
                links.append(path)
                continue
            if info.is_dir():
                continue
            # Many tools store only permission bits, leaving the file type empty; that means
            # an ordinary file. Only an explicit non-regular type is a problem.
            file_type = stat.S_IFMT(mode)
            if file_type and file_type != stat.S_IFREG:
                raise UnsafeArchiveError(f"entry is not a regular file: {path!r}")
            with zf.open(info) as stream:
                yield path, stream


def _tar_entries(
    archive: Path, limits: ArchiveLimits, links: list[str]
) -> Iterator[tuple[str, IO[bytes]]]:
    with tarfile.open(archive, mode="r:*") as tf:
        count = 0
        for info in tf:  # streams headers one at a time instead of loading them all
            count += 1
            if count > limits.max_members:
                raise ArchiveTooLargeError(f"archive has more than {limits.max_members} entries")
            path = safe_member_path(info.name)
            if info.isdir():
                continue
            if info.issym():
                _check_symlink(path, info.linkname)
                links.append(path)
                continue
            if info.islnk():
                # A hard link's target is another entry of the archive, named from its root.
                try:
                    safe_member_path(info.linkname)
                except UnsafeArchiveError as exc:
                    raise UnsafeArchiveError(
                        f"hard link {path!r} points outside the archive: {info.linkname[:100]!r}"
                    ) from exc
                links.append(path)
                continue
            if not info.isreg():
                raise UnsafeArchiveError(f"entry is a device or special file: {path!r}")
            stream = tf.extractfile(info)
            if stream is None:
                raise InvalidArchiveError(f"entry {path!r} could not be read")
            with stream:
                yield path, stream


def _check_symlink(path: str, target: str) -> None:
    """Reject a symbolic link whose target leaves the archive.

    Links are never created or followed, so one that stays inside is harmless; one that
    points at ``/etc/passwd`` or ``../../.ssh`` is a warning sign in itself.
    """
    if "\x00" in target or not target:
        raise UnsafeArchiveError(f"symbolic link {path!r} has an invalid target")
    cleaned = target.replace("\\", "/")
    if cleaned.startswith("/") or _DRIVE.match(cleaned):
        raise UnsafeArchiveError(
            f"symbolic link {path!r} points outside the archive: {target[:100]!r}"
        )
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), cleaned))
    if resolved == ".." or resolved.startswith("../"):
        raise UnsafeArchiveError(
            f"symbolic link {path!r} points outside the archive: {target[:100]!r}"
        )


def _is_repeat(path: str, sha256: str, digests: dict[str, str]) -> bool:
    """Record a file's digest. True if it was already seen with the same contents; raises if
    it was seen with *different* contents, the trick of showing different tools different
    files."""
    previous = digests.get(path)
    if previous is None:
        digests[path] = sha256
        return False
    if previous != sha256:
        raise UnsafeArchiveError(f"archive contains {path!r} twice with different contents")
    return True
