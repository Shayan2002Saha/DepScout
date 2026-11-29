"""A fake Keycloak and a browser for the App API tests (DS-58).

The fake signs ID tokens with its own RSA key, serves the key set, and answers the token
endpoint: authorization codes (checking the PKCE verifier against the challenge the browser
brought) and refresh tokens. ``sign_in`` plays the browser: it follows the App API to the login
page, "types the password" by asking the fake for a code, and comes back to the callback.
"""

import base64
import hashlib
import json
import secrets
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from depscout_api.app import create_app
from depscout_api.oidc import Oidc
from depscout_api.sessions import MemoryStore, Sealer, Sessions
from depscout_api.settings import ApiSettings
from depscout_core.ratelimit import MemoryCounter

PUBLIC = "https://testserver"
ISSUER = f"{PUBLIC}/auth/realms/depscout"
INTERNAL = "http://keycloak:8080/auth/realms/depscout"
KEY = secrets.token_bytes(32)


@dataclass
class Clock:
    now: float = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def settings(**changes: Any) -> ApiSettings:
    values: dict[str, Any] = dict(
        public_url=PUBLIC,
        issuer=ISSUER,
        keycloak_url=INTERNAL,
        client_id="depscout-web",
        client_secret="web-secret",
        secret_key=KEY,
    )
    return ApiSettings(**(values | changes))


DEV_USER = {
    "sub": "user-1",
    "preferred_username": "dev-user",
    "realm_access": {"roles": ["user"]},
    "groups": ["/teams/dev"],
}


@dataclass
class FakeKeycloak:
    clock: Clock
    access_seconds: int = 300
    refresh_seconds: int = 28800
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    kid: str = "kid-1"
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    refresh_tokens: dict[str, dict[str, Any]] = field(default_factory=dict)
    issued: list[str] = field(default_factory=list)  # every token handed out, to look for leaks
    refreshes: int = 0
    ended: bool = False  # the login ended at Keycloak (account page, Remove access)
    id_token_changes: dict[str, Any] = field(default_factory=dict)  # to forge bad ID tokens
    sign_with: rsa.RSAPrivateKey | None = None

    def issue_code(self, query: dict[str, str], user: dict[str, Any]) -> str:
        """What Keycloak does after the password: a one-time code for this login request."""
        code = secrets.token_urlsafe(16)
        self.codes[code] = {"query": query, "user": user}
        return code

    def jwks(self) -> dict[str, Any]:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {"keys": [jwk | {"kid": self.kid, "use": "sig", "alg": "RS256"}]}

    def _tokens(self, user: dict[str, Any], nonce: str | None) -> dict[str, Any]:
        now = int(self.clock())
        claims = user | {"iss": ISSUER, "aud": "depscout-web", "iat": now,
                         "exp": now + self.access_seconds}  # fmt: skip
        if nonce:
            claims["nonce"] = nonce
        claims |= self.id_token_changes
        id_token = jwt.encode(claims, self.sign_with or self.key, "RS256",
                              headers={"kid": self.kid})  # fmt: skip
        access, refresh = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self.refresh_tokens[refresh] = user
        self.issued += [access, refresh, id_token]
        return {
            "access_token": access,
            "refresh_token": refresh,
            "id_token": id_token,
            "expires_in": self.access_seconds,
            "refresh_expires_in": self.refresh_seconds,
            "token_type": "Bearer",
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/certs"):
            return httpx.Response(200, json=self.jwks())
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if form.get("client_id") != "depscout-web" or form.get("client_secret") != "web-secret":
            return httpx.Response(401, json={"error": "unauthorized_client"})
        if form["grant_type"] == "authorization_code":
            login = self.codes.pop(form.get("code", ""), None)
            if login is None:
                return httpx.Response(400, json={"error": "invalid_grant"})
            query = login["query"]
            verifier = form.get("code_verifier", "")
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            if challenge.rstrip(b"=").decode() != query["code_challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant"})  # PKCE failed
            if form.get("redirect_uri") != query["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json=self._tokens(login["user"], query.get("nonce")))
        if form["grant_type"] == "refresh_token":
            self.refreshes += 1
            user = self.refresh_tokens.get(form.get("refresh_token", ""))
            if user is None or self.ended:
                ended = {"error": "invalid_grant", "error_description": "Session not active"}
                return httpx.Response(400, json=ended)
            return httpx.Response(200, json=self._tokens(user, None))
        return httpx.Response(400, json={"error": "unsupported_grant_type"})


@dataclass
class Harness:
    client: TestClient
    keycloak: FakeKeycloak
    clock: Clock
    store: MemoryStore
    responses: list[Any] = field(default_factory=list)  # the test client's own response type

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self.client.request(method, path, **kwargs)
        self.responses.append(response)
        return response

    def login_redirect(self) -> dict[str, str]:
        response = self.request("GET", "/app/login")
        assert response.status_code == 302
        return {k: v[0] for k, v in parse_qs(urlsplit(response.headers["location"]).query).items()}

    def sign_in(self, user: dict[str, Any] | None = None) -> Any:
        query = self.login_redirect()
        code = self.keycloak.issue_code(query, user or DEV_USER)
        return self.request("GET", "/app/callback", params={"code": code, "state": query["state"]})

    def csrf(self) -> str:
        token: str = self.request("GET", "/app/api/session").json()["csrf_token"]
        return token

    def leaked_tokens(self) -> list[str]:
        """Tokens from Keycloak that appeared in anything the browser received."""
        seen = " ".join(
            r.text + " " + json.dumps(dict(r.headers.multi_items())) for r in self.responses
        )
        return [t for t in self.keycloak.issued if t in seen]


def harness(**setting_changes: Any) -> Iterator[Harness]:
    clock = Clock()
    keycloak = FakeKeycloak(clock)
    store = MemoryStore(clock)
    http = httpx.AsyncClient(transport=httpx.MockTransport(keycloak.handle))
    s = settings(**setting_changes)
    app = create_app(s, Sessions(store, Sealer(s.secret_key), clock), Oidc(s, http, clock),
                     MemoryCounter(clock), clock)  # fmt: skip
    with TestClient(app, base_url=PUBLIC, follow_redirects=False) as client:
        yield Harness(client, keycloak, clock, store)
