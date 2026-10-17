import json
from pathlib import Path

import httpx
import pytest
from core_testing import FakeSleep, ScriptedServer

from depscout_core.http import DisallowedURLError, InvalidResponseError, NotFoundError
from depscout_core.registry.pypi import PyPIClient

pytestmark = pytest.mark.anyio


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def json_response(data: object) -> httpx.Response:
    return httpx.Response(200, content=json.dumps(data).encode())


PROJECT = {"info": {"name": "Foo-Bar", "version": "1.0"}, "releases": {"1.0": []}}


async def test_project_lookup_uses_normalized_name() -> None:
    server = ScriptedServer(json_response(PROJECT))
    async with server.fetcher(FakeSleep()) as fetcher:
        document = await PyPIClient(fetcher).get_project("Foo_Bar")
    assert str(server.requests[0].url) == "https://pypi.org/pypi/foo-bar/json"
    assert document.data["info"]["name"] == "Foo-Bar"
    assert document.url == "https://pypi.org/pypi/foo-bar/json"
    assert document.retrieved_at.tzinfo is not None


async def test_release_lookup_uses_normalized_version() -> None:
    server = ScriptedServer(json_response(PROJECT))
    async with server.fetcher(FakeSleep()) as fetcher:
        await PyPIClient(fetcher).get_release("foo-bar", "1.0RC1")
    assert str(server.requests[0].url) == "https://pypi.org/pypi/foo-bar/1.0rc1/json"


@pytest.mark.parametrize(("name", "version"), [("../admin", "1.0"), ("pkg", "1.0/../../x")])
async def test_invalid_input_is_rejected_before_any_request(name: str, version: str) -> None:
    server = ScriptedServer()
    async with server.fetcher(FakeSleep()) as fetcher:
        with pytest.raises(ValueError):
            await PyPIClient(fetcher).get_release(name, version)
    assert server.requests == []


async def test_unknown_project_is_not_found() -> None:
    server = ScriptedServer(httpx.Response(404, content=b'{"message": "Not Found"}'))
    async with server.fetcher(FakeSleep()) as fetcher:
        with pytest.raises(NotFoundError):
            await PyPIClient(fetcher).get_project("does-not-exist")


@pytest.mark.parametrize("body", [b"<html>maintenance</html>", b"[1, 2, 3]", b"\xff\xfe"])
async def test_non_object_json_is_invalid(body: bytes) -> None:
    server = ScriptedServer(httpx.Response(200, content=body))
    async with server.fetcher(FakeSleep()) as fetcher:
        with pytest.raises(InvalidResponseError):
            await PyPIClient(fetcher).get_project("pkg")


# --- Cache ----------------------------------------------------------------------------------


async def test_repeat_lookups_are_served_from_cache_until_expiry() -> None:
    clock = FakeClock()
    server = ScriptedServer(json_response(PROJECT), json_response(PROJECT))
    async with server.fetcher(FakeSleep()) as fetcher:
        client = PyPIClient(fetcher, cache_ttl=300, clock=clock)
        first = await client.get_project("pkg")
        assert await client.get_project("PKG") is first  # same normalized URL, no request
        assert len(server.requests) == 1
        clock.now = 301
        await client.get_project("pkg")
    assert len(server.requests) == 2


async def test_failures_are_not_cached() -> None:
    server = ScriptedServer(httpx.Response(404), json_response(PROJECT))
    async with server.fetcher(FakeSleep()) as fetcher:
        client = PyPIClient(fetcher)
        with pytest.raises(NotFoundError):
            await client.get_project("pkg")
        assert (await client.get_project("pkg")).data["info"]["version"] == "1.0"


# --- Downloads ------------------------------------------------------------------------------


async def test_download_only_from_pypi_file_host(tmp_path: Path) -> None:
    server = ScriptedServer(httpx.Response(200, content=b"data"))
    async with server.fetcher(FakeSleep()) as fetcher:
        client = PyPIClient(fetcher)
        with pytest.raises(DisallowedURLError):
            await client.download_file("https://evil.example.net/pkg.whl", tmp_path / "a")
        result = await client.download_file(
            "https://files.pythonhosted.org/packages/ab/cd/pkg-1.0-py3-none-any.whl",
            tmp_path / "b",
        )
    assert result.size == 4
    assert len(server.requests) == 1


# --- Attestation lookups --------------------------------------------------------------------


async def test_simple_index_asks_for_json() -> None:
    server = ScriptedServer(json_response({"files": []}))
    async with server.fetcher(FakeSleep()) as fetcher:
        await PyPIClient(fetcher).get_simple_index("Foo_Bar")
    request = server.requests[0]
    assert str(request.url) == "https://pypi.org/simple/foo-bar/"
    assert request.headers["accept"] == "application/vnd.pypi.simple.v1+json"


@pytest.mark.parametrize(
    "url",
    ["https://pypi.org/pypi/x/json", "https://evil.example.net/integrity/x/1/f/provenance"],
)
async def test_provenance_only_from_pypi_integrity_urls(url: str) -> None:
    server = ScriptedServer()
    async with server.fetcher(FakeSleep()) as fetcher:
        with pytest.raises(DisallowedURLError):
            await PyPIClient(fetcher).get_provenance(url)
    assert server.requests == []
