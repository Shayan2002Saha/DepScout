"""Signing in: PKCE, the password always asked, one-time logins, checked ID tokens (DS-58)."""

from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import pytest
from api_testing import DEV_USER, INTERNAL, ISSUER, PUBLIC, Harness, harness
from cryptography.hazmat.primitives.asymmetric import rsa


@pytest.fixture
def h() -> Iterator[Harness]:
    yield from harness()


def cookie(response: Any, name: str) -> dict[str, str]:
    """The attributes of a Set-Cookie header, lower-cased (value under 'value')."""
    for header in response.headers.get_list("set-cookie"):
        jar: SimpleCookie = SimpleCookie()
        jar.load(header)
        if name in jar:
            morsel = jar[name]
            attributes = {k.lower(): str(v) for k, v in morsel.items() if v}
            flags = header.lower()
            attributes["httponly"] = "yes" if "httponly" in flags else ""
            attributes["secure"] = "yes" if "secure" in flags else ""
            return attributes | {"value": morsel.value}
    raise AssertionError(f"no {name} cookie set")


def test_signing_in_goes_to_keycloak_with_pkce_and_always_asks_the_password(h: Harness) -> None:
    response = h.request("GET", "/app/login")
    assert response.headers["location"].startswith(f"{ISSUER}/protocol/openid-connect/auth?")
    query = h.login_redirect()
    assert query["prompt"] == "login"  # the password, every time (decided 2026-11-12)
    assert query["code_challenge_method"] == "S256" and len(query["code_challenge"]) == 43
    assert query["response_type"] == "code" and query["client_id"] == "depscout-web"
    assert query["redirect_uri"] == f"{PUBLIC}/app/callback"
    assert "openid" in query["scope"].split() and query["state"] and query["nonce"]
    assert INTERNAL not in response.headers["location"]  # the browser gets the public address


def test_the_login_cookie_is_host_only_httponly_secure_and_short_lived(h: Harness) -> None:
    login = cookie(h.request("GET", "/app/login"), "__Host-depscout_login")
    assert login["httponly"] and login["secure"]
    assert login["path"] == "/" and "domain" not in login
    assert login["samesite"].lower() == "lax" and login["max-age"] == "600"


def test_a_completed_sign_in_creates_a_session(h: Harness) -> None:
    response = h.sign_in()
    assert response.status_code == 303 and response.headers["location"] == "/app/"
    session = cookie(response, "__Host-depscout_session")
    assert session["httponly"] and session["secure"] and session["path"] == "/"
    assert session["samesite"].lower() == "lax"
    assert "max-age" not in session and "expires" not in session  # gone when the browser closes
    me = h.request("GET", "/app/api/session").json()
    assert me["user"] == {"name": "dev-user", "roles": ["user"], "teams": ["dev"], "admin_of": []}
    assert me["account_url"] == f"{ISSUER}/account"


def test_no_token_ever_reaches_the_browser(h: Harness) -> None:
    h.sign_in()
    h.request("GET", "/app/api/session")
    h.clock.now += 400  # past the access token's lifetime: renewed on the server
    h.request("GET", "/app/api/session")
    h.request("POST", "/app/logout", headers={"x-csrf-token": h.csrf()})
    assert h.keycloak.refreshes == 1 and len(h.keycloak.issued) == 6
    assert h.leaked_tokens() == []


def test_each_sign_in_gets_a_new_session_id(h: Harness) -> None:
    first = cookie(h.sign_in(), "__Host-depscout_session")["value"]
    second = cookie(h.sign_in(), "__Host-depscout_session")["value"]
    assert first != second


def test_the_session_store_holds_no_readable_token(h: Harness) -> None:
    h.sign_in()
    stored = b" ".join(value for value, _ in h.store._data.values())
    assert all(token.encode() not in stored for token in h.keycloak.issued)
    assert b"dev-user" not in stored  # sealed, not just encoded


# --- Refused sign-ins -----------------------------------------------------------------------


def test_a_wrong_state_is_refused(h: Harness) -> None:
    query = h.login_redirect()
    code = h.keycloak.issue_code(query, DEV_USER)
    response = h.request("GET", "/app/callback", params={"code": code, "state": "forged"})
    assert response.status_code == 400
    assert h.request("GET", "/app/api/session").status_code == 401


def test_a_callback_without_the_browsers_login_cookie_is_refused(h: Harness) -> None:
    # Someone else's login link, opened in this browser: login CSRF.
    query = h.login_redirect()
    code = h.keycloak.issue_code(query, DEV_USER)
    h.client.cookies.clear()
    response = h.request("GET", "/app/callback", params={"code": code, "state": query["state"]})
    assert response.status_code == 400


def test_a_login_can_be_completed_only_once(h: Harness) -> None:
    query = h.login_redirect()
    login_cookie = h.client.cookies.get("__Host-depscout_login")
    code = h.keycloak.issue_code(query, DEV_USER)
    assert h.request("GET", "/app/callback",
                     params={"code": code, "state": query["state"]}).status_code == 303  # fmt: skip
    h.client.cookies.set("__Host-depscout_login", login_cookie or "")
    again = h.request("GET", "/app/callback", params={"code": code, "state": query["state"]})
    assert again.status_code == 400


def test_a_login_expires_after_ten_minutes(h: Harness) -> None:
    query = h.login_redirect()
    code = h.keycloak.issue_code(query, DEV_USER)
    h.clock.now += 601
    response = h.request("GET", "/app/callback", params={"code": code, "state": query["state"]})
    assert response.status_code == 400


def test_an_error_from_keycloak_is_refused(h: Harness) -> None:
    query = h.login_redirect()
    response = h.request("GET", "/app/callback",
                         params={"error": "access_denied", "state": query["state"]})  # fmt: skip
    assert response.status_code == 400


@pytest.mark.parametrize(
    "forgery",
    [
        {"nonce": "another-login"},
        {"aud": "another-app"},
        {"iss": "https://evil.example/auth/realms/depscout"},
        {"exp": 1_700_000_000},
        "other-key",
    ],
)
def test_an_id_token_that_fails_any_check_is_refused(
    h: Harness, forgery: dict[str, Any] | str
) -> None:
    if forgery == "other-key":
        h.keycloak.sign_with = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    else:
        assert isinstance(forgery, dict)
        h.keycloak.id_token_changes = forgery
    assert h.sign_in().status_code == 400
    assert h.request("GET", "/app/api/session").status_code == 401


def test_the_code_is_traded_with_the_pkce_verifier(h: Harness) -> None:
    # The fake Keycloak checks the verifier against the challenge; a sign-in only works if the
    # App API sent the verifier belonging to this login.
    query = h.login_redirect()
    query["code_challenge"] = "x" * 43  # as if an attacker swapped the challenge
    code = h.keycloak.issue_code(query, DEV_USER)
    response = h.request("GET", "/app/callback", params={"code": code, "state": query["state"]})
    assert response.status_code == 400


def test_logs_never_show_the_login_code(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="depscout_api")
    query = h.login_redirect()
    code = h.keycloak.issue_code(query, DEV_USER)
    h.request("GET", "/app/callback", params={"code": code, "state": query["state"]})
    # The App API's own log lines (the test's HTTP client, standing in for the browser, logs
    # its requests too, as a browser's history would).
    ours = " ".join(r.getMessage() for r in caplog.records if r.name.startswith("depscout_api"))
    assert "GET /app/callback 303" in ours
    assert code not in ours and query["state"] not in ours
