"""The login with Keycloak (OpenID Connect): authorization code with PKCE (DS-58).

The browser is sent to Keycloak's login page with ``prompt=login`` (the password is always asked,
decided 2026-11-12). Keycloak sends it back with a one-time code, which the App API alone trades
for tokens, over the internal network, with its client secret and the PKCE verifier. The ID
token says who signed in; its signature, issuer, audience, expiry and nonce are checked here
before anything in it is used.
"""

import base64
import hashlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from depscout_api.settings import ApiSettings

SCOPE = "openid profile"
# What a run's agent may ask DepScout's MCP server for; Keycloak narrows it to the user's roles.
AGENT_SCOPES = "registry:read vuln:read analysis:static assess:run jobs:read"
AGENT_AUDIENCE = "depscout-mcp"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
# Token *types* (RFC 8693 names), not tokens.
ACCESS_TOKEN = "urn:ietf:params:oauth:token-type:access_token"  # noqa: S105
REFRESH_TOKEN = "urn:ietf:params:oauth:token-type:refresh_token"  # noqa: S105
LEEWAY = 30  # seconds of clock difference tolerated between Keycloak and DepScout


class OidcError(Exception):
    """The login or a token renewal failed. The message is safe to log: never a token."""


class SessionEnded(OidcError):
    """Keycloak refused to renew: the login ended (signed out, removed, or expired)."""


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    id_token: str
    access_expires_at: float
    refresh_expires_at: float


class Oidc:
    def __init__(
        self,
        settings: ApiSettings,
        http: httpx.AsyncClient,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.http = http
        self.clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}

    def authorize_url(self, state: str, nonce: str, verifier: str) -> str:
        query = {
            "client_id": self.settings.client_id,
            "response_type": "code",
            "redirect_uri": self.settings.redirect_uri,
            "scope": SCOPE,
            "state": state,
            "nonce": nonce,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
            "prompt": "login",
        }
        return f"{self.settings.authorize_endpoint}?{urlencode(query)}"

    async def exchange(self, code: str, verifier: str) -> Tokens:
        return await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.settings.redirect_uri,
                "code_verifier": verifier,
            }
        )

    async def refresh(self, refresh_token: str) -> Tokens:
        return await self._token_request(
            {"grant_type": "refresh_token", "refresh_token": refresh_token}
        )

    async def exchange_for_agent(self, access_token: str) -> str:
        """The agent's refresh token for a run, from the user's web-app login (DS-53).

        The agent client asks Keycloak to exchange the user's access token for one addressed to
        DepScout's MCP server, with the run's scopes, and a refresh token tied to the user's
        sign-in (``SAME_SESSION``): renewable only while they're signed in. The subject stays the
        user. Only the refresh token is returned: the agent renews from it.
        """
        if not self.settings.agent_client_secret:
            raise OidcError("the agent client isn't configured")
        try:
            response = await self.http.post(
                self.settings.token_endpoint,
                data={
                    "grant_type": EXCHANGE,
                    "subject_token": access_token,
                    "subject_token_type": ACCESS_TOKEN,
                    "requested_token_type": REFRESH_TOKEN,
                    "audience": AGENT_AUDIENCE,
                    "scope": AGENT_SCOPES,
                    "client_id": self.settings.agent_client_id,
                    "client_secret": self.settings.agent_client_secret,
                },
            )
        except httpx.HTTPError as error:
            raise OidcError(f"Keycloak unreachable ({type(error).__name__})") from None
        if response.status_code == 400 and _error(response) in ("invalid_grant", "invalid_request"):
            # The user's token is no longer valid: their sign-in has ended.
            raise SessionEnded("Keycloak refused the exchange: the login has ended")
        if response.status_code != 200:
            raise OidcError(f"Keycloak's token exchange answered HTTP {response.status_code}")
        refresh = response.json().get("refresh_token")
        if not isinstance(refresh, str) or not refresh:
            raise OidcError("Keycloak's exchange returned no refresh token")
        return refresh

    async def _token_request(self, form: dict[str, str]) -> Tokens:
        now = self.clock()
        try:
            response = await self.http.post(
                self.settings.token_endpoint,
                data=form
                | {
                    "client_id": self.settings.client_id,
                    "client_secret": self.settings.client_secret,
                },
            )
        except httpx.HTTPError as error:
            raise OidcError(f"Keycloak unreachable ({type(error).__name__})") from None
        if response.status_code == 400 and _error(response) == "invalid_grant":
            raise SessionEnded("Keycloak refused: the login has ended")
        if response.status_code != 200:
            raise OidcError(f"Keycloak's token endpoint answered HTTP {response.status_code}")
        body = response.json()
        try:
            return Tokens(
                access_token=str(body["access_token"]),
                refresh_token=str(body["refresh_token"]),
                id_token=str(body["id_token"]),
                access_expires_at=now + float(body["expires_in"]),
                refresh_expires_at=now + float(body["refresh_expires_in"]),
            )
        except (KeyError, TypeError, ValueError):
            raise OidcError("Keycloak's token answer was incomplete") from None

    async def id_claims(self, id_token: str, nonce: str | None) -> dict[str, Any]:
        """The ID token's claims, after checking it was issued by our realm for this app."""
        try:
            kid = jwt.get_unverified_header(id_token).get("kid")
        except jwt.PyJWTError:
            raise OidcError("the ID token is malformed") from None
        key = await self._key(kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key.key,
                algorithms=["RS256"],
                audience=self.settings.client_id,
                issuer=self.settings.issuer,
                # Times are checked below, against this app's own clock.
                options={
                    "require": ["exp", "iat", "iss", "aud", "sub"],
                    "verify_exp": False,
                    "verify_iat": False,
                    "verify_nbf": False,
                },
            )
        except jwt.PyJWTError as error:
            raise OidcError(f"the ID token was rejected ({type(error).__name__})") from None
        now = self.clock()
        if not isinstance(claims["exp"], int | float) or claims["exp"] + LEEWAY < now:
            raise OidcError("the ID token has expired")
        if not isinstance(claims["iat"], int | float) or claims["iat"] - LEEWAY > now:
            raise OidcError("the ID token was issued in the future")
        if nonce is not None and not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OidcError("the ID token's nonce doesn't match this login")
        return claims

    async def _key(self, kid: object) -> jwt.PyJWK:
        if not isinstance(kid, str):
            raise OidcError("the ID token names no signing key")
        if kid not in self._keys:  # new or rotated keys: fetch the set again
            try:
                response = await self.http.get(self.settings.jwks_uri)
                response.raise_for_status()
                keyset = jwt.PyJWKSet.from_dict(response.json())
            except (httpx.HTTPError, jwt.PyJWTError, ValueError):
                raise OidcError("Keycloak's signing keys couldn't be fetched") from None
            self._keys = {k.key_id: k for k in keyset.keys if k.key_id}
        if kid not in self._keys:
            raise OidcError("the ID token was signed with an unknown key")
        return self._keys[kid]


def _error(response: httpx.Response) -> str | None:
    try:
        error = response.json().get("error")
    except ValueError:
        return None
    return error if isinstance(error, str) else None
