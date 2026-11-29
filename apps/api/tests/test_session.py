"""A signed-in session: renewal, expiry, CSRF, sign-out, limits, the sealed store (DS-58)."""

import secrets
from collections.abc import Iterator

import pytest
from api_testing import PUBLIC, Harness, harness
from queue_testing import admin_url, restricted_redis

from depscout_api.sessions import PendingLogin, RedisStore, Sealer, Sessions
from depscout_api.settings import ApiSettings, SettingsError


@pytest.fixture
def h() -> Iterator[Harness]:
    yield from harness()


# --- Renewal and expiry ---------------------------------------------------------------------


def test_an_expiring_access_token_is_renewed_on_the_server(h: Harness) -> None:
    h.sign_in()
    h.clock.now += 290  # within 30 seconds of the 5-minute expiry
    assert h.request("GET", "/app/api/session").status_code == 200
    assert h.keycloak.refreshes == 1
    assert h.request("GET", "/app/api/session").status_code == 200
    assert h.keycloak.refreshes == 1  # renewed once, not on every request


def test_renewal_picks_up_changed_roles_and_teams(h: Harness) -> None:
    h.sign_in()
    user = next(iter(h.keycloak.refresh_tokens.values()))
    user["groups"] = ["/teams/dev", "/teams/dev/admins"]
    h.clock.now += 300
    me = h.request("GET", "/app/api/session").json()["user"]
    assert me["teams"] == ["dev"] and me["admin_of"] == ["dev"]


def test_when_the_login_ends_at_keycloak_the_session_ends(h: Harness) -> None:
    # Signed out on the account page, or access removed: Keycloak refuses to renew.
    h.sign_in()
    h.keycloak.ended = True
    h.clock.now += 300
    response = h.request("GET", "/app/api/session")
    assert response.status_code == 401
    refreshes = h.keycloak.refreshes
    assert h.request("GET", "/app/api/session").status_code == 401
    assert h.keycloak.refreshes == refreshes  # the session is gone, not retried every time


def test_a_session_ends_with_keycloaks_login_at_the_latest(h: Harness) -> None:
    h.sign_in()
    h.clock.now += 28801  # past the 8 hours Keycloak allows the login
    assert h.request("GET", "/app/api/session").status_code == 401


def test_without_a_session_nothing_is_shown(h: Harness) -> None:
    assert h.request("GET", "/app/api/session").status_code == 401
    h.client.cookies.set("__Host-depscout_session", secrets.token_urlsafe(32))
    assert h.request("GET", "/app/api/session").status_code == 401


# --- CSRF -----------------------------------------------------------------------------------


def test_a_changing_request_needs_the_csrf_token(h: Harness) -> None:
    h.sign_in()
    assert h.request("POST", "/app/logout").status_code == 403
    assert h.request("POST", "/app/logout", headers={"x-csrf-token": "wrong"}).status_code == 403
    assert h.request("GET", "/app/api/session").status_code == 200  # still signed in


@pytest.mark.parametrize(
    "headers",
    [{"origin": "https://evil.example"}, {"sec-fetch-site": "cross-site"}],
)
def test_a_changing_request_from_another_site_is_refused(
    h: Harness, headers: dict[str, str]
) -> None:
    h.sign_in()
    csrf = h.csrf()
    response = h.request("POST", "/app/logout", headers=headers | {"x-csrf-token": csrf})
    assert response.status_code == 403
    assert h.request("GET", "/app/api/session").status_code == 200


def test_the_apps_own_origin_is_accepted(h: Harness) -> None:
    h.sign_in()
    headers = {"origin": PUBLIC, "sec-fetch-site": "same-origin", "x-csrf-token": h.csrf()}
    assert h.request("POST", "/app/logout", headers=headers).status_code == 200


# --- Signing out ----------------------------------------------------------------------------


def test_signing_out_ends_the_web_apps_session_only(h: Harness) -> None:
    h.sign_in()
    refreshes = h.keycloak.refreshes
    response = h.request("POST", "/app/logout", headers={"x-csrf-token": h.csrf()})
    assert response.status_code == 200
    body = response.json()
    assert body["signed_out"] is True and body["account_url"].endswith("/account")
    assert "still signed in to DepScout in this browser" in body["message"]
    assert (
        "Max-Age=0" in response.headers["set-cookie"]
        or "expires=" in response.headers["set-cookie"].lower()
    )
    assert h.request("GET", "/app/api/session").status_code == 401
    assert h.store._data == {}  # nothing left on the server
    assert h.keycloak.refreshes == refreshes  # and Keycloak wasn't told: the browser stays in


def test_signing_out_without_a_session_just_clears_the_cookie(h: Harness) -> None:
    response = h.request("POST", "/app/logout")
    assert response.status_code == 200
    assert "__Host-depscout_session" in response.headers["set-cookie"]


# --- Rate limits ----------------------------------------------------------------------------


def test_one_user_is_limited_per_minute() -> None:
    for h in harness(app_per_minute=3):
        h.sign_in()
        codes = [h.request("GET", "/app/api/session").status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        assert int(h.responses[-1].headers["retry-after"]) >= 1
        h.clock.now += 61
        assert h.request("GET", "/app/api/session").status_code == 200


# --- The sealed store -----------------------------------------------------------------------


def test_a_sealed_record_opens_only_with_its_key_and_for_its_purpose() -> None:
    sealer = Sealer(secrets.token_bytes(32))
    sealed = sealer.seal("session", {"a": 1})
    assert sealer.open("session", sealed) == {"a": 1}
    assert sealer.open("login", sealed) is None  # a record can't be swapped for another kind
    assert Sealer(secrets.token_bytes(32)).open("session", sealed) is None
    tampered = sealed[:-1] + bytes([sealed[-1] ^ 1])
    assert sealer.open("session", tampered) is None


@pytest.mark.redis
@pytest.mark.anyio
async def test_logins_in_redis_are_sealed_used_once_and_expire() -> None:
    from arq.connections import create_pool

    from depscout_queue.connection import redis_settings

    # The store runs as a user limited by the stack's Redis ACL rules; the test looks inside
    # with the test server's admin login (the limited user may not even list keys).
    async with restricted_redis() as url:
        pool = await create_pool(redis_settings(url))
        admin = await create_pool(redis_settings(admin_url()))
        try:

            async def connection():  # type: ignore[no-untyped-def]
                return pool

            sessions = Sessions(RedisStore(connection), Sealer(secrets.token_bytes(32)))
            login = PendingLogin("state", "nonce", "verifier-secret")
            await sessions.save_login("login-1", login)
            keys = [k.decode() for k in await admin.keys("*")]
            assert len(keys) == 1 and keys[0].startswith("depscout:web:login:")
            assert "login-1" not in keys[0]  # keyed by a hash of the ID
            raw = await admin.get(keys[0])
            assert b"verifier-secret" not in raw
            assert 0 < await admin.ttl(keys[0]) <= 600
            assert await sessions.take_login("login-1") == login
            assert await sessions.take_login("login-1") is None  # used once
        finally:
            await pool.aclose()
            await admin.aclose()


# --- Settings -------------------------------------------------------------------------------


ENV = {
    "DEPSCOUT_PUBLIC_URL": "https://localhost",
    "DEPSCOUT_AUTH_ISSUER": "https://localhost/auth/realms/depscout",
    "DEPSCOUT_AUTH_INTERNAL_URL": "http://keycloak:8080/auth/realms/depscout",
    "DEPSCOUT_WEB_CLIENT_SECRET": "a-secret-value",
    "DEPSCOUT_APP_SECRET_KEY": "q" * 43,
}


def test_settings_come_from_the_environment() -> None:
    s = ApiSettings.from_env(ENV)
    assert s.redirect_uri == "https://localhost/app/callback"
    assert s.token_endpoint.startswith("http://keycloak:8080/")
    assert s.authorize_endpoint.startswith("https://localhost/auth/")
    assert len(s.secret_key) == 32 and s.client_id == "depscout-web"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"DEPSCOUT_PUBLIC_URL": "http://localhost"}, "https://"),
        ({"DEPSCOUT_APP_SECRET_KEY": "c2hvcnQta2V5LTE2Ynl0ZQ"}, "32 bytes"),  # 16 bytes
        ({"DEPSCOUT_WEB_CLIENT_SECRET": ""}, "DEPSCOUT_WEB_CLIENT_SECRET is not set"),
        ({"DEPSCOUT_LIMIT_APP_PER_MINUTE": "many"}, "whole number"),
    ],
)
def test_bad_settings_are_named_without_their_values(change: dict[str, str], message: str) -> None:
    with pytest.raises(SettingsError, match=message) as error:
        ApiSettings.from_env(ENV | change)
    assert "a-secret-value" not in str(error.value)
