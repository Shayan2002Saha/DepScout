"""Hostile archives, built on the fly. None of their contents is ever executed."""

import hashlib
import io
import stat
import tarfile
import warnings
import zipfile
from pathlib import Path

import pytest

from depscout_core.archive import (
    ArchiveLimits,
    ArchiveTooLargeError,
    InvalidArchiveError,
    UnsafeArchiveError,
    archive_kind,
    extract_archive,
    read_archive,
    safe_member_path,
)


def make_zip(
    path: Path, files: dict[str, bytes], *, symlinks: dict[str, str] | None = None
) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        for name, target in (symlinks or {}).items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, target)
    return path


def make_tar(
    path: Path, entries: list[tarfile.TarInfo], data: dict[str, bytes] | None = None
) -> Path:
    data = data or {}
    with tarfile.open(path, "w:gz") as tf:
        for info in entries:
            payload = data.get(info.name, b"")
            info.size = len(payload) if info.isreg() else 0
            tf.addfile(info, io.BytesIO(payload) if info.isreg() else None)
    return path


def tar_file(name: str, kind: bytes = tarfile.REGTYPE, linkname: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = linkname
    return info


# --- Normal archives ------------------------------------------------------------------------


def test_zip_members_are_listed_with_size_and_hash(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.whl", {"pkg/__init__.py": b"x = 1\n", "pkg/data/": b""})
    contents = read_archive(archive, "zip")
    (member,) = contents.members
    assert member.path == "pkg/__init__.py"
    assert member.size == 6
    assert member.sha256 == hashlib.sha256(b"x = 1\n").hexdigest()
    assert member.text is None  # only requested files keep their text


def test_tar_members_are_listed_and_wanted_text_is_kept(tmp_path: Path) -> None:
    archive = make_tar(
        tmp_path / "a.tar.gz",
        [
            tar_file("pkg-1.0", tarfile.DIRTYPE),
            tar_file("pkg-1.0/setup.py"),
            tar_file("pkg-1.0/README"),
        ],
        {"pkg-1.0/setup.py": b"from setuptools import setup\n", "pkg-1.0/README": b"hi"},
    )
    contents = read_archive(archive, "tar", keep_text=lambda path: path == "pkg-1.0/setup.py")
    by_path = {m.path: m for m in contents.members}
    assert set(by_path) == {"pkg-1.0/setup.py", "pkg-1.0/README"}
    assert by_path["pkg-1.0/setup.py"].text == "from setuptools import setup\n"
    assert by_path["pkg-1.0/README"].text is None


def test_oversized_wanted_file_is_hashed_but_not_kept(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.zip", {"setup.py": b"#" * 2000})
    contents = read_archive(
        archive,
        "zip",
        keep_text=lambda path: path == "setup.py",
        limits=ArchiveLimits(max_text_bytes=1000),
    )
    assert contents.members[0].text is None
    assert contents.members[0].size == 2000


def test_kept_text_has_a_total_limit(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.zip", {"a.py": b"a" * 600, "b.py": b"b" * 600})
    contents = read_archive(
        archive, "zip", keep_text=lambda _: True, limits=ArchiveLimits(max_kept_text_bytes=1000)
    )
    by_path = {m.path: m.text for m in contents.members}
    assert by_path == {"a.py": "a" * 600, "b.py": None}  # b.py would exceed the total


@pytest.mark.parametrize(
    ("filename", "kind"),
    [
        ("x-1.0-py3-none-any.whl", "zip"),
        ("x-1.0.zip", "zip"),
        ("x-1.0.tar.gz", "tar"),
        ("X.TGZ", "tar"),
    ],
)
def test_archive_kind(filename: str, kind: str) -> None:
    assert archive_kind(filename) == kind


def test_unknown_archive_kind_is_invalid() -> None:
    with pytest.raises(InvalidArchiveError):
        archive_kind("x-1.0.exe")


# --- Paths that try to escape ---------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "../evil.py",
        "pkg/../../evil.py",
        "/etc/passwd",
        "C:/Windows/evil.dll",
        "..\\evil.py",
        "a\x00b",
        "./",
    ],
)
def test_escaping_or_empty_paths_are_unsafe(name: str) -> None:
    with pytest.raises(UnsafeArchiveError):
        safe_member_path(name)


@pytest.mark.parametrize(
    ("name", "clean"),
    [("./pkg/a.py", "pkg/a.py"), ("pkg//a.py", "pkg/a.py"), ("pkg\\a.py", "pkg/a.py")],
)
def test_harmless_path_quirks_are_cleaned(name: str, clean: str) -> None:
    assert safe_member_path(name) == clean


def test_zip_slip_archive_is_rejected(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "slip.whl", {"pkg/__init__.py": b"", "../../.bashrc": b"evil"})
    with pytest.raises(UnsafeArchiveError, match="escapes"):
        read_archive(archive, "zip")


def test_tar_traversal_is_rejected(tmp_path: Path) -> None:
    archive = make_tar(tmp_path / "slip.tar.gz", [tar_file("../evil.py")], {"../evil.py": b"x"})
    with pytest.raises(UnsafeArchiveError):
        read_archive(archive, "tar")


# --- Links, devices and duplicates ----------------------------------------------------------


def test_zip_symlink_is_rejected(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "link.whl", {}, symlinks={"pkg/link": "/etc/passwd"})
    with pytest.raises(UnsafeArchiveError, match="symbolic link"):
        read_archive(archive, "zip")


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        (tarfile.SYMTYPE, "link"),
        (tarfile.LNKTYPE, "link"),
        (tarfile.CHRTYPE, "device"),
        (tarfile.BLKTYPE, "device"),
        (tarfile.FIFOTYPE, "device"),
    ],
)
def test_tar_links_and_devices_are_rejected(tmp_path: Path, kind: bytes, reason: str) -> None:
    archive = make_tar(tmp_path / "bad.tar.gz", [tar_file("pkg/odd", kind, linkname="/etc/passwd")])
    with pytest.raises(UnsafeArchiveError, match=reason):
        read_archive(archive, "tar")


def make_duplicate_zip(path: Path, first: bytes, second: bytes) -> Path:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about the duplicate we create on purpose
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("pkg/LICENSE.txt", first)
            zf.writestr("pkg/LICENSE.txt", second)
    return path


def test_duplicate_entries_with_different_contents_are_rejected(tmp_path: Path) -> None:
    archive = make_duplicate_zip(tmp_path / "dup.whl", b"harmless", b"different")
    with pytest.raises(UnsafeArchiveError, match="twice with different contents"):
        read_archive(archive, "zip")
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(UnsafeArchiveError, match="twice with different contents"):
        extract_archive(archive, "zip", dest)


def test_identical_duplicate_entries_are_accepted_once(tmp_path: Path) -> None:
    # pyarrow's real sdist stores LICENSE.txt twice, with the same contents.
    archive = make_duplicate_zip(tmp_path / "dup.whl", b"MIT", b"MIT")
    contents = read_archive(archive, "zip")
    assert [m.path for m in contents.members] == ["pkg/LICENSE.txt"]
    dest = tmp_path / "out"
    dest.mkdir()
    assert len(extract_archive(archive, "zip", dest)) == 1
    assert (dest / "pkg/LICENSE.txt").read_bytes() == b"MIT"


# --- Links that stay inside the archive (as in real sdists) ---------------------------------


def test_zip_symlink_inside_the_archive_is_listed_not_followed(tmp_path: Path) -> None:
    archive = make_zip(
        tmp_path / "a.zip",
        {"pkg/CONTRIBUTING.md": b"how to help"},
        symlinks={"pkg/docs/CONTRIBUTING.md": "../CONTRIBUTING.md"},
    )
    contents = read_archive(archive, "zip")
    assert [m.path for m in contents.members] == ["pkg/CONTRIBUTING.md"]
    assert contents.links == ("pkg/docs/CONTRIBUTING.md",)


def test_tar_links_inside_the_archive_are_listed_and_never_created(tmp_path: Path) -> None:
    # referencing, tenacity, pyparsing and beautifulsoup4 ship sdists like this.
    archive = make_tar(
        tmp_path / "a.tar.gz",
        [
            tar_file("pkg-1.0/README.rst"),
            tar_file("pkg-1.0/docs/README.rst", tarfile.SYMTYPE, linkname="../README.rst"),
            tar_file("pkg-1.0/COPY.rst", tarfile.LNKTYPE, linkname="pkg-1.0/README.rst"),
        ],
        {"pkg-1.0/README.rst": b"hello"},
    )
    contents = read_archive(archive, "tar")
    assert [m.path for m in contents.members] == ["pkg-1.0/README.rst"]
    assert contents.links == ("pkg-1.0/docs/README.rst", "pkg-1.0/COPY.rst")
    dest = tmp_path / "out"
    dest.mkdir()
    extract_archive(archive, "tar", dest)
    assert not (dest / "pkg-1.0/docs/README.rst").exists()
    assert not any(p.is_symlink() for p in dest.rglob("*"))


@pytest.mark.parametrize(
    ("kind", "linkname"),
    [
        (tarfile.SYMTYPE, "../../../.ssh/id_rsa"),  # relative, but climbs out
        (tarfile.SYMTYPE, "/etc/passwd"),
        (tarfile.LNKTYPE, "../outside"),
        (tarfile.LNKTYPE, "/etc/shadow"),
    ],
)
def test_tar_links_pointing_outside_are_rejected(
    tmp_path: Path, kind: bytes, linkname: str
) -> None:
    archive = make_tar(tmp_path / "a.tar.gz", [tar_file("pkg/docs/x", kind, linkname=linkname)])
    with pytest.raises(UnsafeArchiveError, match="points outside the archive"):
        read_archive(archive, "tar")


def test_zip_symlink_pointing_outside_is_rejected(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.zip", {}, symlinks={"pkg/x": "../../.bashrc"})
    with pytest.raises(UnsafeArchiveError, match="points outside the archive"):
        read_archive(archive, "zip")


# --- Size limits and bombs ------------------------------------------------------------------


def test_compression_bomb_is_stopped(tmp_path: Path) -> None:
    # 20 MB of zeros compresses to about 20 KB; the limit stops reading part-way.
    archive = make_zip(tmp_path / "bomb.zip", {"zeros.bin": b"\0" * (20 * 1024 * 1024)})
    assert archive.stat().st_size < 100_000
    with pytest.raises(ArchiveTooLargeError, match="larger than"):
        read_archive(archive, "zip", limits=ArchiveLimits(max_member_bytes=1024 * 1024))


def test_total_size_limit(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "many.zip", {f"f{i}": b"x" * 600 for i in range(3)})
    with pytest.raises(ArchiveTooLargeError, match="expands to more than"):
        read_archive(archive, "zip", limits=ArchiveLimits(max_total_bytes=1000))


@pytest.mark.parametrize("kind", ["zip", "tar"])
def test_entry_count_limit(tmp_path: Path, kind: str) -> None:
    names = [f"f{i}" for i in range(11)]
    if kind == "zip":
        archive = make_zip(tmp_path / "n.zip", dict.fromkeys(names, b""))
    else:
        archive = make_tar(tmp_path / "n.tar.gz", [tar_file(n) for n in names])
    with pytest.raises(ArchiveTooLargeError, match="more than 10 entries"):
        read_archive(archive, kind, limits=ArchiveLimits(max_members=10))  # type: ignore[arg-type]


# --- Broken files ---------------------------------------------------------------------------


def test_garbage_is_an_invalid_archive(tmp_path: Path) -> None:
    path = tmp_path / "x.whl"
    path.write_bytes(b"this is not a zip file at all")
    with pytest.raises(InvalidArchiveError):
        read_archive(path, "zip")


def test_truncated_tar_is_an_invalid_archive(tmp_path: Path) -> None:
    archive = make_tar(tmp_path / "t.tar.gz", [tar_file("a")], {"a": bytes(range(256)) * 400})
    archive.write_bytes(archive.read_bytes()[:200])
    with pytest.raises(InvalidArchiveError):
        read_archive(archive, "tar")


# --- Extraction (used by the static scan) ---------------------------------------------------


def test_extract_writes_plain_files_only_inside_dest(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.whl", {"pkg/__init__.py": b"x", "pkg/run.sh": b"echo"})
    dest = tmp_path / "out"
    dest.mkdir()
    written = extract_archive(archive, "zip", dest)
    assert sorted(p.relative_to(dest).as_posix() for p in written) == [
        "pkg/__init__.py",
        "pkg/run.sh",
    ]
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in written)  # never executable


def test_extract_refuses_zip_slip_and_writes_nothing_outside(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "slip.whl", {"../escaped.txt": b"evil"})
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(UnsafeArchiveError):
        extract_archive(archive, "zip", dest)
    assert not (tmp_path / "escaped.txt").exists()


def test_extract_requires_an_empty_directory(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.whl", {"a": b""})
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "existing").write_text("keep")
    with pytest.raises(ValueError, match="empty"):
        extract_archive(archive, "zip", dest)
