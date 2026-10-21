"""Logging which client connected and whether it advertises MCP tasks."""

import logging
from typing import Any

import pytest
from fastmcp import Client

from depscout_mcp.client_log import describe_client, supports_tasks
from depscout_mcp.server import create_server

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("mode", ["legacy", "auto"])  # handshake-era and 2026-07-28 protocols
async def test_each_client_is_logged_once(mode: Any, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="depscout_mcp.clients"):
        async with Client(create_server(), mode=mode) as client:
            await client.call_tool("typosquat_check", {"name": "demo"})
            await client.call_tool("typosquat_check", {"name": "demo"})
    lines = [r.getMessage() for r in caplog.records if r.name == "depscout_mcp.clients"]
    assert len(lines) == 1
    assert lines[0].startswith("client connected: ")
    assert lines[0].endswith("(MCP tasks: not advertised)")


def test_initialize_and_request_meta_are_both_understood() -> None:
    legacy = describe_client(
        "initialize",
        {"protocolVersion": "2025-06-18", "clientInfo": {"name": "x"}, "capabilities": {}},
    )
    modern = describe_client(
        "server/discover",
        {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientInfo": {"name": "y"},
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    )
    assert legacy is not None and legacy["protocol_version"] == "2025-06-18"
    assert modern is not None and modern["client"] == {"name": "y"}
    assert describe_client("tools/call", {"name": "x"}) is None  # says nothing about the client


@pytest.mark.parametrize(
    ("capabilities", "expected"),
    [
        ({}, False),
        ({"extensions": {"io.modelcontextprotocol/tasks": {}}}, True),  # SEP-2663
        ({"tasks": {"requests": {}}}, True),  # SEP-1686
        ({"extensions": {"io.modelcontextprotocol/ui": {}}}, False),
    ],
)
def test_tasks_support_is_recognised(capabilities: dict[str, Any], expected: bool) -> None:
    assert supports_tasks(capabilities) is expected
