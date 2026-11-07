"""OAuth for HTTP mode: the server is a resource server for Keycloak's tokens (ADR-0003).

Every HTTP request must carry a bearer token that Keycloak signed, that hasn't expired, that
Keycloak's realm issued, and whose audience is this server. Tokens are checked locally with
Keycloak's public keys; the server never sees passwords and never logs in itself. A request
without a valid token gets 401, pointing to this server's protected-resource metadata, which in
turn names Keycloak as the place to log in. Which tools a token's scopes open is DS-37.

Settings, from the environment (stdio mode needs none: the MCP spec has no OAuth over stdio):
- ``DEPSCOUT_AUTH_ISSUER``: the realm's public address, exactly as it appears in tokens, such as
  ``https://localhost/auth/realms/depscout``. Required in HTTP mode.
- ``DEPSCOUT_AUTH_JWKS_URL``: where to fetch Keycloak's public keys. Defaults to the issuer's;
  inside Compose the server uses Keycloak's internal address instead.
- ``DEPSCOUT_AUTH_AUDIENCE``: the audience tokens must name (default ``depscout-mcp``).
- ``DEPSCOUT_PUBLIC_URL``: the address clients use to reach this server, such as
  ``https://localhost``; the protected resource is this address plus ``/mcp``.
- ``DEPSCOUT_AUTH=off``: run HTTP mode without login, for local experiments only. Without it, a
  missing issuer stops the server from starting, so it can't silently run open.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.server.auth import RemoteAuthProvider, restrict_tag
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware.authorization import AuthMiddleware
from pydantic import AnyHttpUrl

from depscout_core.jobs import Identity

DEFAULT_AUDIENCE = "depscout-mcp"
KEYCLOAK_JWKS_PATH = "/protocol/openid-connect/certs"
RESOURCE_NAME = "DepScout"

# Every tool scope in PLAN.md's "Tool scopes" table, defined in Keycloak's realm.
SCOPES = (
    "registry:read",
    "vuln:read",
    "analysis:static",
    "analysis:sandbox",
    "assess:run",
    "jobs:read",
)

# The scopes advertised to clients, which ask for all of them at login: only those of tools that
# exist. analysis:sandbox joins when the sandbox tool does (Phase 5); offering it before then
# would only put a permission that opens nothing on the consent screen.
ADVERTISED_SCOPES = tuple(scope for scope in SCOPES if scope != "analysis:sandbox")


class AuthConfigError(ValueError):
    """The auth settings are missing or invalid; the message says what to set."""


@dataclass(frozen=True)
class AuthSettings:
    issuer: str
    jwks_url: str
    audience: str
    public_url: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "AuthSettings | None":
        """The settings, or None when ``DEPSCOUT_AUTH=off`` asks for no login."""
        mode = env.get("DEPSCOUT_AUTH", "").strip().lower()
        if mode == "off":
            return None
        if mode not in ("", "on"):
            raise AuthConfigError(f"DEPSCOUT_AUTH must be 'on' or 'off', not {mode!r}")

        issuer = env.get("DEPSCOUT_AUTH_ISSUER", "").strip().rstrip("/")
        if not issuer:
            raise AuthConfigError(
                "HTTP mode needs a login server: set DEPSCOUT_AUTH_ISSUER to the Keycloak realm's"
                " address (such as https://localhost/auth/realms/depscout), or set"
                " DEPSCOUT_AUTH=off to run without login on this machine only"
            )
        public_url = env.get("DEPSCOUT_PUBLIC_URL", "").strip().rstrip("/")
        if not public_url:
            raise AuthConfigError(
                "set DEPSCOUT_PUBLIC_URL to the address clients use to reach this server"
                " (such as https://localhost)"
            )
        for name, value in (("DEPSCOUT_AUTH_ISSUER", issuer), ("DEPSCOUT_PUBLIC_URL", public_url)):
            if not value.startswith(("https://", "http://localhost", "http://127.0.0.1")):
                raise AuthConfigError(f"{name} must be an https:// address (or localhost)")
        return cls(
            issuer=issuer,
            jwks_url=env.get("DEPSCOUT_AUTH_JWKS_URL", "").strip() or issuer + KEYCLOAK_JWKS_PATH,
            audience=env.get("DEPSCOUT_AUTH_AUDIENCE", "").strip() or DEFAULT_AUDIENCE,
            public_url=public_url,
        )


def auth_provider(settings: AuthSettings, public_key: str | None = None) -> RemoteAuthProvider:
    """The token checks and the metadata. Tests pass a ``public_key`` instead of fetching keys."""
    verifier = JWTVerifier(
        jwks_uri=None if public_key else settings.jwks_url,
        public_key=public_key,
        issuer=settings.issuer,
        audience=settings.audience,  # without it, any token from the realm would be accepted
        algorithm="RS256",
    )
    return RemoteAuthProvider(
        token_verifier=verifier,
        authorization_servers=[AnyHttpUrl(settings.issuer)],
        base_url=settings.public_url,
        scopes_supported=list(ADVERTISED_SCOPES),
        resource_name=RESOURCE_NAME,
    )


def scope_gate() -> AuthMiddleware:
    """Each tool and prompt needs its scope: hidden from lists, and refused when called, otherwise.

    Every component carries exactly one scope tag (tools.py, prompts.py), and each tag requires
    the scope of the same name. A component without a tag would be open to every logged-in
    client, so a test checks that none exists. A refused call is a tool error, not HTTP 403:
    clients ask for their scopes at login, and are only shown what those allow.
    """
    return AuthMiddleware(auth=[restrict_tag(scope, scopes=[scope]) for scope in SCOPES])


# Teams are Keycloak groups: /teams/<name> for members, /teams/<name>/admins for its admins. The
# token's "groups" claim lists the person's groups by path (a mapper on each DepScout scope).
TEAMS_GROUP = "/teams/"
ADMINS_SUBGROUP = "admins"


def identity_from_claims(claims: Mapping[str, Any]) -> Identity | None:
    """The person behind a token, with their teams, or None if the token names no subject."""
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        return None
    groups = claims.get("groups")
    paths: Iterable[Any] = groups if isinstance(groups, list) else ()
    teams: set[str] = set()
    admin_of: set[str] = set()
    for path in paths:
        if not isinstance(path, str) or not path.startswith(TEAMS_GROUP):
            continue
        parts = path[len(TEAMS_GROUP) :].split("/")
        if len(parts) == 1 and parts[0]:
            teams.add(parts[0])
        elif len(parts) == 2 and parts[0] and parts[1] == ADMINS_SUBGROUP:
            teams.add(parts[0])
            admin_of.add(parts[0])
    return Identity(subject=subject, teams=frozenset(teams), admin_of=frozenset(admin_of))


def current_caller() -> Identity | None:
    """Who is calling, from the request's token; None without a login (stdio, DEPSCOUT_AUTH=off).

    A token that names no subject is refused rather than treated as "no login": a job submitted
    with it would have no owner, and so be visible to everyone.
    """
    token = get_access_token()
    if token is None:
        return None
    caller = identity_from_claims(token.claims)
    if caller is None:
        raise ToolError("this login doesn't say who you are (no subject); log in again")
    return caller
