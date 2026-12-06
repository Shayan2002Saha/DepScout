"""The worker's settings, and renewing the user's token from the run's credential (DS-62)."""

import uuid

import httpx
import pytest
from worker_testing import RUN_KEY, FakeKeycloak, env_key, settings

from depscout_agent_worker.settings import SettingsError, WorkerSettings
from depscout_agent_worker.tokens import AuthorizationEnded, RunToken
from depscout_store.credentials import open_sealed, seal

ENV = {
    "DEPSCOUT_DATABASE_URL": "postgresql://depscout_agent:pw@postgres:5432/depscout",
    "DEPSCOUT_REDIS_URL": "redis://depscout:pw@redis:6379/0",
    "DEPSCOUT_AUTH_INTERNAL_URL": "http://keycloak:8080/auth/realms/depscout/",
    "DEPSCOUT_AGENT_CLIENT_SECRET": "s3cret-value",
    "DEPSCOUT_RUN_KEY": env_key(),
}


def test_settings_have_safe_defaults() -> None:
    loaded = WorkerSettings.from_env(ENV)
    assert loaded.run_key == RUN_KEY and loaded.mcp_url == "http://mcp-server:8000/mcp"
    assert (loaded.concurrency, loaded.run_seconds, loaded.token_budget) == (1, 900, 200_000)
    assert loaded.token_endpoint == (
        "http://keycloak:8080/auth/realms/depscout/protocol/openid-connect/token"
    )


def test_concurrency_follows_ollamas_parallel_requests_unless_set() -> None:
    assert WorkerSettings.from_env({**ENV, "DEPSCOUT_OLLAMA_PARALLEL": "2"}).concurrency == 2
    both = {**ENV, "DEPSCOUT_OLLAMA_PARALLEL": "2", "DEPSCOUT_AGENT_CONCURRENCY": "3"}
    assert WorkerSettings.from_env(both).concurrency == 3


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"DEPSCOUT_AGENT_CLIENT_SECRET": ""}, "DEPSCOUT_AGENT_CLIENT_SECRET is not set"),
        ({"DEPSCOUT_RUN_KEY": "c2hvcnQ"}, "DEPSCOUT_RUN_KEY must hold 32 bytes"),
        ({"DEPSCOUT_AGENT_RUN_SECONDS": "0"}, "DEPSCOUT_AGENT_RUN_SECONDS must be at least 1"),
        ({"DEPSCOUT_AGENT_TOKEN_BUDGET": "lots"}, "must be a whole number"),
    ],
)
def test_a_wrong_setting_is_named_never_shown(change: dict[str, str], named: str) -> None:
    with pytest.raises(SettingsError, match=named) as error:
        WorkerSettings.from_env({**ENV, **change})
    assert "s3cret-value" not in str(error.value) and "lots" not in str(error.value)


def make_token(keycloak: FakeKeycloak, now: list[float]) -> tuple[RunToken, list[bytes]]:
    run_id = uuid.uuid4()
    saved: list[bytes] = []

    async def on_renewed(sealed: bytes) -> None:
        saved.append(sealed)

    http = httpx.AsyncClient(transport=httpx.MockTransport(keycloak.handler))
    token = RunToken(
        settings(), run_id, seal(RUN_KEY, run_id, "refresh-1"), http, on_renewed, lambda: now[0]
    )
    return token, saved


@pytest.mark.anyio
async def test_the_token_is_renewed_as_the_agent_client_and_the_new_refresh_token_kept() -> None:
    keycloak, now = FakeKeycloak(), [1000.0]
    token, saved = make_token(keycloak, now)
    assert await token.current() == "access-1"
    assert keycloak.renewals[0] == {
        "grant_type": "refresh_token",
        "refresh_token": "refresh-1",
        "client_id": "depscout-agent",
        "client_secret": "agent-secret",
    }
    # Keycloak rotated the refresh token: it's sealed for this run and handed back to keep.
    assert len(saved) == 1 and open_sealed(RUN_KEY, token.run_id, saved[0]) == "refresh-2"


@pytest.mark.anyio
async def test_a_valid_token_is_reused_and_renewed_shortly_before_it_expires() -> None:
    keycloak, now = FakeKeycloak(), [1000.0]
    token, _ = make_token(keycloak, now)
    await token.current()
    now[0] += 200
    assert await token.current() == "access-1" and len(keycloak.renewals) == 1
    now[0] += 80  # 20 seconds left: renewed, with the rotated refresh token
    assert await token.current() == "access-2"
    assert keycloak.renewals[1]["refresh_token"] == "refresh-2"


@pytest.mark.anyio
async def test_a_refused_renewal_means_the_users_sign_in_ended() -> None:
    keycloak, now = FakeKeycloak(refuse=True), [1000.0]
    token, saved = make_token(keycloak, now)
    with pytest.raises(AuthorizationEnded):
        await token.current()
    assert token.ended and saved == []
    with pytest.raises(AuthorizationEnded):  # and it doesn't ask Keycloak again
        await token.current()
    assert len(keycloak.renewals) == 1


@pytest.mark.anyio
async def test_the_worker_logs_the_models_test_connection_at_start(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from agent_testing import ScriptedProvider

    from depscout_agent_worker.__main__ import probe
    from depscout_llm.testing import ScriptedChatModel, calls, say

    with caplog.at_level("INFO", logger="depscout_agent_worker"):
        await probe(ScriptedProvider(ScriptedChatModel(answers=[calls(("add", {"a": 2, "b": 3}))])))
        await probe(ScriptedProvider(ScriptedChatModel(answers=[say("5")])))
    passed, failed = caplog.records[-2:]
    assert passed.levelname == "INFO" and "Test connection passed" in passed.getMessage()
    assert failed.levelname == "WARNING" and "Test connection FAILED" in failed.getMessage()
