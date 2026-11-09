"""Client for the PyPI JSON API and the package files it links to.

Everything returned here is raw registry data, written in part by package authors. Checks
built on this client must wrap any free text they pass on in ``UntrustedContent``.
"""

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from depscout_core._cache import TTLCache
from depscout_core.http import (
    DisallowedURLError,
    DownloadedFile,
    HttpFetcher,
    InvalidResponseError,
)
from depscout_core.models import normalize_name, normalize_version
from depscout_core.registry.release_cache import ReleaseCache

PYPI_HOST = "pypi.org"
FILES_HOST = "files.pythonhosted.org"
# PEP 691: the JSON form of PyPI's "simple" index, which lists every file of every release
# and, per file, a link to its attestations (PEP 740) if it has any.
SIMPLE_JSON = "application/vnd.pypi.simple.v1+json"
INTEGRITY_PREFIX = f"https://{PYPI_HOST}/integrity/"

# Django's full project document is about 0.6 MB; 20 MB leaves room for the largest projects.
MAX_JSON_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_ARTIFACT_BYTES = 100 * 1024 * 1024


@dataclass(frozen=True)
class PyPIDocument:
    """A parsed PyPI JSON response, with where and when it was fetched (for evidence).

    ``data`` may be shared through the cache: treat it as read-only.
    """

    url: str
    retrieved_at: datetime
    data: Mapping[str, Any]


class PyPIClient:
    """Reads project and release metadata from PyPI and downloads release files.

    Errors surface as ``depscout_core.http.FetchError`` subclasses; an invalid name or
    version raises ``ValueError`` before any request is made.
    """

    def __init__(
        self,
        fetcher: HttpFetcher,
        *,
        cache_ttl: float = 300.0,
        cache_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
        releases: ReleaseCache | None = None,
    ) -> None:
        """``releases`` keeps downloaded release files for reuse (DS-44); None: no reuse."""
        self._fetcher = fetcher
        self.releases = releases
        self._cache: TTLCache[str, PyPIDocument] = TTLCache(
            ttl=cache_ttl, max_entries=cache_entries, clock=clock
        )

    async def get_project(self, name: str) -> PyPIDocument:
        """Project-level metadata and the file list of every release."""
        project = quote(normalize_name(name), safe="")
        return await self._get_json(f"https://{PYPI_HOST}/pypi/{project}/json")

    async def get_release(self, name: str, version: str) -> PyPIDocument:
        """Metadata and files for one release."""
        project = quote(normalize_name(name), safe="")
        release = quote(normalize_version(version), safe="")
        return await self._get_json(f"https://{PYPI_HOST}/pypi/{project}/{release}/json")

    async def get_simple_index(self, name: str) -> PyPIDocument:
        """Every file of every release, with a ``provenance`` link for attested files."""
        project = quote(normalize_name(name), safe="")
        return await self._get_json(
            f"https://{PYPI_HOST}/simple/{project}/", headers={"Accept": SIMPLE_JSON}
        )

    async def get_provenance(self, url: str) -> PyPIDocument:
        """The attestations for one file, from a ``provenance`` link in the simple index."""
        if not url.startswith(INTEGRITY_PREFIX):
            raise DisallowedURLError(url, "not a PyPI integrity (provenance) URL")
        return await self._get_json(url)

    async def download_file(
        self, url: str, dest: Path, *, max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES
    ) -> DownloadedFile:
        """Download a release file from PyPI's file host into ``dest`` (which must not exist)."""
        return await self._fetcher.download(
            url, dest, allowed_hosts=frozenset({FILES_HOST}), max_bytes=max_bytes
        )

    async def _get_json(self, url: str, *, headers: dict[str, str] | None = None) -> PyPIDocument:
        cached = self._cache.get(url)
        if cached is not None:
            return cached
        fetched = await self._fetcher.get_bytes(
            url, allowed_hosts=frozenset({PYPI_HOST}), max_bytes=MAX_JSON_BYTES, headers=headers
        )
        try:
            data = json.loads(fetched.content)
        except ValueError as exc:  # also covers bad UTF-8
            raise InvalidResponseError(url, "response is not valid JSON") from exc
        if not isinstance(data, dict):
            raise InvalidResponseError(url, "expected a JSON object")
        document = PyPIDocument(fetched.url, fetched.retrieved_at, data)
        self._cache.set(url, document)
        return document
