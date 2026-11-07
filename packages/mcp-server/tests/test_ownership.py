"""A job is visible only to the person who submitted it, or an admin of one of their teams.

Teams are Keycloak groups, sent in the token's "groups" claim as paths: /teams/<name> for members,
/teams/<name>/admins for the team's admins. Tokens are signed with a throwaway key in place of
Keycloak's; the real HTTP stack is served on 127.0.0.1.
"""

from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from mcp_testing import fake_services, serving
from test_static_scan import fake_guarddog, guarddog_report

from depscout_core.jobs import Identity
from depscout_mcp.auth import AuthSettings, auth_provider, identity_from_claims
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
SCOPES = ["registry:read", "vuln:read", "assess:run", "jobs:read"]


def token(subject: str, groups: list[str]) -> str:
    return KEYS.create_token(
        subject=subject,
        issuer=ISSUER,
        audience="depscout-mcp",
        scopes=SCOPES,
        additional_claims={"groups": groups},
    )


ALICE = token("alice", ["/teams/dev"])
BOB = token("bob", ["/teams/dev"])  # alice's teammate, not an admin
CAROL = token("carol", ["/teams/dev", "/teams/dev/admins"])  # admin of alice's team
DAVE = token("dave", ["/teams/ops", "/teams/ops/admins"])  # admin of another team
ERIN = token("erin", [])  # in no team


def server_with_login(tmp_path: Path) -> FastMCP[Any]:
    return create_server(
        fake_services(fake_guarddog(tmp_path, guarddog_report([]))),
        auth=auth_provider(SETTINGS, public_key=KEYS.public_key),
    )


async def submit(base_url: str, bearer: str) -> str:
    async with Client(f"{base_url}{MCP_PATH}", auth=bearer) as client:
        started = await client.call_tool("assess_package", {"name": "demo"})
    assert started.structured_content is not None
    job_id: str = started.structured_content["job_id"]
    return job_id


async def can_see(base_url: str, bearer: str, job_id: str) -> bool:
    async with Client(f"{base_url}{MCP_PATH}", auth=bearer) as client:
        try:
            await client.call_tool("get_job_status", {"job_id": job_id})
        except ToolError as error:
            assert "no job with this ID" in str(error)
            return False
        result = await client.call_tool("get_job_result", {"job_id": job_id})
        assert result.structured_content is not None
        return True


# --- Over HTTP, with a login ----------------------------------------------------------------


async def test_only_the_owner_and_their_team_admins_see_a_job(tmp_path: Path) -> None:
    async with serving(server_with_login(tmp_path)) as base_url:
        job_id = await submit(base_url, ALICE)
        assert await can_see(base_url, ALICE, job_id)
        assert await can_see(base_url, token("alice", ["/teams/dev"]), job_id)  # a new token
        assert await can_see(base_url, CAROL, job_id)
        assert not await can_see(base_url, BOB, job_id)
        assert not await can_see(base_url, DAVE, job_id)
        assert not await can_see(base_url, ERIN, job_id)


async def test_someone_elses_job_gets_the_same_answer_as_a_missing_one(tmp_path: Path) -> None:
    async with serving(server_with_login(tmp_path)) as base_url:
        job_id = await submit(base_url, ALICE)
        async with Client(f"{base_url}{MCP_PATH}", auth=ERIN) as client:
            with pytest.raises(ToolError) as theirs:
                await client.call_tool("get_job_result", {"job_id": job_id})
            with pytest.raises(ToolError) as missing:
                await client.call_tool("get_job_result", {"job_id": "x" * 22})
    assert str(theirs.value) == str(missing.value)


async def test_a_member_who_leaves_the_team_keeps_their_own_jobs(tmp_path: Path) -> None:
    async with serving(server_with_login(tmp_path)) as base_url:
        job_id = await submit(base_url, ALICE)
        assert await can_see(base_url, token("alice", []), job_id)


async def test_a_login_without_a_subject_cannot_submit_jobs(tmp_path: Path) -> None:
    """Its job would have no owner, and so be visible to everyone."""
    no_subject = KEYS.create_token(
        subject="", issuer=ISSUER, audience="depscout-mcp", scopes=SCOPES
    )
    async with (
        serving(server_with_login(tmp_path)) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=no_subject) as client,
    ):
        with pytest.raises(ToolError, match="no subject"):
            await client.call_tool("assess_package", {"name": "demo"})


# --- Reading teams from the token -----------------------------------------------------------


@pytest.mark.parametrize(
    ("groups", "teams", "admin_of"),
    [
        (["/teams/dev"], {"dev"}, set()),
        (["/teams/dev", "/teams/dev/admins"], {"dev"}, {"dev"}),
        (["/teams/dev/admins"], {"dev"}, {"dev"}),  # an admin is also a member
        (["/teams/dev", "/teams/ops/admins"], {"dev", "ops"}, {"ops"}),
        (["/other/dev", "/teams", "/teams/", "/teams/dev/x", "/teams/dev/admins/y"], set(), set()),
        ("not-a-list", set(), set()),
        (None, set(), set()),
    ],
)
def test_teams_come_from_the_group_paths(
    groups: object, teams: set[str], admin_of: set[str]
) -> None:
    claims: dict[str, object] = {"sub": "alice"}
    if groups is not None:
        claims["groups"] = groups
    assert identity_from_claims(claims) == Identity(
        subject="alice", teams=frozenset(teams), admin_of=frozenset(admin_of)
    )


def test_a_token_without_a_subject_has_no_identity() -> None:
    assert identity_from_claims({"groups": ["/teams/dev"]}) is None
    assert identity_from_claims({"sub": ""}) is None
