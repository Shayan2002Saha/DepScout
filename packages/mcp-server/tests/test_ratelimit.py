"""Per-user rate limits (DS-42): one user flooding the server is limited, the others are not.

Served over HTTP with a login (tokens signed by a throwaway key, as in test_ownership), with
small limits set through the environment, as an operator would.
"""

from typing import Any

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from mcp_testing import fake_services, serving
from test_ownership import KEYS, SETTINGS, token

from depscout_core.ratelimit import Limit, MemoryCounter, Refusal
from depscout_mcp.auth import auth_provider
from depscout_mcp.http_transport import MCP_PATH
from depscout_mcp.ratelimit import LimitSettings, refusal_message
from depscout_mcp.server import create_server

pytestmark = pytest.mark.anyio

ALICE = token("alice", ["/teams/dev"])
BOB = token("bob", ["/teams/dev"])


@pytest.fixture(autouse=True)
def small_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEPSCOUT_LIMIT_QUICK_PER_MINUTE", "3")
    monkeypatch.setenv("DEPSCOUT_LIMIT_JOBS_PER_MINUTE", "2")
    monkeypatch.setenv("DEPSCOUT_LIMIT_POLLS_PER_MINUTE", "4")
    monkeypatch.setenv("DEPSCOUT_LIMIT_PER_HOUR", "100")


def server_with_login() -> FastMCP[Any]:
    # A stopped clock, 30 s into a minute: a test never straddles two windows.
    return create_server(
        fake_services(None, limiter=MemoryCounter(clock=lambda: 30.0)),
        auth=auth_provider(SETTINGS, public_key=KEYS.public_key),
    )


async def calls(client: Client[Any], tool: str, arguments: dict[str, Any], times: int) -> int:
    """How many of ``times`` calls got through before the first refusal."""
    for done in range(times):
        try:
            await client.call_tool(tool, arguments)
        except ToolError as error:
            if "rate limit reached" not in str(error):
                raise
            return done
    return times


async def test_one_user_flooding_is_limited_and_another_is_not() -> None:
    """The Phase 2 limit gate: alice's flood stops alice, not bob."""
    async with (
        serving(server_with_login()) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=ALICE) as alice,
        Client(f"{base_url}{MCP_PATH}", auth=BOB) as bob,
    ):
        assert await calls(alice, "typosquat_check", {"name": "demo"}, 10) == 3
        with pytest.raises(ToolError) as refused:
            await alice.call_tool("typosquat_check", {"name": "demo"})
        assert await calls(bob, "typosquat_check", {"name": "demo"}, 3) == 3
        # Each tool has its own allowance: alice can still use another one.
        assert await calls(alice, "list_versions", {"name": "demo"}, 1) == 1
    message = str(refused.value)
    assert "rate limit reached for typosquat_check: 3 per minute per user" in message
    assert "retry_after=" in message


async def test_a_new_token_or_app_shares_the_users_allowance() -> None:
    """Counted per person (the token's subject), not per token or per client."""
    async with serving(server_with_login()) as base_url:
        async with Client(f"{base_url}{MCP_PATH}", auth=ALICE) as first:
            assert await calls(first, "typosquat_check", {"name": "demo"}, 3) == 3
        async with Client(f"{base_url}{MCP_PATH}", auth=token("alice", [])) as second:
            assert await calls(second, "typosquat_check", {"name": "demo"}, 1) == 0


async def test_job_tools_and_polling_have_their_own_limits() -> None:
    async with (
        serving(server_with_login()) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=ALICE) as alice,
    ):
        assert await calls(alice, "assess_package", {"name": "demo"}, 5) == 2
        polls = 0
        for _ in range(6):
            try:
                await alice.call_tool("get_job_status", {"job_id": "x" * 22})
            except ToolError as error:
                if "rate limit reached" in str(error):
                    break
                assert "no job with this ID" in str(error)
            polls += 1
    assert polls == 4


async def test_all_tools_together_have_an_hourly_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEPSCOUT_LIMIT_PER_HOUR", "4")
    async with (
        serving(server_with_login()) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=ALICE) as alice,
    ):
        assert await calls(alice, "typosquat_check", {"name": "demo"}, 3) == 3
        await alice.call_tool("list_versions", {"name": "demo"})  # the fourth call this hour
        with pytest.raises(ToolError, match="rate limit reached for all tools: 4 per hour"):
            await alice.call_tool("list_versions", {"name": "demo"})


async def test_without_a_login_nothing_is_limited() -> None:
    """stdio and DEPSCOUT_AUTH=off: one local user, so no one to protect from."""
    server = create_server(fake_services(None))
    async with Client(server) as client:
        assert await calls(client, "typosquat_check", {"name": "demo"}, 10) == 10


def test_settings_come_from_the_environment() -> None:
    assert LimitSettings.from_env({}) == LimitSettings(60, 10, 120, 600, 5)
    assert LimitSettings.from_env({"DEPSCOUT_LIMIT_ACTIVE_JOBS": " 3 "}).active_jobs == 3
    with pytest.raises(ValueError, match="DEPSCOUT_LIMIT_PER_HOUR must be a whole number"):
        LimitSettings.from_env({"DEPSCOUT_LIMIT_PER_HOUR": "lots"})
    with pytest.raises(ValueError, match="at least 1"):
        LimitSettings.from_env({"DEPSCOUT_LIMIT_JOBS_PER_MINUTE": "0"})


def test_the_refusal_says_which_limit_and_how_long_to_wait() -> None:
    one = Refusal(Limit(60, 60), "abc:tool:osv_lookup", 1)
    assert refusal_message(one, "osv_lookup") == (
        "rate limit reached for osv_lookup: 60 per minute per user; "
        "try again in 1 second (retry_after=1)"
    )


def test_stdio_ignores_the_limit_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a login the settings aren't read, so even a bad one can't stop a stdio server."""
    monkeypatch.setenv("DEPSCOUT_LIMIT_PER_HOUR", "lots")
    create_server()  # doesn't raise


def test_http_with_a_bad_limit_setting_doesnt_start(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from depscout_mcp.__main__ import main

    monkeypatch.setenv("DEPSCOUT_AUTH_ISSUER", SETTINGS.issuer)
    monkeypatch.setenv("DEPSCOUT_PUBLIC_URL", SETTINGS.public_url)
    monkeypatch.setenv("DEPSCOUT_LIMIT_PER_HOUR", "0")
    with pytest.raises(SystemExit) as stopped:
        main(["--http"])
    assert stopped.value.code == 2
    assert "can't start: DEPSCOUT_LIMIT_PER_HOUR must be at least 1" in capsys.readouterr().err
