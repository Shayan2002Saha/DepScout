from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from core_testing import FakeSleep, ScriptedServer, raises

from depscout_core.http import (
    DEFAULT_USER_AGENT,
    DisallowedURLError,
    FetchError,
    FetchTimeoutError,
    HttpConfig,
    InvalidResponseError,
    NetworkError,
    NotFoundError,
    RateLimitedError,
    ResponseTooLargeError,
    UpstreamError,
)

pytestmark = pytest.mark.anyio

HOST = "example.org"
URL = f"https://{HOST}/data.json"
ALLOWED = frozenset({HOST})


async def get(
    server: ScriptedServer, sleep: FakeSleep, url: str = URL, max_bytes: int = 1000
) -> bytes:
    async with server.fetcher(sleep) as fetcher:
        fetched = await fetcher.get_bytes(url, allowed_hosts=ALLOWED, max_bytes=max_bytes)
    return fetched.content


async def slow_body(chunks: int, size: int) -> AsyncIterator[bytes]:
    for _ in range(chunks):
        yield b"x" * size


# --- Success and request shape -------------------------------------------------------------


async def test_success_returns_body_and_sends_user_agent() -> None:
    server, sleep = ScriptedServer(httpx.Response(200, content=b'{"ok": true}')), FakeSleep()
    assert await get(server, sleep) == b'{"ok": true}'
    assert server.requests[0].headers["user-agent"] == DEFAULT_USER_AGENT
    assert sleep.calls == []


# --- Errors that must not be retried -------------------------------------------------------


@pytest.mark.parametrize("status", [404, 410])
async def test_not_found_is_typed_and_not_retried(status: int) -> None:
    server, sleep = ScriptedServer(httpx.Response(status)), FakeSleep()
    with pytest.raises(NotFoundError) as caught:
        await get(server, sleep)
    assert len(server.requests) == 1
    assert "not found" in caught.value.reason


async def test_client_error_is_not_retried() -> None:
    server, sleep = ScriptedServer(httpx.Response(403)), FakeSleep()
    with pytest.raises(UpstreamError) as caught:
        await get(server, sleep)
    assert caught.value.status_code == 403
    assert len(server.requests) == 1


# --- Retries --------------------------------------------------------------------------------


async def test_server_error_is_retried_then_succeeds() -> None:
    server = ScriptedServer(httpx.Response(503), httpx.Response(200, content=b"ok"))
    sleep = FakeSleep()
    assert await get(server, sleep) == b"ok"
    assert len(server.requests) == 2
    assert len(sleep.calls) == 1 and 0 < sleep.calls[0] <= 0.5


async def test_retries_are_bounded() -> None:
    server = ScriptedServer(*(httpx.Response(502) for _ in range(3)))
    sleep = FakeSleep()
    with pytest.raises(UpstreamError):
        await get(server, sleep)
    assert len(server.requests) == HttpConfig().max_attempts == 3
    assert len(sleep.calls) == 2
    assert sleep.calls[1] <= 1.0  # second backoff step: 1s with up to 50% jitter off


async def test_timeouts_are_retried_then_reported() -> None:
    server = ScriptedServer(*(raises(httpx.ReadTimeout) for _ in range(3)))
    with pytest.raises(FetchTimeoutError) as caught:
        await get(server, FakeSleep())
    assert caught.value.reason == "request timed out"
    assert len(server.requests) == 3


async def test_connection_failures_become_network_errors() -> None:
    server = ScriptedServer(*(raises(httpx.ConnectError) for _ in range(3)))
    with pytest.raises(NetworkError, match="ConnectError"):
        await get(server, FakeSleep())


async def test_rate_limit_honours_short_retry_after() -> None:
    server = ScriptedServer(
        httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200, content=b"ok")
    )
    sleep = FakeSleep()
    assert await get(server, sleep) == b"ok"
    assert sleep.calls == [2.0]


async def test_rate_limit_with_long_retry_after_gives_up_immediately() -> None:
    server, sleep = (
        ScriptedServer(httpx.Response(429, headers={"Retry-After": "3600"})),
        FakeSleep(),
    )
    with pytest.raises(RateLimitedError) as caught:
        await get(server, sleep)
    assert caught.value.retry_after == 3600.0
    assert len(server.requests) == 1
    assert sleep.calls == []


# --- Size limits ----------------------------------------------------------------------------


async def test_declared_oversize_response_is_rejected() -> None:
    server = ScriptedServer(httpx.Response(200, content=b"x" * 2000))
    with pytest.raises(ResponseTooLargeError, match="limit is 1000"):
        await get(server, FakeSleep(), max_bytes=1000)


async def test_undeclared_oversize_stream_is_cut_off() -> None:
    # No Content-Length header: the cap must still stop reading part-way through.
    server = ScriptedServer(httpx.Response(200, content=slow_body(chunks=50, size=100)))
    with pytest.raises(ResponseTooLargeError, match="exceeds"):
        await get(server, FakeSleep(), max_bytes=1000)


# --- URL and redirect safety ----------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        f"http://{HOST}/data.json",
        "https://evil.example.net/data.json",
        f"https://{HOST}:8443/data.json",
        "https://[not a url",
    ],
)
async def test_disallowed_urls_never_reach_the_network(url: str) -> None:
    server = ScriptedServer()
    with pytest.raises(DisallowedURLError):
        await get(server, FakeSleep(), url=url)
    assert server.requests == []


async def test_same_host_redirect_is_followed() -> None:
    server = ScriptedServer(
        httpx.Response(301, headers={"Location": "/moved.json"}),
        httpx.Response(200, content=b"moved"),
    )
    assert await get(server, FakeSleep()) == b"moved"
    assert str(server.requests[1].url) == f"https://{HOST}/moved.json"


async def test_redirect_to_another_host_is_refused_before_following() -> None:
    server = ScriptedServer(
        httpx.Response(302, headers={"Location": "https://evil.example.net/steal"})
    )
    with pytest.raises(DisallowedURLError, match=r"evil\.example\.net"):
        await get(server, FakeSleep())
    assert len(server.requests) == 1  # the other host was never contacted


async def test_redirect_loops_are_bounded() -> None:
    server = ScriptedServer(
        *(httpx.Response(302, headers={"Location": "/again"}) for _ in range(4))
    )
    with pytest.raises(InvalidResponseError, match="redirects"):
        await get(server, FakeSleep())


# --- Downloads ------------------------------------------------------------------------------


async def test_download_writes_file_and_hashes_it(tmp_path: Path) -> None:
    import hashlib

    body = b"wheel contents"
    server, dest = ScriptedServer(httpx.Response(200, content=body)), tmp_path / "pkg.whl"
    async with server.fetcher(FakeSleep()) as fetcher:
        result = await fetcher.download(URL, dest, allowed_hosts=ALLOWED, max_bytes=1000)
    assert dest.read_bytes() == body
    assert result.size == len(body)
    assert result.sha256 == hashlib.sha256(body).hexdigest()


async def test_failed_download_leaves_no_partial_file(tmp_path: Path) -> None:
    server = ScriptedServer(httpx.Response(200, content=slow_body(chunks=50, size=100)))
    dest = tmp_path / "pkg.whl"
    async with server.fetcher(FakeSleep()) as fetcher:
        with pytest.raises(ResponseTooLargeError):
            await fetcher.download(URL, dest, allowed_hosts=ALLOWED, max_bytes=1000)
    assert not dest.exists()


async def test_download_refuses_to_overwrite(tmp_path: Path) -> None:
    dest = tmp_path / "existing"
    dest.write_bytes(b"keep me")
    async with ScriptedServer().fetcher(FakeSleep()) as fetcher:
        with pytest.raises(ValueError, match="overwrite"):
            await fetcher.download(URL, dest, allowed_hosts=ALLOWED, max_bytes=1000)
    assert dest.read_bytes() == b"keep me"


# --- No raw httpx errors escape -------------------------------------------------------------


@pytest.mark.parametrize(
    "exc_type", [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError, httpx.ReadError]
)
async def test_transport_errors_are_always_wrapped(exc_type: type[httpx.TransportError]) -> None:
    server = ScriptedServer(*(raises(exc_type) for _ in range(3)))
    with pytest.raises(FetchError) as caught:
        await get(server, FakeSleep())
    assert not isinstance(caught.value, httpx.HTTPError)
    assert caught.value.reason


# --- GitHub-style rate limits ---------------------------------------------------------------


async def test_403_with_short_retry_after_is_treated_as_rate_limit_and_retried() -> None:
    server = ScriptedServer(
        httpx.Response(403, headers={"Retry-After": "1"}), httpx.Response(200, content=b"ok")
    )
    sleep = FakeSleep()
    assert await get(server, sleep) == b"ok"
    assert sleep.calls == [1.0]


async def test_plain_403_is_still_a_permanent_error() -> None:
    server = ScriptedServer(httpx.Response(403, headers={"x-ratelimit-remaining": "42"}))
    with pytest.raises(UpstreamError):
        await get(server, FakeSleep())
    assert len(server.requests) == 1


# --- POST (query APIs) ----------------------------------------------------------------------


async def test_post_json_sends_json_and_refuses_redirects() -> None:
    server = ScriptedServer(
        httpx.Response(200, content=b"{}"), httpx.Response(307, headers={"Location": "/elsewhere"})
    )
    async with server.fetcher(FakeSleep()) as fetcher:
        fetched = await fetcher.post_json(URL, {"q": 1}, allowed_hosts=ALLOWED, max_bytes=1000)
        with pytest.raises(InvalidResponseError, match="redirect for POST"):
            await fetcher.post_json(URL, {"q": 1}, allowed_hosts=ALLOWED, max_bytes=1000)
    assert fetched.content == b"{}"
    assert server.requests[0].content == b'{"q": 1}'
    assert len(server.requests) == 2  # the redirect target was never contacted
