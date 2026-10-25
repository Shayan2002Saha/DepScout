"""Helpers shared by the MCP server tests: the server's services over a fake network."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from core_testing import FakeSleep, RoutedServer
from test_assess import CODE, POPULAR, release, scenario

from depscout_core.analysis.guarddog import GuardDogScanner
from depscout_core.assessment.assess import Checkers
from depscout_core.github import GitHubClient
from depscout_core.jobs import InMemoryJobRunner
from depscout_core.registry.pypi import PyPIClient
from depscout_core.vuln.osv import OsvClient
from depscout_mcp.server import Services, ServicesFactory

TWO_RELEASES = scenario(release("1.0", CODE), release("1.1", CODE))


def fake_services(
    scanner: GuardDogScanner | None, closed: list[bool] | None = None
) -> ServicesFactory:
    @asynccontextmanager
    async def services() -> AsyncIterator[Services]:
        network = RoutedServer(TWO_RELEASES.routes())
        async with network.fetcher(FakeSleep()) as fetcher:
            runner = InMemoryJobRunner()
            try:
                yield Services(
                    checkers=Checkers(
                        pypi=PyPIClient(fetcher),
                        github=GitHubClient(fetcher),
                        osv=OsvClient(fetcher),
                        scanner=scanner,
                        popular=POPULAR,
                    ),
                    runner=runner,
                )
            finally:
                await runner.aclose()
                if closed is not None:
                    closed.append(True)

    return services
