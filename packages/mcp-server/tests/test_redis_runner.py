"""The MCP server with jobs on Redis: chosen by DEPSCOUT_REDIS_URL, and run by a separate worker.

Needs the test Redis (see packages/queue/tests/queue_testing.py); skipped without it unless
DEPSCOUT_REQUIRE_REDIS=1. The worker runs the real task table against the fake network.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from core_testing import FakeSleep, RoutedServer
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp_testing import TWO_RELEASES
from queue_testing import admin_url, restricted_redis, with_user
from test_assess import POPULAR
from test_static_scan import fake_guarddog, guarddog_report

from depscout_core.assessment.assess import Checkers
from depscout_core.github import GitHubClient
from depscout_core.jobs import InMemoryJobRunner
from depscout_core.registry.pypi import PyPIClient
from depscout_core.tasks import TASKS
from depscout_core.vuln.osv import OsvClient
from depscout_mcp.server import Services, create_server, live_services
from depscout_queue.runner import ArqJobRunner
from depscout_queue.worker import build_worker

pytestmark = pytest.mark.anyio


def fake_checkers(tmp_path: Path) -> Any:
    @asynccontextmanager
    async def factory() -> AsyncIterator[Checkers]:
        async with RoutedServer(TWO_RELEASES.routes()).fetcher(FakeSleep()) as fetcher:
            yield Checkers(
                pypi=PyPIClient(fetcher),
                github=GitHubClient(fetcher),
                osv=OsvClient(fetcher),
                scanner=fake_guarddog(tmp_path, guarddog_report([])),
                popular=POPULAR,
            )

    return factory


async def test_without_redis_the_server_keeps_jobs_in_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEPSCOUT_REDIS_URL", raising=False)
    async with live_services() as services:
        assert isinstance(services.runner, InMemoryJobRunner)


@pytest.mark.redis
async def test_with_redis_the_server_queues_jobs_for_the_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with restricted_redis() as url:
        monkeypatch.setenv("DEPSCOUT_REDIS_URL", url)
        async with live_services() as services:
            assert isinstance(services.runner, ArqJobRunner)


@pytest.mark.redis
async def test_an_assessment_runs_on_a_worker_through_redis(tmp_path: Path) -> None:
    async with restricted_redis() as url:

        @asynccontextmanager
        async def services() -> AsyncIterator[Services]:
            async with fake_checkers(tmp_path)() as checkers:
                runner = await ArqJobRunner.connect(url, TASKS)
                try:
                    yield Services(checkers=checkers, runner=runner)
                finally:
                    await runner.aclose()

        async with Client(create_server(services)) as client:
            started = await client.call_tool("assess_package", {"name": "demo"})
            assert started.structured_content is not None
            job_id = started.structured_content["job_id"]
            status = await client.call_tool("get_job_status", {"job_id": job_id})
            assert status.structured_content is not None
            assert status.structured_content["state"] == "queued"  # no worker yet

            worker = build_worker(
                url,
                TASKS,
                fake_checkers(tmp_path),
                burst=True,
                handle_signals=False,
                poll_delay=0.05,
            )
            try:
                await worker.main()
            finally:
                await worker.close()

            for _ in range(100):
                status = await client.call_tool("get_job_status", {"job_id": job_id})
                assert status.structured_content is not None
                if status.structured_content["state"] in ("succeeded", "failed"):
                    break
                await asyncio.sleep(0.05)
            result = await client.call_tool("get_job_result", {"job_id": job_id})
    assert result.structured_content is not None
    assert result.structured_content["job"]["state"] == "succeeded"
    assert result.structured_content["result"]["outcome"]["outcome"] == "no_blocking_findings"


@pytest.mark.redis
async def test_without_redis_quick_tools_work_and_job_tools_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server starts even if Redis refuses it; only the job tools need Redis."""
    async with restricted_redis():
        monkeypatch.setenv("DEPSCOUT_REDIS_URL", with_user(admin_url(), "nobody", "wrong"))
        async with Client(create_server()) as client:  # the real services, as in production
            quick = await client.call_tool("typosquat_check", {"name": "reqeusts"})
            assert quick.structured_content is not None
            assert quick.structured_content["status"] == "completed"
            with pytest.raises(ToolError, match="the job queue is unavailable right now"):
                await client.call_tool("assess_package", {"name": "requests"})


@pytest.mark.redis
async def test_two_servers_on_one_redis_share_jobs(tmp_path: Path) -> None:
    async with restricted_redis() as url:

        def services() -> Any:
            @asynccontextmanager
            async def factory() -> AsyncIterator[Services]:
                async with fake_checkers(tmp_path)() as checkers:
                    runner = await ArqJobRunner.connect(url, TASKS)
                    try:
                        yield Services(checkers=checkers, runner=runner)
                    finally:
                        await runner.aclose()

            return factory

        async with (
            Client(create_server(services())) as one,
            Client(create_server(services())) as two,
        ):
            started = await one.call_tool("assess_package", {"name": "demo"})
            assert started.structured_content is not None
            job_id = started.structured_content["job_id"]
            worker = build_worker(
                url,
                TASKS,
                fake_checkers(tmp_path),
                burst=True,
                handle_signals=False,
                poll_delay=0.05,
            )
            try:
                await worker.main()
            finally:
                await worker.close()
            result = await two.call_tool("get_job_result", {"job_id": job_id})
    assert result.structured_content is not None
    assert result.structured_content["job"]["state"] == "succeeded"
