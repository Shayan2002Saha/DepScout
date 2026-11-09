"""The ``diff_versions`` check: what changed between two releases, and does any of it run code?

The litellm 1.82.8 attack added one file, ``litellm_init.pth``, whose ``import`` line Python runs
on *every* start-up, so merely installing the package was enough. A diff against the previous
release shows such a change immediately, before any advisory exists.

Both release files are downloaded into a private temporary directory, checked against the
SHA-256 digests PyPI publishes, and read as data with ``depscout_core.archive``: never installed,
imported or executed, and never unpacked onto disk. The directory is always deleted afterwards.
"""

import asyncio
import configparser
import errno
import re
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import Field, ValidationError

from depscout_core.archive import (
    ArchiveContents,
    ArchiveLimits,
    ArchiveTooLargeError,
    InvalidArchiveError,
    Member,
    UnsafeArchiveError,
    archive_kind,
    read_archive,
)
from depscout_core.checks import failed_check, unexpected_format_check
from depscout_core.http import FetchError, NotFoundError
from depscout_core.models import (
    CheckResult,
    CheckStatus,
    Confidence,
    Evidence,
    Finding,
    OptionalVersion,
    PackageName,
    PackageVersion,
    Severity,
    StrictModel,
    UntrustedContent,
    version_key,
)
from depscout_core.registry.artifacts import (
    ArtifactInfo,
    DigestMismatchError,
    artifact_info,
    digest_mismatch_result,
    download_verified,
    unsafe_archive_result,
)
from depscout_core.registry.metadata import (
    RawProject,
    ReleaseFile,
    VersionInfo,
    document_evidence,
    not_found_result,
    upload_order,
    version_info,
    version_not_found_result,
)
from depscout_core.registry.pypi import DEFAULT_MAX_ARTIFACT_BYTES, PyPIClient

CHECK = "diff_versions"
MAX_CHANGES = 200
SNIPPET_CHARS = 500
PATH_CHARS = 300

# Code patterns that are unusual in install-time and start-up code, and common in malware:
# running strings as code, decoding hidden payloads, starting programs, talking to the network.
SUSPICIOUS_CODE = {
    "exec()": re.compile(r"\bexec\s*\("),
    "eval()": re.compile(r"\beval\s*\("),
    "compile()": re.compile(r"\bcompile\s*\("),
    "__import__()": re.compile(r"__import__\s*\("),
    "base64": re.compile(r"\bbase64\b"),
    "marshal": re.compile(r"\bmarshal\b"),
    "zlib decompression": re.compile(r"\bzlib\.decompress\b"),
    "subprocess": re.compile(r"\bsubprocess\b"),
    "os.system / os.popen": re.compile(r"\bos\.(system|popen)\b"),
    "socket": re.compile(r"\bsocket\b"),
    "urllib / urlopen": re.compile(r"\burllib\b|\burlopen\b"),
    "requests": re.compile(r"\brequests\.(get|post|put)\b"),
    "ctypes": re.compile(r"\bctypes\b"),
}
# Command names a package could hijack by installing a script with the same name.
SHADOWED_COMMANDS = frozenset(
    {
        "pip", "pip3", "python", "python3", "uv", "pipx", "poetry", "pytest", "git", "ssh",
        "scp", "curl", "wget", "sudo", "su", "ls", "cd", "cat", "bash", "sh", "zsh", "npm",
        "node", "docker", "kubectl", "aws", "gcloud", "az", "terraform", "make",
    }
)  # fmt: skip
KEPT_FILES = frozenset({"setup.py", "setup.cfg", "pyproject.toml", "entry_points.txt"})
CUSTOMIZE_MODULES = frozenset({"sitecustomize.py", "usercustomize.py"})
_DIST_INFO = re.compile(r"^[^/]+-[^/-]+\.dist-info$")
_WHEEL_DATA = re.compile(r"^[^/]+-[^/-]+\.data$")


# --- Inputs and outputs ---------------------------------------------------------------------


class DiffRequest(StrictModel):
    name: PackageName
    to_version: PackageVersion
    from_version: OptionalVersion = Field(
        default=None, description="Defaults to the release uploaded just before to_version."
    )


class FileChange(StrictModel):
    path: str = Field(max_length=PATH_CHARS, description="Path inside the package (cleaned).")
    change: Literal["added", "removed", "modified"]
    size_before: int | None
    size_after: int | None


class StartupHook(StrictModel):
    """A file in the new release that Python runs automatically when it starts."""

    path: str = Field(max_length=PATH_CHARS)
    kind: Literal["pth", "customize_module"]
    status: Literal["added", "modified", "unchanged"]
    import_lines: tuple[UntrustedContent, ...] = Field(
        description="For .pth files: the lines Python executes (those starting with 'import')."
    )


class DiffReport(StrictModel):
    name: PackageName
    from_version: PackageVersion
    to_version: PackageVersion
    from_artifact: ArtifactInfo
    to_artifact: ArtifactInfo
    added: int = Field(ge=0)
    removed: int = Field(ge=0)
    modified: int = Field(ge=0)
    unchanged: int = Field(ge=0)
    changes: tuple[FileChange, ...] = Field(description=f"Up to {MAX_CHANGES} changed files.")
    changes_truncated: bool
    startup_hooks: tuple[StartupHook, ...]
    entry_points_added: tuple[str, ...] = Field(
        description="New commands or plugins the release registers (group: name)."
    )


@dataclass(frozen=True)
class OldSources:
    """The previous release's text of the Python files that changed, by the path
    ``diff_versions`` reports. In memory only, for ``assess_package`` to tell whether code a
    scanner flagged was already there: it is package-controlled text and never part of any
    output. A file is missing if it was too large to keep."""

    texts: Mapping[str, str] = field(default_factory=dict)


# --- The check ------------------------------------------------------------------------------


async def diff_versions(
    client: PyPIClient,
    request: DiffRequest,
    *,
    limits: ArchiveLimits | None = None,
    max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> CheckResult[DiffReport]:
    """The ``diff_versions`` tool."""
    return await _diff(client, request, limits, max_artifact_bytes, None)


async def diff_with_sources(
    client: PyPIClient,
    request: DiffRequest,
    *,
    limits: ArchiveLimits | None = None,
    max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> tuple[CheckResult[DiffReport], OldSources]:
    """``diff_versions``, plus the old text of changed Python files (not a tool)."""
    sources: dict[str, str] = {}
    result = await _diff(client, request, limits, max_artifact_bytes, sources)
    return result, OldSources(sources)


async def _diff(
    client: PyPIClient,
    request: DiffRequest,
    limits: ArchiveLimits | None,
    max_artifact_bytes: int,
    sources: dict[str, str] | None,
) -> CheckResult[DiffReport]:
    name = request.name
    try:
        document = await client.get_project(name)
        project = RawProject.model_validate(document.data)
        history = sorted(
            (version_info(v, files, name) for v, files in project.releases.items()),
            key=upload_order,
        )
    except NotFoundError as error:
        return not_found_result(CHECK, name, error)
    except FetchError as error:
        return failed_check(CHECK, error)
    except ValidationError:
        return unexpected_format_check(CHECK, "PyPI")

    # Which two releases?
    by_version = {version_key(v.version): v for v in history if v.files}
    to_info = by_version.get(version_key(request.to_version))
    if to_info is None:
        return version_not_found_result(CHECK, name, request.to_version, document.url)
    if request.from_version is not None:
        from_info = by_version.get(version_key(request.from_version))
        if from_info is None:
            return version_not_found_result(CHECK, name, request.from_version, document.url)
    else:
        earlier = [v for v in history[: history.index(to_info)] if v.files and not v.yanked]
        if not earlier:
            return _skipped("no earlier release to compare with (this may be the first one)")
        from_info = earlier[-1]
    if from_info is to_info:
        return _skipped("both versions are the same release")

    # Which files?
    pair = choose_artifacts(from_info, to_info)
    if pair is None:
        return _inconclusive("the two releases have no comparable files (wheel or sdist)")
    from_file, to_file = pair
    too_big = [f for f in pair if f.size > max_artifact_bytes]
    if too_big:
        return _inconclusive(
            f"{too_big[0].filename} is {too_big[0].size} bytes, over the "
            f"{max_artifact_bytes}-byte download limit"
        )
    from_artifact = artifact_info(from_info.version, from_file)
    to_artifact = artifact_info(to_info.version, to_file)

    # Download, verify and read both, in a private directory that is always removed.
    with tempfile.TemporaryDirectory(prefix="depscout-diff-") as workdir:
        contents: dict[str, ArchiveContents] = {}
        evidence = [document_evidence(document, f"PyPI release history for {name}")]
        for label, info, artifact in (
            ("from", from_info, from_file),
            ("to", to_info, to_file),
        ):
            dest = Path(workdir) / f"{label}.archive"  # never use the package's own filename
            try:
                downloaded = await download_verified(
                    client, artifact, dest, max_bytes=max_artifact_bytes
                )
            except FetchError as error:
                return failed_check(CHECK, error)
            except DigestMismatchError as error:
                return digest_mismatch_result(CHECK, name, info.version, artifact, error.actual)
            except OSError as error:
                if error.errno != errno.ENOSPC:
                    raise
                return CheckResult(
                    check=CHECK,
                    status=CheckStatus.FAILED,
                    reason=f"{artifact.filename}: not enough temporary space to download it",
                )
            evidence.append(
                Evidence(
                    source=artifact.url,
                    retrieved_at=downloaded.retrieved_at,
                    observation=f"Downloaded {artifact.filename}; SHA-256 matches PyPI",
                )
            )
            try:
                keep_python = sources is not None and label == "from"
                contents[label] = await asyncio.to_thread(
                    read_archive,
                    dest,
                    archive_kind(artifact.filename),
                    keep_text=_keep_with_python if keep_python else _keep,
                    limits=limits,
                )
            except UnsafeArchiveError as error:
                return unsafe_archive_result(CHECK, name, info.version, artifact, error.reason)
            except ArchiveTooLargeError as error:
                return _inconclusive(f"{artifact.filename}: {error.reason}")
            except InvalidArchiveError as error:
                return CheckResult(
                    check=CHECK,
                    status=CheckStatus.FAILED,
                    reason=f"{artifact.filename}: {error.reason}",
                )

    report, findings = compare(
        name,
        request,
        from_artifact,
        to_artifact,
        contents["from"],
        contents["to"],
        evidence[-1],
    )
    if sources is not None:
        sources.update(_old_python(contents["from"], contents["to"], to_artifact))
    return CheckResult(
        check=CHECK,
        status=CheckStatus.COMPLETED,
        data=report,
        findings=tuple(findings),
        evidence=tuple(evidence),
    )


# --- Choosing comparable files --------------------------------------------------------------


def choose_artifacts(
    from_info: VersionInfo, to_info: VersionInfo
) -> tuple[ReleaseFile, ReleaseFile] | None:
    """Pick one file from each release that can be meaningfully compared.

    Preference: wheels built for the same platform tag (pure-Python first), then source
    archives, then any wheel from each release.
    """
    from_wheels = {
        _wheel_tag(f.filename): f for f in from_info.files if f.package_type == "bdist_wheel"
    }
    to_wheels = {
        _wheel_tag(f.filename): f for f in to_info.files if f.package_type == "bdist_wheel"
    }
    common = sorted(set(from_wheels) & set(to_wheels), key=_tag_preference)
    if common:
        return from_wheels[common[0]], to_wheels[common[0]]
    from_sdist, to_sdist = _sdist(from_info), _sdist(to_info)
    if from_sdist and to_sdist:
        return from_sdist, to_sdist
    if from_wheels and to_wheels:
        return (
            from_wheels[min(from_wheels, key=_tag_preference)],
            to_wheels[min(to_wheels, key=_tag_preference)],
        )
    return None


def _wheel_tag(filename: str) -> str:
    # name-version(-build)?-python-abi-platform.whl: the last three parts are the tag.
    return "-".join(filename.removesuffix(".whl").split("-")[-3:])


def _tag_preference(tag: str) -> tuple[int, str]:
    return (0 if tag.endswith("none-any") else 1, tag)


def _sdist(info: VersionInfo) -> ReleaseFile | None:
    sdists = [f for f in info.files if f.package_type == "sdist"]
    return min(sdists, key=lambda f: (not f.filename.endswith(".tar.gz"), f.filename), default=None)


# --- Comparing ------------------------------------------------------------------------------


def compare(
    name: str,
    request: DiffRequest,
    from_artifact: ArtifactInfo,
    to_artifact: ArtifactInfo,
    old: ArchiveContents,
    new: ArchiveContents,
    proof: Evidence,
) -> tuple[DiffReport, list[Finding]]:
    wheel = to_artifact.package_type == "wheel"
    before, after = _manifest(old, wheel), _manifest(new, wheel)
    changes: list[FileChange] = []
    unchanged = 0
    for path in sorted(before.keys() | after.keys()):
        a, b = before.get(path), after.get(path)
        if a and b and a.sha256 == b.sha256:
            unchanged += 1
            continue
        change: Literal["added", "removed", "modified"] = (
            "added" if a is None else "removed" if b is None else "modified"
        )
        changes.append(
            FileChange(
                path=_clean(path),
                change=change,
                size_before=a.size if a else None,
                size_after=b.size if b else None,
            )
        )

    findings: list[Finding] = []
    hooks = _startup_hooks(before, after) if wheel else []
    for hook, member in hooks:
        if hook.status != "unchanged":
            findings.extend(_hook_findings(hook, member, request.to_version, proof))
    entry_points = _new_entry_points(before, after)
    findings.extend(_entry_point_findings(entry_points, request.to_version, proof))
    if not wheel:
        findings.extend(_install_hook_findings(before, after, request.to_version, proof))

    counts = {
        kind: sum(1 for c in changes if c.change == kind)
        for kind in ("added", "removed", "modified")
    }
    report = DiffReport(
        name=name,
        from_version=from_artifact.version,
        to_version=to_artifact.version,
        from_artifact=from_artifact,
        to_artifact=to_artifact,
        added=counts["added"],
        removed=counts["removed"],
        modified=counts["modified"],
        unchanged=unchanged,
        changes=tuple(changes[:MAX_CHANGES]),
        changes_truncated=len(changes) > MAX_CHANGES,
        startup_hooks=tuple(hook for hook, _ in hooks),
        entry_points_added=tuple(entry_points[:MAX_CHANGES]),
    )
    return report, findings


def _manifest(contents: ArchiveContents, wheel: bool) -> dict[str, Member]:
    """Files keyed by a path that is the same in both releases.

    Paths contain the version (``pkg-1.0.dist-info/``, ``pkg-1.0/setup.py``), so it is replaced
    by a stable placeholder before comparing.
    """
    members = contents.members
    roots = {m.path.split("/", 1)[0] for m in members}
    strip_root = not wheel and len(roots) == 1 and all("/" in m.path for m in members)
    manifest: dict[str, Member] = {}
    for member in members:
        path = comparable_path(member.path, wheel=wheel) if wheel or strip_root else member.path
        manifest.setdefault(path, member)
    return manifest


def comparable_path(path: str, *, wheel: bool) -> str:
    """A file's path without the version in it, as ``diff_versions`` reports it: a wheel's
    ``.dist-info`` and ``.data`` folders get placeholders, an sdist loses its top folder."""
    parts = path.split("/")
    if wheel:
        if _DIST_INFO.match(parts[0]):
            parts[0] = "{dist-info}"
        elif _WHEEL_DATA.match(parts[0]):
            parts[0] = "{data}"
    elif len(parts) > 1:
        parts = parts[1:]
    return "/".join(parts)


def _site_packages_path(path: str) -> str | None:
    """Where a wheel file lands relative to site-packages, if directly in it."""
    parts = path.split("/")
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 3 and parts[0] == "{data}" and parts[1] in ("purelib", "platlib"):
        return parts[2]
    return None


def _startup_hooks(
    before: dict[str, Member], after: dict[str, Member]
) -> list[tuple[StartupHook, Member]]:
    hooks: list[tuple[StartupHook, Member]] = []
    for path, member in sorted(after.items()):
        landed = _site_packages_path(path)
        if landed is None:
            continue
        if landed.endswith(".pth"):
            kind: Literal["pth", "customize_module"] = "pth"
        elif landed in CUSTOMIZE_MODULES:
            kind = "customize_module"
        else:
            continue
        old = before.get(path)
        status: Literal["added", "modified", "unchanged"] = (
            "added" if old is None else "unchanged" if old.sha256 == member.sha256 else "modified"
        )
        lines = _pth_import_lines(member.text) if kind == "pth" else []
        hooks.append(
            (
                StartupHook(
                    path=_clean(path),
                    kind=kind,
                    status=status,
                    import_lines=tuple(
                        UntrustedContent.wrap(line, source=f"{path} line", max_chars=SNIPPET_CHARS)
                        for line in lines[:5]
                    ),
                ),
                member,
            )
        )
    return hooks


def _pth_import_lines(text: str | None) -> list[str]:
    # Python's site module executes exactly the lines that start with "import " or "import\t".
    if text is None:
        return []
    return [line for line in text.splitlines() if line.startswith(("import ", "import\t"))]


def _hook_findings(
    hook: StartupHook, member: Member, version: str, proof: Evidence
) -> list[Finding]:
    if hook.kind == "customize_module":
        return [
            Finding(
                code="startup.customize_module",
                title=f"{version} {hook.status} {hook.path}, which Python runs at every start-up",
                severity=Severity.HIGH,
                confidence=Confidence.HIGH,
                evidence=(proof,),
            )
        ]
    if not hook.import_lines:
        return []
    code = "\n".join(_pth_import_lines(member.text))
    suspicious = _suspicious(code)
    title = f"{version} {hook.status} {hook.path}, whose import line runs at every Python start-up"
    if suspicious:
        title += f" (uses {', '.join(suspicious)})"
    return [
        Finding(
            code="startup.pth_import",
            title=title[:200],
            severity=Severity.HIGH,
            # A new start-up hook that also hides or fetches code is very rarely legitimate.
            confidence=Confidence.HIGH if suspicious else Confidence.MEDIUM,
            evidence=(proof,),
            excerpt=hook.import_lines[0],
        )
    ]


def _new_entry_points(before: dict[str, Member], after: dict[str, Member]) -> list[str]:
    old = _entry_points(before.get("{dist-info}/entry_points.txt"))
    new = _entry_points(after.get("{dist-info}/entry_points.txt"))
    return sorted(new - old)


def _entry_points(member: Member | None) -> set[str]:
    if member is None or member.text is None:
        return set()
    parser = configparser.RawConfigParser(strict=False, delimiters=("=",))
    try:
        parser.read_string(member.text)
    except configparser.Error:
        return set()
    return {
        f"{section}: {_clean(key)[:100]}"
        for section in parser.sections()
        for key in parser.options(section)
    }


def _entry_point_findings(added: list[str], version: str, proof: Evidence) -> list[Finding]:
    shadowing = sorted(
        entry.split(": ", 1)[1]
        for entry in added
        if entry.split(": ", 1)[0] in ("console_scripts", "gui_scripts")
        and entry.split(": ", 1)[1] in SHADOWED_COMMANDS
    )
    if not shadowing:
        return []
    return [
        Finding(
            code="entry_points.shadows_command",
            title=f"{version} installs commands named like common tools: {', '.join(shadowing)}"[
                :200
            ],
            severity=Severity.HIGH,
            confidence=Confidence.MEDIUM,
            evidence=(proof,),
        )
    ]


def _install_hook_findings(
    before: dict[str, Member], after: dict[str, Member], version: str, proof: Evidence
) -> list[Finding]:
    """For source archives: code that runs when the package is built or installed."""
    findings: list[Finding] = []
    old_setup, new_setup = _text(before.get("setup.py")), _text(after.get("setup.py"))
    if new_setup is not None and new_setup != old_setup:
        added = sorted(set(_suspicious(new_setup)) - set(_suspicious(old_setup or "")))
        if added:
            lines = [line for line in new_setup.splitlines() if _suspicious(line)][:5]
            findings.append(
                Finding(
                    code="install.setup_py_suspicious",
                    title=f"setup.py in {version} newly uses {', '.join(added)}"[:200],
                    severity=Severity.HIGH,
                    confidence=Confidence.MEDIUM,
                    evidence=(proof,),
                    excerpt=UntrustedContent.wrap(
                        "\n".join(lines), source="setup.py", max_chars=SNIPPET_CHARS
                    ),
                )
            )
        if "cmdclass" in new_setup and "cmdclass" not in (old_setup or ""):
            findings.append(
                Finding(
                    code="install.custom_command",
                    title=f"setup.py in {version} adds custom build or install commands",
                    severity=Severity.MEDIUM,
                    confidence=Confidence.LOW,
                    evidence=(proof,),
                )
            )
    old_backend = _build_backend(before.get("pyproject.toml"))
    new_backend = _build_backend(after.get("pyproject.toml"))
    if new_backend is not None and old_backend is not None and new_backend != old_backend:
        in_tree = new_backend[1] is not None and old_backend[1] is None
        findings.append(
            Finding(
                code="install.build_backend_changed",
                title=(
                    f"{version} builds with code shipped inside the package itself"
                    if in_tree
                    else f"{version} changes its build backend"
                ),
                severity=Severity.MEDIUM,
                confidence=Confidence.MEDIUM if in_tree else Confidence.LOW,
                evidence=(proof,),
            )
        )
    return findings


def _build_backend(member: Member | None) -> tuple[str | None, str | None] | None:
    """(build-backend, backend-path) from pyproject.toml, parsed safely as data."""
    if member is None or member.text is None:
        return None
    try:
        system = tomllib.loads(member.text).get("build-system", {})
    except tomllib.TOMLDecodeError:
        return None
    if not isinstance(system, dict):
        return None
    backend = system.get("build-backend")
    path = system.get("backend-path")
    return (
        backend if isinstance(backend, str) else None,
        ",".join(map(str, path)) if isinstance(path, list) else None,
    )


# --- Results --------------------------------------------------------------------------------


def _skipped(reason: str) -> CheckResult[DiffReport]:
    return CheckResult(check=CHECK, status=CheckStatus.SKIPPED, reason=reason)


def _inconclusive(reason: str) -> CheckResult[DiffReport]:
    return CheckResult(check=CHECK, status=CheckStatus.INCONCLUSIVE, reason=reason[:1000])


# --- Small helpers --------------------------------------------------------------------------


def _keep(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.endswith(".pth") or name in KEPT_FILES or name in CUSTOMIZE_MODULES


def _keep_with_python(path: str) -> bool:
    return _keep(path) or path.endswith(".py")


def _old_python(
    old: ArchiveContents, new: ArchiveContents, to_artifact: ArtifactInfo
) -> dict[str, str]:
    """Old text of the Python files that are in both releases but differ."""
    wheel = to_artifact.package_type == "wheel"
    before, after = _manifest(old, wheel), _manifest(new, wheel)
    return {
        _clean(path): member.text
        for path, member in before.items()
        if path.endswith(".py")
        and member.text is not None
        and path in after
        and after[path].sha256 != member.sha256
    }


def _suspicious(code: str) -> list[str]:
    return [label for label, pattern in SUSPICIOUS_CODE.items() if pattern.search(code)]


def _text(member: Member | None) -> str | None:
    return member.text if member is not None else None


def _clean(path: str) -> str:
    # Paths are chosen by the package author: drop control and formatting characters, cap length.
    return UntrustedContent.wrap(path, source="path", max_chars=PATH_CHARS).text
