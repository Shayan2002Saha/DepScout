"""Test helpers shared by the core test modules: a scripted fake server and a fake sleep."""

import hashlib
import io
import json
import os
import tarfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from depscout_core.analysis.guarddog import GuardDogScanner
from depscout_core.http import HttpConfig, HttpFetcher

# Where `uv sync --project tools/scanners` puts GuardDog in a checkout of this repository.
REPO_GUARDDOG = Path(__file__).resolve().parents[3] / "tools/scanners/.venv/bin/guarddog"

# A scripted step: a ready response, or a function that builds one (or raises) per request.
Step = httpx.Response | Callable[[httpx.Request], httpx.Response]


class FakeSleep:
    """Records requested waits instead of sleeping, so retry tests run instantly."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


class ScriptedServer:
    """A fake server that answers requests from a fixed script and records them."""

    def __init__(self, *steps: Step) -> None:
        self._steps = list(steps)
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self._steps:
            raise AssertionError(f"unexpected extra request to {request.url}")
        step = self._steps.pop(0)
        return step(request) if callable(step) else step

    def fetcher(self, sleep: FakeSleep, config: HttpConfig | None = None) -> HttpFetcher:
        return HttpFetcher(config=config, transport=httpx.MockTransport(self.handle), sleep=sleep)


def raises(exc_type: type[httpx.TransportError]) -> Callable[[httpx.Request], httpx.Response]:
    def step(request: httpx.Request) -> httpx.Response:
        raise exc_type("simulated failure", request=request)

    return step


class RoutedServer:
    """A fake server that answers by exact URL (including the query) and records requests."""

    def __init__(self, routes: dict[str, Step]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.routes.get(str(request.url))
        if step is None:
            raise AssertionError(f"unexpected request to {request.url}")
        return step(request) if callable(step) else step

    def fetcher(self, sleep: FakeSleep, config: HttpConfig | None = None) -> HttpFetcher:
        return HttpFetcher(config=config, transport=httpx.MockTransport(self.handle), sleep=sleep)

    def hits(self, host: str) -> int:
        return sum(1 for request in self.requests if request.url.host == host)


# --- Fake PyPI releases ----------------------------------------------------------------------
# Real wheels and sdists built in memory, served with matching PyPI metadata and digests.

PROJECT_URL = "https://pypi.org/pypi/demo/json"
FILES = "https://files.pythonhosted.org/packages/demo"


def wheel(
    version: str, files: dict[str, bytes], entry_points: str | None = None, *, name: str = "demo"
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, data in files.items():
            zf.writestr(path, data)
        info = f"{name}-{version}.dist-info"
        zf.writestr(f"{info}/METADATA", f"Name: {name}\nVersion: {version}\n")
        if entry_points is not None:
            zf.writestr(f"{info}/entry_points.txt", entry_points)
    return buffer.getvalue()


def sdist(version: str, files: dict[str, bytes], *, name: str = "demo") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        for path, data in {"PKG-INFO": f"Version: {version}\n".encode(), **files}.items():
            info = tarfile.TarInfo(f"{name}-{version}/{path}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@dataclass
class Artifact:
    data: bytes
    kind: str = "wheel"  # or "sdist"
    tag: str = "py3-none-any"
    declared_sha: str | None = None  # what PyPI claims, if different from the real digest
    declared_size: int | None = None

    def filename(self, version: str, name: str = "demo") -> str:
        return (
            f"{name}-{version}-{self.tag}.whl"
            if self.kind == "wheel"
            else f"{name}-{version}.tar.gz"
        )


@dataclass
class Release:
    version: str
    artifacts: list[Artifact]
    yanked: bool = False


@dataclass
class Scenario:
    releases: list[Release]
    overrides: dict[str, Step] = field(default_factory=dict)
    name: str = "demo"

    def routes(self) -> dict[str, Step]:
        routes: dict[str, Step] = {}
        releases: dict[str, list[dict[str, object]]] = {}
        for day, release in enumerate(self.releases, start=1):
            entries: list[dict[str, object]] = []
            for artifact in release.artifacts:
                filename = artifact.filename(release.version, self.name)
                url = f"https://files.pythonhosted.org/packages/{self.name}/{filename}"
                entries.append(
                    {
                        "filename": filename,
                        "packagetype": "bdist_wheel" if artifact.kind == "wheel" else "sdist",
                        "size": artifact.declared_size or len(artifact.data),
                        "digests": {
                            "sha256": artifact.declared_sha
                            or hashlib.sha256(artifact.data).hexdigest()
                        },
                        "upload_time_iso_8601": f"2026-01-{day:02d}T00:00:00Z",
                        "url": url,
                        "yanked": release.yanked,
                    }
                )
                routes[url] = httpx.Response(200, content=artifact.data)
            releases[release.version] = entries
        project = {
            "info": {"name": self.name, "version": self.releases[-1].version},
            "releases": releases,
        }
        routes[f"https://pypi.org/pypi/{self.name}/json"] = httpx.Response(
            200, content=json.dumps(project).encode()
        )
        routes.update(self.overrides)
        return routes


def require_real_guarddog() -> GuardDogScanner:
    """The real GuardDog scanner, for tests marked ``guarddog``.

    Skips the test when it isn't installed, except where DEPSCOUT_REQUIRE_GUARDDOG=1 (as in
    CI), where a missing scanner fails the test instead of silently skipping it.
    """
    scanner = GuardDogScanner.locate()
    if scanner is None and REPO_GUARDDOG.is_file():
        scanner = GuardDogScanner(executable=REPO_GUARDDOG)
    if scanner is None:
        message = "GuardDog not installed: run `uv sync --project tools/scanners`"
        if os.environ.get("DEPSCOUT_REQUIRE_GUARDDOG") == "1":
            pytest.fail(message)
        pytest.skip(message)
    return scanner
