"""The Phase 2 gate: an OAuth client sees, and may call, only the tools its scopes allow.

Tokens carry the scopes Keycloak grants each role (deploy/compose/keycloak/depscout-realm.json),
signed with a throwaway key in place of Keycloak's. The real HTTP stack is served on 127.0.0.1.
"""

from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from mcp_testing import fake_services, serving
from test_static_scan import fake_guarddog, guarddog_report

from depscout_mcp.auth import SCOPES, AuthSettings, auth_provider
from depscout_mcp.http_transport import MCP_PATH
from depscout_mcp.server import create_server

pytestmark = pytest.mark.anyio

ISSUER = "https://depscout.test/auth/realms/depscout"
SETTINGS = AuthSettings(
    issuer=ISSUER,
    jwks_url=f"{ISSUER}/protocol/openid-connect/certs",
    audience="depscout-mcp",
    public_url="https://depscout.test",
)
KEYS = RSAKeyPair.generate()

USER = ["registry:read", "vuln:read", "assess:run", "jobs:read"]
ADMIN = [*USER, "analysis:static"]

ALL_TOOLS = {
    "get_package_metadata",
    "list_versions",
    "check_provenance",
    "osv_lookup",
    "typosquat_check",
    "diff_versions",
    "static_scan",
    "assess_package",
    "get_job_status",
    "get_job_result",
}
STATIC_TOOLS = {"diff_versions", "static_scan"}
JOB_TOOLS = {"get_job_status", "get_job_result"}


def token(scopes: list[str], subject: str = "dev-user-id") -> str:
    return KEYS.create_token(subject=subject, issuer=ISSUER, audience="depscout-mcp", scopes=scopes)


def server_with_login(tmp_path: Path) -> FastMCP[Any]:
    return create_server(
        fake_services(fake_guarddog(tmp_path, guarddog_report([]))),
        auth=auth_provider(SETTINGS, public_key=KEYS.public_key),
    )


async def visible(tmp_path: Path, scopes: list[str]) -> tuple[set[str], set[str]]:
    """The tools and prompts a token with these scopes is shown."""
    async with (
        serving(server_with_login(tmp_path)) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=token(scopes)) as client,
    ):
        tools = {tool.name for tool in await client.list_tools()}
        prompts = {prompt.name for prompt in await client.list_prompts()}
    return tools, prompts


# --- Every component carries exactly one known scope ----------------------------------------


async def test_every_tool_and_prompt_has_exactly_one_known_scope(tmp_path: Path) -> None:
    """A component without a scope tag would be open to every logged-in client."""
    server = create_server(fake_services(fake_guarddog(tmp_path, guarddog_report([]))))
    components = [*await server.list_tools(), *await server.list_prompts()]
    assert {tool.name for tool in await server.list_tools()} == ALL_TOOLS
    for component in components:
        assert len(component.tags) == 1, f"{component.name} has tags {component.tags}"
        assert component.tags <= set(SCOPES), f"{component.name} has an unknown scope"


# --- What each role sees --------------------------------------------------------------------


async def test_a_user_sees_everything_but_the_static_analysis_tools(tmp_path: Path) -> None:
    tools, prompts = await visible(tmp_path, USER)
    assert tools == ALL_TOOLS - STATIC_TOOLS
    assert "typosquat_check" in tools  # cheap and local, so registry:read
    assert prompts == {"assess-dependency"}


async def test_an_admin_sees_every_tool(tmp_path: Path) -> None:
    tools, _ = await visible(tmp_path, ADMIN)
    assert tools == ALL_TOOLS


async def test_a_service_account_sees_what_its_role_allows(tmp_path: Path) -> None:
    """The dev-test service account has the user role, so the user's scopes."""
    tools, _ = await visible(tmp_path, USER)
    assert tools == ALL_TOOLS - STATIC_TOOLS


async def test_one_scope_shows_only_its_tools(tmp_path: Path) -> None:
    tools, prompts = await visible(tmp_path, ["jobs:read"])
    assert tools == JOB_TOOLS
    assert prompts == set()  # the prompt needs assess:run


async def test_a_token_without_depscout_scopes_sees_nothing(tmp_path: Path) -> None:
    tools, prompts = await visible(tmp_path, ["openid"])
    assert tools == set()
    assert prompts == set()


# --- Hiding isn't the protection: every call is checked ------------------------------------


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("static_scan", {"name": "demo", "version": "1.0"}),
        ("diff_versions", {"name": "demo", "to_version": "1.1"}),
    ],
)
async def test_calling_a_hidden_tool_by_name_is_refused(
    tmp_path: Path, tool: str, arguments: dict[str, str]
) -> None:
    async with (
        serving(server_with_login(tmp_path)) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=token(USER)) as client,
    ):
        with pytest.raises(ToolError, match="insufficient scope"):
            await client.call_tool(tool, arguments)
        # The same token can still use what it's allowed.
        result = await client.call_tool("typosquat_check", {"name": "demo"})
        assert result.structured_content is not None


async def test_the_prompt_is_refused_without_its_scope(tmp_path: Path) -> None:
    async with (
        serving(server_with_login(tmp_path)) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=token(["registry:read"])) as client,
    ):
        with pytest.raises(Exception, match=r"insufficient scope \(required: assess:run\)"):
            await client.get_prompt("assess-dependency", {"package": "demo"})


# --- Without a login, nothing is filtered ---------------------------------------------------


async def test_without_a_login_every_tool_stays_available(tmp_path: Path) -> None:
    """In-process (as in the stdio tests) and HTTP with DEPSCOUT_AUTH=off have no token to check."""
    server = create_server(fake_services(fake_guarddog(tmp_path, guarddog_report([]))))
    async with Client(server) as client:
        assert {tool.name for tool in await client.list_tools()} == ALL_TOOLS
    async with (
        serving(create_server(fake_services(fake_guarddog(tmp_path, guarddog_report([]))))) as url,
        Client(f"{url}{MCP_PATH}") as client,
    ):
        assert {tool.name for tool in await client.list_tools()} == ALL_TOOLS
