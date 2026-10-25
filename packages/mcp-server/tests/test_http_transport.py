"""The server over Streamable HTTP: settings, health, tools and jobs across stateless requests.

The in-process tests serve the real HTTP stack on a free port on 127.0.0.1, with the fake network
from test_server, so nothing leaves the machine. The last test starts ``depscout-mcp --http`` as a
separate process, as a container would.
"""

import asyncio
import os
import socket
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import httpx
import pytest
from fastmcp import Client
from mcp_testing import fake_services
from test_static_scan import fake_guarddog, guarddog_report

from depscout_mcp import __version__
from depscout_mcp.http_transport import MCP_PATH, HttpSettings, serve_http
from depscout_mcp.server import create_server

pytestmark = pytest.mark.anyio


def bound_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


async def wait_until_healthy(base_url: str) -> None:
    async with httpx.AsyncClient() as http:
        for _ in range(600):  # up to 30 seconds: a fresh process imports a lot
            try:
                if (await http.get(f"{base_url}/health")).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.05)
    raise AssertionError("the server never became healthy")


@asynccontextmanager
async def running(tmp_path: Path, allowed_hosts: tuple[str, ...] = ()) -> AsyncIterator[str]:
    """Serve over HTTP in this process; yields the base URL."""
    server = create_server(fake_services(fake_guarddog(tmp_path, guarddog_report([]))))
    sock = bound_socket()
    port = sock.getsockname()[1]
    settings = HttpSettings(port=port, allowed_hosts=allowed_hosts)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(serve_http, server, settings, [sock])
        base_url = f"http://127.0.0.1:{port}"
        await wait_until_healthy(base_url)
        try:
            yield base_url
        finally:
            tasks.cancel_scope.cancel()
    sock.close()


# --- Settings -------------------------------------------------------------------------------


def test_settings_default_to_localhost() -> None:
    assert HttpSettings.from_env({}) == HttpSettings(host="127.0.0.1", port=8000, allowed_hosts=())


def test_settings_come_from_the_environment() -> None:
    env = {
        "DEPSCOUT_HTTP_HOST": "10.0.0.5",
        "DEPSCOUT_HTTP_PORT": "9100",
        "DEPSCOUT_HTTP_ALLOWED_HOSTS": " depscout.example.org, mcp-server ,",
    }
    assert HttpSettings.from_env(env) == HttpSettings(
        host="10.0.0.5", port=9100, allowed_hosts=("depscout.example.org", "mcp-server")
    )


@pytest.mark.parametrize("port", ["eighty", "0", "70000"])
def test_a_bad_port_stops_the_server_from_starting(port: str) -> None:
    with pytest.raises(ValueError, match="DEPSCOUT_HTTP_PORT"):
        HttpSettings.from_env({"DEPSCOUT_HTTP_PORT": port})


# --- Serving --------------------------------------------------------------------------------


async def test_health_answers_with_the_version(tmp_path: Path) -> None:
    async with running(tmp_path) as base_url, httpx.AsyncClient() as http:
        response = await http.get(f"{base_url}/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


async def test_tools_answer_over_http(tmp_path: Path) -> None:
    async with running(tmp_path) as base_url, Client(f"{base_url}{MCP_PATH}") as client:
        names = {tool.name for tool in await client.list_tools()}
        assert {"assess_package", "get_job_status", "typosquat_check"} <= names
        result = await client.call_tool("typosquat_check", {"name": "demo"})
        assert result.structured_content is not None


async def test_a_job_outlives_the_request_that_started_it(tmp_path: Path) -> None:
    """Stateless mode: every request is on its own, but the job runner is shared by all."""
    async with running(tmp_path) as base_url:
        async with Client(f"{base_url}{MCP_PATH}") as client:
            started = await client.call_tool("assess_package", {"name": "demo"})
            assert started.structured_content is not None
            job_id = started.structured_content["job_id"]

        # A new client: no connection or session in common with the one that submitted the job.
        async with Client(f"{base_url}{MCP_PATH}") as client:
            for _ in range(500):
                status = await client.call_tool("get_job_status", {"job_id": job_id})
                assert status.structured_content is not None
                if status.structured_content["state"] == "succeeded":
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("job never finished")
            result = await client.call_tool("get_job_result", {"job_id": job_id})
            assert result.structured_content is not None


async def test_no_session_is_kept(tmp_path: Path) -> None:
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "depscout-test", "version": "0"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream"}
    async with running(tmp_path) as base_url, httpx.AsyncClient() as http:
        response = await http.post(f"{base_url}{MCP_PATH}", json=initialize, headers=headers)
    assert response.status_code == 200
    assert "mcp-session-id" not in response.headers


@pytest.mark.parametrize(
    ("host", "allowed", "status"),
    [
        ("evil.example", (), 421),  # a web page's DNS-rebinding trick names its own host
        ("depscout.example.org", ("depscout.example.org",), 200),
        ("localhost", (), 200),
    ],
)
async def test_only_expected_host_names_are_served(
    tmp_path: Path, host: str, allowed: tuple[str, ...], status: int
) -> None:
    async with running(tmp_path, allowed) as base_url, httpx.AsyncClient() as http:
        response = await http.get(f"{base_url}/health", headers={"Host": host})
    assert response.status_code == status


# --- The real entry point -------------------------------------------------------------------


async def test_depscout_mcp_http_serves_from_its_environment() -> None:
    sock = bound_socket()
    port = sock.getsockname()[1]
    sock.close()  # the server binds the port itself; another process taking it now is unlikely
    env: Mapping[str, str] = {
        **{key: value for key, value in os.environ.items() if key != "GITHUB_TOKEN"},
        "DEPSCOUT_HTTP_PORT": str(port),
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "depscout_mcp",
        "--http",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=dict(env),
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        async with asyncio.timeout(60):
            await wait_until_healthy(base_url)
            async with Client(f"{base_url}{MCP_PATH}") as client:
                result = await client.call_tool("typosquat_check", {"name": "reqeusts"})
            assert result.structured_content is not None
    finally:
        process.terminate()
        stdout, stderr = await process.communicate()
    assert stdout == b""  # logs go to stderr in HTTP mode too
    assert b"starting on HTTP" in stderr
