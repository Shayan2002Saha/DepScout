"""Helpers shared by the MCP server tests: the server's services over a fake network, and the
real HTTP stack served on a free port on 127.0.0.1."""

import asyncio
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
import httpx
from core_testing import FakeSleep, RoutedServer
from fastmcp import FastMCP
from test_assess import CODE, POPULAR, release, scenario

from depscout_core.analysis.guarddog import GuardDogScanner
from depscout_core.assessment.assess import Checkers
from depscout_core.github import GitHubClient
from depscout_core.jobs import InMemoryJobRunner
from depscout_core.ratelimit import Counter, MemoryCounter
from depscout_core.registry.pypi import PyPIClient
from depscout_core.tasks import TASKS
from depscout_core.vuln.osv import OsvClient
from depscout_mcp.http_transport import HttpSettings, serve_http
from depscout_mcp.server import Services, ServicesFactory

TWO_RELEASES = scenario(release("1.0", CODE), release("1.1", CODE))


def fake_services(
    scanner: GuardDogScanner | None,
    closed: list[bool] | None = None,
    network: RoutedServer | None = None,
    limiter: Counter | None = None,
) -> ServicesFactory:
    """``network`` lets a test inspect the requests the tools sent; ``limiter`` replaces the
    rate-limit counter (say, one with a fixed clock)."""

    @asynccontextmanager
    async def services() -> AsyncIterator[Services]:
        fake = network or RoutedServer(TWO_RELEASES.routes())
        async with fake.fetcher(FakeSleep()) as fetcher:
            checkers = Checkers(
                pypi=PyPIClient(fetcher),
                github=GitHubClient(fetcher),
                osv=OsvClient(fetcher),
                scanner=scanner,
                popular=POPULAR,
            )
            runner = InMemoryJobRunner(checkers, TASKS)
            try:
                yield Services(checkers=checkers, runner=runner, limiter=limiter or MemoryCounter())
            finally:
                await runner.aclose()
                if closed is not None:
                    closed.append(True)

    return services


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
async def serving(server: FastMCP[Any], allowed_hosts: tuple[str, ...] = ()) -> AsyncIterator[str]:
    """Serve over HTTP in this process; yields the base URL."""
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
