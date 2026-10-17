"""Hardened outbound HTTP for every DepScout check.

All network access goes through ``HttpFetcher`` so the same protections apply everywhere:
HTTPS only, an allow-list of hosts that is re-checked on every redirect, explicit timeouts,
bounded retries with backoff, and a hard cap on response size. httpx exceptions never escape:
callers only ever see a ``FetchError`` subclass carrying a readable ``reason``.
"""

import asyncio
import hashlib
import json
import random
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import BinaryIO, Protocol, Self

import httpx

from depscout_core import __version__

DEFAULT_USER_AGENT = f"DepScout/{__version__} (+https://github.com/Shayan2002Saha/DepScout)"

# Server errors that are usually temporary and worth retrying.
RETRYABLE_STATUSES = frozenset({500, 502, 503, 504})


class FetchError(Exception):
    """Base class for every outbound request failure. ``reason`` is safe to show to users."""

    retryable: bool = False

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{reason} ({url})")
        self.url = url
        self.reason = reason


class NotFoundError(FetchError):
    """The resource does not exist (HTTP 404 or 410)."""


class RateLimitedError(FetchError):
    """The server asked us to slow down (HTTP 429)."""

    retryable = True

    def __init__(self, url: str, reason: str, *, retry_after: float | None) -> None:
        super().__init__(url, reason)
        self.retry_after = retry_after


class FetchTimeoutError(FetchError):
    """Connecting or reading took longer than the configured timeout."""

    retryable = True


class NetworkError(FetchError):
    """The connection failed (DNS, refused connection, TLS error and similar)."""

    retryable = True


class UpstreamError(FetchError):
    """The server answered with an unexpected HTTP status."""

    def __init__(self, url: str, status_code: int) -> None:
        super().__init__(url, f"unexpected HTTP status {status_code}")
        self.status_code = status_code
        self.retryable = status_code in RETRYABLE_STATUSES


class ResponseTooLargeError(FetchError):
    """The response was bigger than the caller's limit; reading stopped at the limit."""


class InvalidResponseError(FetchError):
    """The response could not be used (bad redirect, bad encoding, wrong format)."""


class DisallowedURLError(FetchError):
    """The URL is not HTTPS or points at a host the caller did not allow."""


@dataclass(frozen=True)
class HttpConfig:
    """Timeouts and retry limits for outbound requests. Times are in seconds."""

    connect_timeout: float = 5.0
    read_timeout: float = 15.0
    max_attempts: int = 3
    backoff_base: float = 0.5
    backoff_cap: float = 8.0
    max_retry_after: float = 10.0
    max_redirects: int = 3
    user_agent: str = DEFAULT_USER_AGENT


@dataclass(frozen=True)
class FetchedBytes:
    url: str
    content: bytes
    retrieved_at: datetime


@dataclass(frozen=True)
class DownloadedFile:
    url: str
    path: Path
    size: int
    sha256: str
    retrieved_at: datetime


class _Sink(Protocol):
    def write(self, chunk: bytes) -> None: ...


class _MemorySink:
    def __init__(self) -> None:
        self.parts: list[bytes] = []

    def write(self, chunk: bytes) -> None:
        self.parts.append(chunk)


class _FileSink:
    def __init__(self, handle: BinaryIO) -> None:
        self.handle = handle
        self.digest = hashlib.sha256()
        self.size = 0

    def write(self, chunk: bytes) -> None:
        self.handle.write(chunk)
        self.digest.update(chunk)
        self.size += len(chunk)


class HttpFetcher:
    """Makes GET requests with DepScout's safety limits applied.

    ``transport`` and ``sleep`` can be replaced in tests so no real network or waiting
    is involved.
    """

    def __init__(
        self,
        *,
        config: HttpConfig | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._config = config or HttpConfig()
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._config.read_timeout, connect=self._config.connect_timeout),
            headers={"User-Agent": self._config.user_agent},
            follow_redirects=False,  # redirects are followed by hand so each hop is checked
            transport=transport,
        )
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def get_bytes(
        self,
        url: str,
        *,
        allowed_hosts: frozenset[str],
        max_bytes: int,
        headers: Mapping[str, str] | None = None,
    ) -> FetchedBytes:
        """Fetch ``url`` into memory, failing if the body exceeds ``max_bytes``.

        ``headers`` are sent on every hop; redirects can only reach ``allowed_hosts``, so a
        credential in them never leaves those hosts.
        """

        async def attempt() -> FetchedBytes:
            sink = _MemorySink()
            final_url = await self._stream(url, allowed_hosts, max_bytes, sink, headers)
            return FetchedBytes(final_url, b"".join(sink.parts), datetime.now(UTC))

        return await self._with_retries(attempt)

    async def post_json(
        self,
        url: str,
        payload: object,
        *,
        allowed_hosts: frozenset[str],
        max_bytes: int,
    ) -> FetchedBytes:
        """POST ``payload`` as JSON and read the reply into memory.

        Only for read-only query APIs (such as OSV), so retrying is safe. Redirects are
        refused: a query API has no reason to send its POST somewhere else.
        """
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}

        async def attempt() -> FetchedBytes:
            sink = _MemorySink()
            final_url = await self._stream(
                url, allowed_hosts, max_bytes, sink, headers, method="POST", content=body
            )
            return FetchedBytes(final_url, b"".join(sink.parts), datetime.now(UTC))

        return await self._with_retries(attempt)

    async def download(
        self, url: str, dest: Path, *, allowed_hosts: frozenset[str], max_bytes: int
    ) -> DownloadedFile:
        """Stream ``url`` into the new file ``dest``, computing its SHA-256 on the way.

        ``dest`` must not exist yet. On any failure the partial file is deleted.
        """
        if dest.exists():
            raise ValueError(f"refusing to overwrite existing file {dest}")

        async def attempt() -> DownloadedFile:
            with dest.open("wb") as handle:
                sink = _FileSink(handle)
                final_url = await self._stream(url, allowed_hosts, max_bytes, sink)
            return DownloadedFile(
                final_url, dest, sink.size, sink.digest.hexdigest(), datetime.now(UTC)
            )

        try:
            return await self._with_retries(attempt)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise

    async def _with_retries[T](self, attempt: Callable[[], Awaitable[T]]) -> T:
        for number in range(1, self._config.max_attempts + 1):
            try:
                return await attempt()
            except FetchError as error:
                delay = self._retry_delay(error, number)
                if delay is None:
                    raise
            await self._sleep(delay)
        raise AssertionError("unreachable: the last attempt either returns or raises")

    def _retry_delay(self, error: FetchError, number: int) -> float | None:
        """Seconds to wait before the next attempt, or None if we should give up now."""
        config = self._config
        if not error.retryable or number >= config.max_attempts:
            return None
        if isinstance(error, RateLimitedError) and error.retry_after is not None:
            # Honour the server's request, but don't let it stall a check for long.
            return error.retry_after if error.retry_after <= config.max_retry_after else None
        backoff = min(config.backoff_cap, config.backoff_base * 2.0 ** (number - 1))
        # Random jitter spreads retries out; it is not used for anything security-related.
        return backoff * random.uniform(0.5, 1.0)  # noqa: S311

    async def _stream(
        self,
        url: str,
        allowed_hosts: frozenset[str],
        max_bytes: int,
        sink: _Sink,
        headers: Mapping[str, str] | None = None,
        *,
        method: str = "GET",
        content: bytes | None = None,
    ) -> str:
        current = url
        for _ in range(self._config.max_redirects + 1):
            _check_url(current, allowed_hosts)
            try:
                async with self._client.stream(
                    method, current, headers=headers, content=content
                ) as response:
                    if response.is_redirect and method != "GET":
                        raise InvalidResponseError(current, f"unexpected redirect for {method}")
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise InvalidResponseError(current, "redirect without a location")
                        current = str(response.url.join(location))
                        continue
                    _raise_for_status(response)
                    await _read_capped(response, max_bytes, sink)
                    return str(response.url)
            except httpx.TimeoutException as exc:
                raise FetchTimeoutError(current, "request timed out") from exc
            except httpx.DecodingError as exc:
                raise InvalidResponseError(current, "response body could not be decoded") from exc
            except httpx.HTTPError as exc:
                raise NetworkError(current, f"network error ({type(exc).__name__})") from exc
        raise InvalidResponseError(url, f"more than {self._config.max_redirects} redirects")


def _check_url(url: str, allowed_hosts: frozenset[str]) -> None:
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise DisallowedURLError(url, "malformed URL") from exc
    if parsed.scheme != "https":
        raise DisallowedURLError(url, "only https URLs are allowed")
    if parsed.host not in allowed_hosts:
        raise DisallowedURLError(url, f"host {parsed.host!r} is not allowed")
    if parsed.port not in (None, 443):
        raise DisallowedURLError(url, "only the default https port is allowed")


def _raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if 200 <= status < 300:
        return
    url = str(response.url)
    if status in (404, 410):
        raise NotFoundError(url, f"not found (HTTP {status})")
    if status == 429 or (status == 403 and _is_rate_limit_403(response)):
        raise RateLimitedError(
            url,
            f"rate limited by the server (HTTP {status})",
            retry_after=_retry_after(response),
        )
    raise UpstreamError(url, status)


def _is_rate_limit_403(response: httpx.Response) -> bool:
    # GitHub signals an exhausted rate limit with 403 rather than 429: either no requests
    # remaining (primary limit) or a Retry-After header (secondary, anti-abuse limit).
    return response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds until the server will accept requests again, if it says."""
    from_header = _parse_retry_after(response.headers.get("retry-after"))
    if from_header is not None:
        return from_header
    reset = response.headers.get("x-ratelimit-reset", "")
    if reset.isdigit():
        return max(0.0, int(reset) - datetime.now(UTC).timestamp())
    return None


async def _read_capped(response: httpx.Response, max_bytes: int, sink: _Sink) -> None:
    url = str(response.url)
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes:
        raise ResponseTooLargeError(url, f"response is {declared} bytes, limit is {max_bytes}")
    total = 0
    # aiter_bytes yields decompressed data, so the cap also stops compression bombs.
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise ResponseTooLargeError(url, f"response exceeds the {max_bytes}-byte limit")
        sink.write(chunk)


def _parse_retry_after(value: str | None) -> float | None:
    """Read a Retry-After header: either a number of seconds or an HTTP date."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())
