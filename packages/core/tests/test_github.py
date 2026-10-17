import json
import time
from collections.abc import Callable, Sequence

import httpx
import pytest
from core_testing import FakeSleep, ScriptedServer

from depscout_core.github import GitHubClient, github_token_from_env
from depscout_core.http import RateLimitedError

pytestmark = pytest.mark.anyio


def tags_page(count: int, start: int = 0) -> httpx.Response:
    return httpx.Response(
        200, content=json.dumps([{"name": f"v1.{i}"} for i in range(start, start + count)]).encode()
    )


async def test_token_is_sent_only_when_configured() -> None:
    server = ScriptedServer(tags_page(3), tags_page(3))
    async with server.fetcher(FakeSleep()) as fetcher:
        await GitHubClient(fetcher).list_tags("o", "r")
        await GitHubClient(fetcher, token="secret-token").list_tags("o", "r")  # noqa: S106 (fake)
    assert "authorization" not in server.requests[0].headers
    assert server.requests[1].headers["authorization"] == "Bearer secret-token"


async def test_short_page_means_all_tags_were_read() -> None:
    server = ScriptedServer(tags_page(3))
    async with server.fetcher(FakeSleep()) as fetcher:
        tags = await GitHubClient(fetcher).list_tags("o", "r")
    assert tags.names == ("v1.0", "v1.1", "v1.2")
    assert tags.complete is True
    assert (
        str(server.requests[0].url) == "https://api.github.com/repos/o/r/tags?per_page=100&page=1"
    )


async def test_listing_stops_as_soon_as_caller_has_enough() -> None:
    server = ScriptedServer(tags_page(100))
    async with server.fetcher(FakeSleep()) as fetcher:
        tags = await GitHubClient(fetcher).list_tags("o", "r", enough=lambda names: "v1.5" in names)
    assert len(server.requests) == 1
    assert tags.complete is False


async def test_listing_reads_at_most_three_pages() -> None:
    server = ScriptedServer(tags_page(100), tags_page(100, 100), tags_page(100, 200))
    async with server.fetcher(FakeSleep()) as fetcher:
        tags = await GitHubClient(fetcher).list_tags("o", "r")
    assert len(server.requests) == 3
    assert len(tags.names) == 300 and tags.complete is False


async def test_tags_are_cached_per_repository() -> None:
    server = ScriptedServer(tags_page(3))
    async with server.fetcher(FakeSleep()) as fetcher:
        client = GitHubClient(fetcher)
        first = await client.list_tags("Owner", "Repo")
        assert await client.list_tags("owner", "repo") is first
    assert len(server.requests) == 1


async def test_incomplete_cached_listing_is_refetched_when_not_enough() -> None:
    server = ScriptedServer(tags_page(100), tags_page(100), tags_page(5, 100))

    def needs(tag: str) -> Callable[[Sequence[str]], bool]:
        return lambda names: tag in names

    async with server.fetcher(FakeSleep()) as fetcher:
        client = GitHubClient(fetcher)
        await client.list_tags("o", "r", enough=needs("v1.1"))  # one page, stops early
        tags = await client.list_tags("o", "r", enough=needs("v1.102"))
    assert len(server.requests) == 3
    assert "v1.102" in tags.names


@pytest.mark.parametrize(
    ("owner", "repo"), [("o", "../r"), ("o/x", "r"), ("", "r"), ("o", "r?x=1"), ("..", "r")]
)
async def test_invalid_repository_names_never_reach_the_network(owner: str, repo: str) -> None:
    server = ScriptedServer()
    async with server.fetcher(FakeSleep()) as fetcher:
        with pytest.raises(ValueError):
            await GitHubClient(fetcher).list_tags(owner, repo)
    assert server.requests == []


async def test_exhausted_rate_limit_is_reported_without_waiting_an_hour() -> None:
    reset = str(int(time.time()) + 3600)
    server = ScriptedServer(
        httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset})
    )
    sleep = FakeSleep()
    async with server.fetcher(sleep) as fetcher:
        with pytest.raises(RateLimitedError) as caught:
            await GitHubClient(fetcher).list_tags("o", "r")
    assert caught.value.retry_after is not None and caught.value.retry_after > 3500
    assert sleep.calls == []
    assert len(server.requests) == 1


def test_token_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "  abc  ")
    assert github_token_from_env() == "abc"
    monkeypatch.setenv("GITHUB_TOKEN", "")
    assert github_token_from_env() is None
    monkeypatch.delenv("GITHUB_TOKEN")
    assert github_token_from_env() is None
