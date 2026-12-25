"""One log line per tool call, matching an assessment run's step keys (DS-65)."""

import logging

import pytest
from fastmcp import Client

from depscout_core.models import arguments_hash
from depscout_mcp.server import create_server

pytestmark = pytest.mark.anyio


async def test_each_call_is_logged_with_its_arguments_hash_never_the_arguments(
    caplog: pytest.LogCaptureFixture,
) -> None:
    arguments = {"name": "secret-internal-project"}
    with caplog.at_level(logging.INFO, logger="depscout_mcp.calls"):
        async with Client(create_server()) as client:
            await client.call_tool("typosquat_check", arguments)
            await client.call_tool("typosquat_check", arguments)
    lines = [r.getMessage() for r in caplog.records if r.name == "depscout_mcp.calls"]
    expected = f"tool call typosquat_check args={arguments_hash(arguments)} caller=local"
    assert lines == [expected, expected]  # one per call; the hash an agent worker's step stores
    assert all("secret-internal-project" not in line for line in lines)


def test_the_hash_ignores_key_order() -> None:
    assert arguments_hash({"name": "a", "version": "1"}) == arguments_hash(
        {"version": "1", "name": "a"}
    )
