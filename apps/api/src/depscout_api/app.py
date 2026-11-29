"""The App API's routes: sign-in, sign-out, the signed-in user, health (DS-58).

| Path                    | What |
| ----------------------- | ---- |
| ``GET /app/login``      | Starts a sign-in: to Keycloak, which always asks for the password |
| ``GET /app/callback``   | Keycloak sends the browser back here; the session is created |
| ``POST /app/logout``    | Ends the web app's login only (see ``logout``) |
| ``GET /app/api/session``| Who is signed in, and the CSRF token for changing requests |
| ``GET /app/health``     | Health check |

No token ever leaves the server: responses carry names, roles and teams, never tokens.
"""

import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from depscout_api.oidc import Oidc, OidcError, SessionEnded, Tokens, new_secret
from depscout_api.sessions import LOGIN_SECONDS, PendingLogin, Sessions, WebSession
from depscout_api.settings import PREFIX, ApiSettings
from depscout_core.jobs import identity_from_claims
from depscout_core.ratelimit import Counter, Limit, user_key

logger = logging.getLogger("depscout_api")

SESSION_COOKIE = "__Host-depscout_session"
LOGIN_COOKIE = "__Host-depscout_login"
CSRF_HEADER = "x-csrf-token"
RENEW_BEFORE = 30  # seconds: renew the access token a little before it expires
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
SIGNED_OUT_MESSAGE = (
    "You're still signed in to DepScout in this browser. To sign out completely, use your "
    "account page."
)


def create_app(
    settings: ApiSettings,
    sessions: Sessions,
    oidc: Oidc,
    limiter: Counter,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    app = FastAPI(
        title="DepScout App API", docs_url=None, redoc_url=None, openapi_url=None
    )  # no public API docs: this API serves DepScout's own web app

    @app.middleware("http")
    async def no_store_and_quiet_logs(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.monotonic()
        response = await call_next(request)
        # Personal answers must never be cached by the browser or anything in between.
        response.headers["Cache-Control"] = "no-store"
        # The path only, never the query: the callback's query carries the login code.
        logger.info(
            "%s %s %s %.0fms",
            request.method,
            request.url.path,
            response.status_code,
            (time.monotonic() - started) * 1000,
        )
        return response

    def set_cookie(response: Response, name: str, value: str, max_age: int | None) -> None:
        # __Host- cookies: Secure, Path=/ and no Domain, so no other site or subdomain can set
        # or read them. HttpOnly: page scripts can't read them. Lax: sent when Keycloak sends
        # the browser back, not with other sites' forms.
        response.set_cookie(
            name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
        )

    def clear_cookie(response: Response, name: str) -> None:
        response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")

    def session_from(tokens: Tokens, claims: dict[str, Any], csrf: str) -> WebSession:
        identity = identity_from_claims(claims)
        if identity is None:
            raise OidcError("the ID token names no user")
        realm_access = claims.get("realm_access")
        roles = realm_access.get("roles", []) if isinstance(realm_access, dict) else []
        name = claims.get("preferred_username") or claims.get("name") or identity.subject
        return WebSession(
            subject=identity.subject,
            name=str(name),
            roles=tuple(sorted(r for r in roles if isinstance(r, str))),
            teams=tuple(sorted(identity.teams)),
            admin_of=tuple(sorted(identity.admin_of)),
            csrf_token=csrf,
            access_token=tokens.access_token,
            refresh_token=tokens.refresh_token,
            id_token=tokens.id_token,
            access_expires_at=tokens.access_expires_at,
            refresh_expires_at=tokens.refresh_expires_at,
            created_at=clock(),
        )

    # --- Who is asking ------------------------------------------------------------------------

    async def signed_in(request: Request, response: Response) -> WebSession:
        """The caller's session, its access token renewed if due; else 401."""
        session_id = request.cookies.get(SESSION_COOKIE)
        session = await sessions.load(session_id) if session_id else None
        if session_id is None or session is None:
            raise HTTPException(401, "not signed in")
        if session.access_expires_at - clock() < RENEW_BEFORE:
            try:
                tokens = await oidc.refresh(session.refresh_token)
                claims = await oidc.id_claims(tokens.id_token, nonce=None)
                session = session_from(tokens, claims, session.csrf_token)
            except SessionEnded:
                # Signed out on the account page, access removed, or the 24 hours are up.
                await sessions.delete(session_id)
                raise HTTPException(401, "your sign-in has ended; sign in again") from None
            except OidcError as error:
                logger.warning("token renewal failed: %s", error)
                raise HTTPException(503, "the sign-in service is unavailable") from None
            await sessions.save(session_id, session)
        refusal = await limiter.hit(
            [
                (f"{user_key(session.subject)}:app", Limit(settings.app_per_minute, 60)),
                (f"{user_key(session.subject)}:all", Limit(settings.per_hour, 3600)),
            ]
        )
        if refusal is not None:
            raise HTTPException(
                429,
                f"too many requests: {refusal.limit.describe()} per user",
                headers={"Retry-After": str(refusal.retry_after)},
            )
        return session

    def same_site_only(request: Request) -> None:
        """A changing request must come from DepScout's own pages (CSRF, first layer)."""
        if request.method not in UNSAFE:
            return
        origin = request.headers.get("origin")
        if origin is not None and origin != settings.origin:
            raise HTTPException(403, "request from another site refused")
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "request from another site refused")

    async def csrf_checked(
        request: Request, session: Annotated[WebSession, Depends(signed_in)]
    ) -> WebSession:
        """A changing request must carry the session's CSRF token (second layer)."""
        same_site_only(request)
        if request.method in UNSAFE:
            sent = request.headers.get(CSRF_HEADER, "")
            if not secrets.compare_digest(sent.encode(), session.csrf_token.encode()):
                raise HTTPException(403, "missing or wrong CSRF token")
        return session

    router = APIRouter(prefix=PREFIX)

    @router.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    # --- Signing in ---------------------------------------------------------------------------

    @router.get("/login")
    async def login() -> Response:
        login_id = new_secret()
        pending = PendingLogin(state=new_secret(), nonce=new_secret(), verifier=new_secret())
        await sessions.save_login(login_id, pending)
        url = oidc.authorize_url(pending.state, pending.nonce, pending.verifier)
        response = RedirectResponse(url, status_code=302)
        set_cookie(response, LOGIN_COOKIE, login_id, LOGIN_SECONDS)
        return response

    @router.get("/callback")
    async def callback(request: Request) -> Response:
        login_id = request.cookies.get(LOGIN_COOKIE)
        # One use only, and only in the browser that started it (the login cookie).
        pending = await sessions.take_login(login_id) if login_id else None
        state = request.query_params.get("state", "")
        if pending is None or not secrets.compare_digest(state.encode(), pending.state.encode()):
            return refused("This sign-in link isn't valid or has expired. Start again.")
        if request.query_params.get("error") or not request.query_params.get("code"):
            return refused("The sign-in didn't complete. Start again.")
        try:
            tokens = await oidc.exchange(request.query_params["code"], pending.verifier)
            claims = await oidc.id_claims(tokens.id_token, nonce=pending.nonce)
            session = session_from(tokens, claims, csrf=new_secret())
        except OidcError as error:
            logger.warning("sign-in failed: %s", error)
            return refused("The sign-in couldn't be completed. Start again.")
        session_id = new_secret()  # always a new ID: a session can't be planted in advance
        await sessions.save(session_id, session)
        response = RedirectResponse(f"{PREFIX}/", status_code=303)
        clear_cookie(response, LOGIN_COOKIE)
        # No Max-Age: the cookie goes when the browser closes; the server decides the rest.
        set_cookie(response, SESSION_COOKIE, session_id, None)
        return response

    def refused(message: str) -> Response:
        response = JSONResponse({"error": message, "login": f"{PREFIX}/login"}, status_code=400)
        clear_cookie(response, LOGIN_COOKIE)
        return response

    # --- Signing out --------------------------------------------------------------------------

    @router.post("/logout")
    async def logout(request: Request) -> Response:
        """End the web app's login only: the browser stays signed in to Keycloak.

        Keycloak can't end one app's login alone: revoking the web app's token, or its logout
        endpoint, also signs the browser out (measured in DS-58). So the App API forgets its own
        session and tokens and doesn't tell Keycloak. The discarded tokens existed only here.
        From DS-59, the user's unfinished runs are stopped here too (ADR-0006).

        With a session, the request needs its CSRF token, like any change. Without one (already
        ended), there's nothing to protect: the cookie is cleared and the answer is the same.
        """
        same_site_only(request)
        session_id = request.cookies.get(SESSION_COOKIE, "")
        session = await sessions.load(session_id) if session_id else None
        if session is not None:
            sent = request.headers.get(CSRF_HEADER, "")
            if not secrets.compare_digest(sent.encode(), session.csrf_token.encode()):
                raise HTTPException(403, "missing or wrong CSRF token")
            await sessions.delete(session_id)
        response = JSONResponse(
            {"signed_out": True, "message": SIGNED_OUT_MESSAGE, "account_url": settings.account_url}
        )
        clear_cookie(response, SESSION_COOKIE)
        return response

    # --- The signed-in user -------------------------------------------------------------------

    @router.get("/api/session")
    async def current(session: Annotated[WebSession, Depends(signed_in)]) -> dict[str, Any]:
        return {
            "user": {
                "name": session.name,
                "roles": list(session.roles),
                "teams": list(session.teams),
                "admin_of": list(session.admin_of),
            },
            "csrf_token": session.csrf_token,
            "account_url": settings.account_url,
        }

    app.include_router(router)
    return app
