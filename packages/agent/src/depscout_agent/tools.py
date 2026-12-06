"""Calling DepScout's tools for the agent: ``ToolRunner``, and the MCP one (DS-61).

``McpToolRunner`` talks to DepScout's MCP server over Streamable HTTP with the MCP SDK's own
client, and a token *for the user* (DS-53): every connection asks for the current token, so a
renewed one is used as soon as it exists. Slow tools (``assess_package``, ``diff_versions``,
``static_scan``) answer with a job; the runner polls it here, with ``get_job_status`` and
``get_job_result``, so the model only ever sees results, never job IDs.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Protocol

import httpx2
from mcp import ClientSession
from mcp import types as mcp_types
from mcp.client.streamable_http import streamable_http_client

JOB_TOOLS = frozenset({"assess_package", "diff_versions", "static_scan"})
POLL_TOOLS = frozenset({"get_job_status", "get_job_result"})
JOB_TIMEOUT = 600.0  # the tool queue's own limit (DS-41): a job not done by then has failed


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    data: Any = None  # the tool's structured result, when ok
    error: str | None = None  # why not, when not ok (safe to show)
    job_id: str | None = None  # the tool job behind it, for a slow tool


class ToolRunner(Protocol):
    async def list_tools(self) -> list[ToolSpec]:
        """The tools this user may call (the server lists only those their scopes allow)."""
        ...

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run a tool to its result, waiting for a slow tool's job."""
        ...


def _text(result: mcp_types.CallToolResult) -> str:
    return "".join(getattr(part, "text", "") for part in result.content)


def _data(result: mcp_types.CallToolResult) -> Any:
    if result.structured_content is not None:
        return result.structured_content
    text = _text(result)
    try:
        return json.loads(text)
    except ValueError:
        return text


class McpToolRunner:
    def __init__(
        self,
        url: str,
        token: Callable[[], Awaitable[str]],
        *,
        poll_seconds: float = 2.0,
        job_timeout: float = JOB_TIMEOUT,
        http_timeout: float = 60.0,
        transport: httpx2.AsyncBaseTransport | None = None,  # for tests: an in-memory server
    ) -> None:
        self.url = url
        self.token = token
        self.poll_seconds = poll_seconds
        self.job_timeout = job_timeout
        self.http_timeout = http_timeout
        self.transport = transport

    @asynccontextmanager
    async def _session(self, statuses: list[int]) -> AsyncIterator[ClientSession]:
        """A connection with the user's current token; ``statuses`` collects HTTP answers.

        The MCP SDK turns an HTTP refusal (a 401 for an expired token) into a generic error, so
        the statuses are recorded here, to say what really went wrong (``_describe``).
        """
        headers = {"Authorization": f"Bearer {await self.token()}"}
        timeout = httpx2.Timeout(self.http_timeout, connect=10.0)

        async def record(response: httpx2.Response) -> None:
            statuses.append(response.status_code)

        kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": timeout,
            "event_hooks": {"response": [record]},
        }
        if self.transport is not None:
            kwargs["transport"] = self.transport
        async with (
            httpx2.AsyncClient(**kwargs) as http,
            streamable_http_client(self.url, http_client=http) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session

    async def list_tools(self) -> list[ToolSpec]:
        statuses: list[int] = []
        try:
            async with self._session(statuses) as session:
                listed = await session.list_tools()
        except Exception as error:
            raise ToolsUnavailable(_describe(error, statuses)) from error
        return [
            ToolSpec(tool.name, tool.description or "", dict(tool.input_schema))
            for tool in listed.tools
        ]

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        statuses: list[int] = []
        try:
            async with self._session(statuses) as session:
                result = await self._call(session, name, arguments)
                if not result.ok or not _is_job(result.data):
                    return result
                return await self._wait(session, str(result.data["job_id"]))
        except Exception as error:  # refused, unreachable, broken: a failed step, with the reason
            return ToolResult(False, error=_describe(error, statuses))

    async def _call(
        self, session: ClientSession, name: str, arguments: dict[str, Any]
    ) -> ToolResult:
        result = await session.call_tool(name, arguments)
        if not isinstance(result, mcp_types.CallToolResult):
            return ToolResult(False, error=f"{name} answered with something other than a result")
        if result.is_error:
            return ToolResult(False, error=(_text(result) or f"{name} failed")[:500])
        return ToolResult(True, data=_data(result))

    async def _wait(self, session: ClientSession, job_id: str) -> ToolResult:
        deadline = time.monotonic() + self.job_timeout
        while True:
            status = await self._call(session, "get_job_status", {"job_id": job_id})
            if not status.ok:
                return ToolResult(False, error=status.error, job_id=job_id)
            state = status.data.get("state") if isinstance(status.data, dict) else None
            if state == "failed":
                why = status.data.get("error") or "the job failed"
                return ToolResult(False, error=str(why)[:500], job_id=job_id)
            if state == "succeeded":
                break
            if time.monotonic() > deadline:
                return ToolResult(False, error="the job didn't finish in time", job_id=job_id)
            await asyncio.sleep(self.poll_seconds)
        outcome = await self._call(session, "get_job_result", {"job_id": job_id})
        if not outcome.ok or not isinstance(outcome.data, dict):
            return ToolResult(False, error=outcome.error or "no job result", job_id=job_id)
        return ToolResult(True, data=outcome.data.get("result"), job_id=job_id)


class ToolsUnavailable(Exception):
    """The tool list couldn't be fetched; the message says why (safe to show)."""


def _innermost(error: BaseException) -> BaseException:
    """The real error inside the exception groups the MCP SDK's task groups wrap it in."""
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return error


def _describe(error: BaseException, statuses: list[int]) -> str:
    """Why a tool couldn't be used, in words a user can act on; never a token."""
    refused = next((s for s in statuses if s in (401, 403)), None)
    if refused == 401:
        return "DepScout refused the token (HTTP 401): it may have expired; get a new one"
    if refused == 403:
        return "DepScout refused the token (HTTP 403): it lacks the scope this tool needs"
    if 429 in statuses:
        return "DepScout's rate limit was reached (HTTP 429); try again shortly"
    inner = _innermost(error)
    return f"the tool couldn't be reached ({type(inner).__name__}: {str(inner)[:200]})"


def _is_job(data: Any) -> bool:
    return isinstance(data, dict) and "job_id" in data and "state" in data
