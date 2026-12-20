"""The MCP tool runner, against a small FastMCP server in memory (DS-61)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers

from depscout_agent.tools import McpToolRunner

pytestmark = pytest.mark.anyio


def fake_depscout() -> FastMCP:
    """Enough of DepScout's MCP server: a quick tool, a slow one with jobs, and failures."""
    server = FastMCP("fake DepScout")
    polls: dict[str, int] = {}

    @server.tool
    def osv_lookup(name: str, version: str | None = None) -> dict[str, Any]:
        return {"check": "osv_lookup", "status": "completed", "name": name, "advisories": []}

    @server.tool
    def assess_package(name: str) -> dict[str, Any]:
        job = {"slow": "job-ok", "fails": "job-bad", "stuck": "job-stuck"}.get(name, "job-ok")
        return {"job_id": job, "kind": "assess_package", "state": "queued"}

    @server.tool
    def get_job_status(job_id: str) -> dict[str, Any]:
        if job_id == "job-expired":
            raise ToolError("no job with this ID (it may have finished and expired)")
        polls[job_id] = polls.get(job_id, 0) + 1
        if job_id == "job-bad":
            return {"job_id": job_id, "state": "failed", "error": "PyPI unreachable"}
        if job_id == "job-stuck" or polls[job_id] < 3:
            return {"job_id": job_id, "state": "running"}
        return {"job_id": job_id, "state": "succeeded"}

    @server.tool
    def get_job_result(job_id: str) -> dict[str, Any]:
        result = {
            "outcome": {"outcome": "adopt_with_caution", "rationale": "r"},
            "polls": polls[job_id],
        }
        return {"job": {"job_id": job_id}, "result": result}

    @server.tool
    def broken() -> dict[str, Any]:
        raise ToolError("rate limit reached for all tools")

    @server.tool
    def whoami() -> dict[str, Any]:
        return {"authorization": get_http_headers(include_all=True).get("authorization")}

    return server


@asynccontextmanager
async def runner(**options: Any) -> AsyncIterator[tuple[McpToolRunner, list[str]]]:
    app = fake_depscout().http_app(stateless_http=True)
    tokens: list[str] = []

    async def token() -> str:
        tokens.append(f"token-{len(tokens) + 1}")  # a fresh one each time, as renewals would
        return tokens[-1]

    async with app.router.lifespan_context(app):
        transport = httpx2.ASGITransport(app=app)
        yield McpToolRunner("http://depscout/mcp", token, transport=transport,
                            poll_seconds=0.01, **options), tokens  # fmt: skip


async def test_the_tools_are_listed_with_their_schemas() -> None:
    async with runner() as (r, _):
        tools = {t.name: t for t in await r.list_tools()}
    assert "osv_lookup" in tools and tools["osv_lookup"].schema["required"] == ["name"]


async def test_a_quick_tool_returns_its_structured_result() -> None:
    async with runner() as (r, _):
        result = await r.call("osv_lookup", {"name": "idna"})
    assert result.ok and result.data["name"] == "idna" and result.job_id is None


async def test_a_slow_tools_job_is_polled_to_its_result() -> None:
    async with runner() as (r, _):
        result = await r.call("assess_package", {"name": "slow"})
    assert result.ok and result.job_id == "job-ok"
    assert result.data["outcome"]["outcome"] == "adopt_with_caution" and result.data["polls"] == 3


async def test_a_failed_job_is_a_failed_step_with_its_reason() -> None:
    async with runner() as (r, _):
        result = await r.call("assess_package", {"name": "fails"})
    assert not result.ok and result.error == "PyPI unreachable" and result.job_id == "job-bad"


async def test_a_job_that_never_finishes_fails_in_time() -> None:
    async with runner(job_timeout=0.1) as (r, _):
        result = await r.call("assess_package", {"name": "stuck"})
    assert not result.ok and "didn't finish in time" in (result.error or "")


async def test_a_tool_error_is_a_failed_step_never_a_crash() -> None:
    async with runner() as (r, _):
        result = await r.call("broken", {})
    assert not result.ok and "rate limit reached" in (result.error or "")


async def test_each_connection_carries_the_users_current_token() -> None:
    async with runner() as (r, tokens):
        first = await r.call("whoami", {})
        second = await r.call("whoami", {})
    assert first.data["authorization"] == "Bearer token-1"
    assert second.data["authorization"] == "Bearer token-2"  # renewed: the newest one is used
    assert tokens == ["token-1", "token-2"]


async def test_an_unreachable_server_is_a_failed_step() -> None:
    async def token() -> str:
        return "t"

    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    r = McpToolRunner("http://nowhere/mcp", token, transport=httpx2.MockTransport(refuse))
    result = await r.call("osv_lookup", {"name": "idna"})
    assert not result.ok and "couldn't be reached" in (result.error or "")


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "refused the token (HTTP 401): it may have expired"), (403, "lacks the scope"),
     (429, "rate limit")],
)  # fmt: skip
async def test_a_refusal_says_what_went_wrong(status: int, expected: str) -> None:
    async def token() -> str:
        return "expired"

    def refuse(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": "invalid_token"})

    r = McpToolRunner("http://depscout/mcp", token, transport=httpx2.MockTransport(refuse))
    result = await r.call("assess_package", {"name": "pillow"})
    assert not result.ok and expected in (result.error or "")
    assert (
        "ExceptionGroup" not in (result.error or "") and "expired" not in (result.error or "")[60:]
    )


async def test_a_slow_tools_job_id_is_reported_before_it_is_polled() -> None:
    seen: list[str] = []

    async def on_job(job_id: str) -> None:
        seen.append(job_id)

    async with runner() as (r, _):
        result = await r.call("assess_package", {"name": "slow"}, on_job=on_job)
    assert seen == ["job-ok"] and result.ok and result.data["polls"] == 3


async def test_a_given_job_is_polled_instead_of_calling_the_tool() -> None:
    seen: list[str] = []

    async def on_job(job_id: str) -> None:
        seen.append(job_id)

    async with runner() as (r, _):
        result = await r.call("assess_package", {"name": "fails"}, job_id="job-ok", on_job=on_job)
    # The tool wasn't called (it would have handed out job-bad), and no new job was reported.
    assert result.ok and result.job_id == "job-ok" and seen == []


async def test_a_gone_job_is_submitted_once_more() -> None:
    seen: list[str] = []

    async def on_job(job_id: str) -> None:
        seen.append(job_id)

    async with runner() as (r, _):
        result = await r.call(
            "assess_package", {"name": "slow"}, job_id="job-expired", on_job=on_job
        )
    assert result.ok and result.job_id == "job-ok" and seen == ["job-ok"]


async def test_a_failure_to_keep_the_job_id_is_raised_not_a_failed_step() -> None:
    async def on_job(job_id: str) -> None:
        raise ConnectionError("the database went away")

    async with runner() as (r, _):
        with pytest.raises(ConnectionError, match="database went away"):
            await r.call("assess_package", {"name": "slow"}, on_job=on_job)
