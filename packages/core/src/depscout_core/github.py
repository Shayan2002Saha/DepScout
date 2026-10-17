"""A minimal, rate-limit-aware GitHub client: just enough to list a repository's tags.

Anonymous access allows 60 requests an hour. Each repository's tags are fetched at most
once an hour (cached), a listing stops as soon as the caller has what it needs, and an
optional token (the server's own, never a client's) raises the limit to 5,000 an hour.
"""

import json
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from depscout_core._cache import TTLCache
from depscout_core.http import HttpFetcher, InvalidResponseError

API_HOST = "api.github.com"
PAGE_SIZE = 100
MAX_TAG_PAGES = 3
MAX_PAGE_BYTES = 2 * 1024 * 1024

# GitHub owner and repository names: letters, digits, ".", "_" and "-" only. The repository
# usually comes from a package's author-written metadata, so it is validated before it can
# become part of a URL.
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


def github_token_from_env() -> str | None:
    """The server's optional token from ``GITHUB_TOKEN``. Public repos need no permissions."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    return token or None


@dataclass(frozen=True)
class TagList:
    """Tag names from one repository, newest listing order first."""

    url: str
    retrieved_at: datetime
    names: tuple[str, ...]
    complete: bool  # True if every tag was read; False if the listing stopped early


class GitHubClient:
    def __init__(
        self,
        fetcher: HttpFetcher,
        *,
        token: str | None = None,
        cache_ttl: float = 3600.0,
        cache_entries: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetcher = fetcher
        self._headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            self._headers["Authorization"] = f"Bearer {token}"
        self._cache: TTLCache[str, TagList] = TTLCache(
            ttl=cache_ttl, max_entries=cache_entries, clock=clock
        )

    async def list_tags(
        self,
        owner: str,
        repo: str,
        *,
        enough: Callable[[Sequence[str]], bool] = lambda names: False,
    ) -> TagList:
        """Read tag names page by page until ``enough(names)`` is true, the tags run out, or
        ``MAX_TAG_PAGES`` pages have been read. Usually that is a single request.

        Raises ``ValueError`` for an invalid owner or repo, and ``FetchError`` on failure.
        """
        if not (_NAME.match(owner) and _NAME.match(repo)) or ".." in f"{owner}/{repo}":
            raise ValueError(f"not a valid GitHub repository: {owner!r}/{repo!r}")
        base = f"https://{API_HOST}/repos/{owner}/{repo}/tags?per_page={PAGE_SIZE}"
        cached = self._cache.get(base.lower())
        if cached is not None and (cached.complete or enough(cached.names)):
            return cached

        names: list[str] = []
        complete = False
        retrieved_at = datetime.now(UTC)
        for page in range(1, MAX_TAG_PAGES + 1):
            fetched = await self._fetcher.get_bytes(
                f"{base}&page={page}",
                allowed_hosts=frozenset({API_HOST}),
                max_bytes=MAX_PAGE_BYTES,
                headers=self._headers,
            )
            page_names = _tag_names(fetched.content, fetched.url)
            names.extend(page_names)
            if len(page_names) < PAGE_SIZE:
                complete = True
                break
            if enough(names):
                break

        tags = TagList(base, retrieved_at, tuple(names), complete)
        self._cache.set(base.lower(), tags)
        return tags


def _tag_names(content: bytes, url: str) -> list[str]:
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise InvalidResponseError(url, "response is not valid JSON") from exc
    if not isinstance(data, list):
        raise InvalidResponseError(url, "expected a JSON list of tags")
    names = [item.get("name") for item in data if isinstance(item, dict)]
    return [name[:200] for name in names if isinstance(name, str) and name]
