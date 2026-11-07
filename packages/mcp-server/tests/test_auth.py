"""OAuth in HTTP mode: only tokens Keycloak would issue for this server are accepted.

Tokens are signed here with a throwaway RSA key standing in for Keycloak's, and the server is
given the matching public key, so no Keycloak and no network are needed. The real HTTP stack is
served on 127.0.0.1.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from core_testing import RoutedServer
from fastmcp import Client
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from mcp_testing import TWO_RELEASES, fake_services, serving
from test_static_scan import fake_guarddog, guarddog_report

from depscout_mcp.auth import ADVERTISED_SCOPES, AuthConfigError, AuthSettings, auth_provider
from depscout_mcp.http_transport import MCP_PATH
from depscout_mcp.server import create_server

pytestmark = pytest.mark.anyio

ISSUER = "https://depscout.test/auth/realms/depscout"
PUBLIC_URL = "https://depscout.test"
SETTINGS = AuthSettings(
    issuer=ISSUER,
    jwks_url=f"{ISSUER}/protocol/openid-connect/certs",
    audience="depscout-mcp",
    public_url=PUBLIC_URL,
)
KEYS = RSAKeyPair.generate()
USER_SCOPES = ["registry:read", "vuln:read", "assess:run", "jobs:read"]


def token(**overrides: Any) -> str:
    claims: dict[str, Any] = {
        "subject": "dev-user-id",
        "issuer": ISSUER,
        "audience": "depscout-mcp",
        "scopes": USER_SCOPES,
        "expires_in_seconds": 300,
        **overrides,
    }
    return KEYS.create_token(**claims)


@asynccontextmanager
async def running(tmp_path: Path, network: RoutedServer | None = None) -> AsyncIterator[str]:
    services = fake_services(fake_guarddog(tmp_path, guarddog_report([])), network=network)
    server = create_server(services, auth=auth_provider(SETTINGS, public_key=KEYS.public_key))
    async with serving(server) as base_url:
        yield base_url


async def call(base_url: str, bearer: str | None) -> httpx.Response:
    """A raw tools/list request, to see the HTTP status a client would get."""
    headers = {"Accept": "application/json, text/event-stream"}
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    async with httpx.AsyncClient() as http:
        return await http.post(f"{base_url}{MCP_PATH}", json=message, headers=headers)


# --- Settings -------------------------------------------------------------------------------


def test_settings_come_from_the_environment() -> None:
    settings = AuthSettings.from_env(
        {
            "DEPSCOUT_AUTH_ISSUER": f"{ISSUER}/",
            "DEPSCOUT_AUTH_JWKS_URL": "http://keycloak:8080/auth/realms/depscout/certs",
            "DEPSCOUT_PUBLIC_URL": PUBLIC_URL,
        }
    )
    assert settings == AuthSettings(
        issuer=ISSUER,
        jwks_url="http://keycloak:8080/auth/realms/depscout/certs",
        audience="depscout-mcp",
        public_url=PUBLIC_URL,
    )


def test_the_keys_default_to_the_issuers() -> None:
    settings = AuthSettings.from_env(
        {"DEPSCOUT_AUTH_ISSUER": ISSUER, "DEPSCOUT_PUBLIC_URL": PUBLIC_URL}
    )
    assert settings is not None
    assert settings.jwks_url == f"{ISSUER}/protocol/openid-connect/certs"


def test_login_can_be_switched_off_only_explicitly() -> None:
    assert AuthSettings.from_env({"DEPSCOUT_AUTH": "off"}) is None
    with pytest.raises(AuthConfigError, match="DEPSCOUT_AUTH_ISSUER"):
        AuthSettings.from_env({})


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"DEPSCOUT_AUTH": "maybe"}, "DEPSCOUT_AUTH must be"),
        ({"DEPSCOUT_AUTH_ISSUER": ISSUER}, "DEPSCOUT_PUBLIC_URL"),
        (
            {
                "DEPSCOUT_AUTH_ISSUER": "http://kc.example/realm",
                "DEPSCOUT_PUBLIC_URL": PUBLIC_URL,
            },
            "https",
        ),
    ],
)
def test_bad_settings_stop_the_server(env: dict[str, str], message: str) -> None:
    with pytest.raises(AuthConfigError, match=message):
        AuthSettings.from_env(env)


# --- Tokens ---------------------------------------------------------------------------------


async def test_a_valid_token_reaches_the_tools(tmp_path: Path) -> None:
    async with (
        running(tmp_path) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=token()) as client,
    ):
        # A user's scopes open 8 of the 10 tools (the scope gate is tested in test_scopes.py).
        assert len(await client.list_tools()) == 8
        result = await client.call_tool("typosquat_check", {"name": "demo"})
        assert result.structured_content is not None


async def test_a_machine_token_works_too(tmp_path: Path) -> None:
    """Client credentials: a service account's token, with no person behind it."""
    machine = token(subject="service-account-id", additional_claims={"azp": "depscout-dev-test"})
    async with running(tmp_path) as base_url:
        assert (await call(base_url, machine)).status_code == 200


async def test_no_token_gets_401_pointing_to_the_metadata(tmp_path: Path) -> None:
    async with running(tmp_path) as base_url:
        response = await call(base_url, None)
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer")
    assert f'resource_metadata="{PUBLIC_URL}/.well-known/oauth-protected-resource/mcp"' in challenge


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(token(expires_in_seconds=-60), id="expired"),
        pytest.param(token(audience="some-other-service"), id="another audience"),
        pytest.param(token(audience=None), id="no audience"),
        pytest.param(token(issuer="https://evil.example/realms/x"), id="another issuer"),
        pytest.param(
            RSAKeyPair.generate().create_token(issuer=ISSUER, audience="depscout-mcp"),
            id="signed by another key",
        ),
        pytest.param("not-a-token", id="not a token"),
    ],
)
async def test_a_bad_token_gets_401_not_a_tool_error(tmp_path: Path, bad: str) -> None:
    async with running(tmp_path) as base_url:
        response = await call(base_url, bad)
    assert response.status_code == 401
    assert "invalid_token" in response.headers["www-authenticate"]


async def test_the_metadata_names_keycloak_and_the_scopes(tmp_path: Path) -> None:
    async with running(tmp_path) as base_url, httpx.AsyncClient() as http:
        response = await http.get(f"{base_url}/.well-known/oauth-protected-resource/mcp")
    assert response.status_code == 200
    metadata = response.json()
    assert metadata["resource"] == f"{PUBLIC_URL}/mcp"
    assert metadata["authorization_servers"] == [ISSUER]
    assert metadata["scopes_supported"] == list(ADVERTISED_SCOPES)
    # The sandbox tool doesn't exist yet, so its scope isn't offered (clients ask for everything
    # advertised).
    assert "analysis:sandbox" not in metadata["scopes_supported"]
    assert "registry:read" in metadata["scopes_supported"]
    assert metadata["resource_name"] == "DepScout"


async def test_health_needs_no_token(tmp_path: Path) -> None:
    async with running(tmp_path) as base_url, httpx.AsyncClient() as http:
        assert (await http.get(f"{base_url}/health")).status_code == 200


# --- No token passthrough -------------------------------------------------------------------


async def test_the_clients_token_never_reaches_pypi_or_osv(tmp_path: Path) -> None:
    """The tools use the server's own access upstream, never the client's token. (That GitHub
    gets only the server's own token is tested with the GitHub client in the core tests.)"""
    network = RoutedServer(TWO_RELEASES.routes())
    bearer = token()
    async with (
        running(tmp_path, network) as base_url,
        Client(f"{base_url}{MCP_PATH}", auth=bearer) as client,
    ):
        started = await client.call_tool("assess_package", {"name": "demo"})
        assert started.structured_content is not None
        job_id = started.structured_content["job_id"]
        for _ in range(500):
            status = await client.call_tool("get_job_status", {"job_id": job_id})
            assert status.structured_content is not None
            if status.structured_content["state"] in ("succeeded", "failed"):
                break
            await asyncio.sleep(0.01)

    assert {"pypi.org", "api.osv.dev"} <= {request.url.host for request in network.requests}
    for request in network.requests:
        for value in request.headers.values():
            assert bearer not in value, f"the client's token was sent to {request.url.host}"
