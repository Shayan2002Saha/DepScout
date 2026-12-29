"""The App API's routes: sign-in, sign-out, the signed-in user, health (DS-58).

| Path                    | What |
| ----------------------- | ---- |
| ``GET /app/login``      | Starts a sign-in: to Keycloak, which always asks for the password |
| ``GET /app/callback``   | Keycloak sends the browser back here; the session is created |
| ``POST /app/logout``    | Ends the web app's login only (see ``logout``) |
| ``GET /app/api/session``| Who is signed in, and the CSRF token for changing requests |
| ``GET /app/health``     | Health check |

Assessment runs (DS-59; ``runs``), for the runs the caller may see:

| Path                                  | What |
| ------------------------------------- | ---- |
| ``POST /app/api/runs``                | Submit a run (queued for an agent worker) |
| ``GET /app/api/runs``                 | The runs you may see, newest first, searchable (DS-93) |
| ``GET /app/api/runs/{id}``            | A run's state and steps (poll it every few seconds) |
| ``GET /app/api/runs/{id}/report``     | Its report, once there is one |
| ``POST /app/api/runs/{id}/cancel``    | Cancel your own unfinished run |

No token ever leaves the server: responses carry names, roles and teams, never tokens.
"""

import hashlib
import logging
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse

from depscout_api.oidc import Oidc, OidcError, SessionEnded, Tokens, new_secret
from depscout_api.providers import (
    MANAGER_ROLE,
    ConfigInUse,
    ConfigList,
    ConfigPolicy,
    ConfigRequest,
    ConfigStore,
    ConfigView,
    TooManyConfigs,
)
from depscout_api.runs import (
    SIGN_IN_ENDED,
    NotATeamAdmin,
    ReportView,
    RunDetail,
    RunFilter,
    RunQueue,
    RunRequest,
    RunStore,
    RunSummary,
    Scope,
    StepView,
    TooManyRuns,
    model_used,
    summary,
)
from depscout_api.sessions import LOGIN_SECONDS, PendingLogin, Sessions, WebSession
from depscout_api.settings import PREFIX, ApiSettings
from depscout_core.jobs import identity_from_claims
from depscout_core.models import OUTCOME_ORDER
from depscout_core.ratelimit import Counter, Limit, user_key
from depscout_store.credentials import seal
from depscout_store.secrets import MasterKey, SecretError
from depscout_store.tables import JOB_STATES

logger = logging.getLogger("depscout_api")

SESSION_COOKIE = "__Host-depscout_session"
LOGIN_COOKIE = "__Host-depscout_login"
CSRF_HEADER = "x-csrf-token"
RENEW_BEFORE = 30  # seconds: renew the access token a little before it expires
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
TESTS_PER_MINUTE = 5  # Test connection, per user (DS-85)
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
    runs: RunStore | None = None,
    queue: RunQueue | None = None,
    policy: ConfigPolicy | None = None,
) -> FastAPI:
    app = FastAPI(
        title="DepScout App API", docs_url=None, redoc_url=None, openapi_url=None
    )  # no public API docs: this API serves DepScout's own web app
    config_policy = policy or ConfigPolicy()
    configs = ConfigStore(runs.engine) if runs is not None else None
    master = MasterKey(settings.master_key) if settings.master_key else None

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # FastAPI's own answer quotes what was sent; a request may carry an API key (DS-83), so
        # say only where and what was wrong.
        detail = [
            {"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "")), "type": e.get("type")}
            for e in error.errors()
        ]
        return JSONResponse({"detail": detail}, status_code=422)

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
        sid = claims.get("sid")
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
            sign_in_ref=hashlib.sha256(sid.encode()).hexdigest() if isinstance(sid, str) else "",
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
                # Signed out on the account page, access removed, or the 24 hours are up. The
                # sign-in's runs can't renew either: end them now, not at their next step.
                await sessions.delete(session_id)
                if runs is not None:
                    await runs.stop_sign_in(session.sign_in_ref, SIGN_IN_ENDED)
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
            if runs is not None:
                # Stopped by DepScout, since Keycloak isn't told (ADR-0006, amended).
                stopped = await runs.stop_sign_in(session.sign_in_ref)
                if stopped:
                    logger.info("signed out: %d unfinished runs stopped", stopped)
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

    # --- Assessment runs (DS-59) ---------------------------------------------------------------

    def run_store() -> RunStore:
        if runs is None or queue is None or settings.run_key is None:
            raise HTTPException(503, "runs aren't available on this server")
        return runs

    def run_services() -> tuple[RunStore, RunQueue, bytes]:
        store = run_store()
        if queue is None or settings.run_key is None:
            raise HTTPException(503, "runs aren't available on this server")
        return store, queue, settings.run_key

    def not_found() -> HTTPException:
        # The same answer whether the run doesn't exist or isn't yours to see.
        return HTTPException(404, "no run with this ID")

    @router.post("/api/runs", status_code=202)
    async def submit(
        body: RunRequest, session: Annotated[WebSession, Depends(csrf_checked)]
    ) -> RunSummary:
        store, run_queue, run_key = run_services()
        refusal = await limiter.hit(
            [(f"{user_key(session.subject)}:runs", Limit(settings.runs_per_minute, 60))]
        )
        if refusal is not None:
            raise HTTPException(
                429,
                f"too many runs submitted: {refusal.limit.describe()} per user",
                headers={"Retry-After": str(refusal.retry_after)},
            )
        run_id = uuid.uuid4()
        try:
            credential = await oidc.exchange_for_agent(session.access_token)
        except SessionEnded:
            raise HTTPException(401, "your sign-in has ended; sign in again") from None
        except OidcError as error:
            logger.warning("agent token exchange failed: %s", error)
            raise HTTPException(503, "the sign-in service is unavailable") from None
        sealed = seal(run_key, run_id, credential)
        await check_config(body.provider_config_id)
        try:
            job = await store.submit(run_id, session.identity(), body, session.sign_in_ref,
                                     sealed, settings.active_runs,
                                     owner_username=session.name)  # fmt: skip
        except TooManyRuns as error:
            raise HTTPException(429, str(error)) from None
        try:
            await run_queue.enqueue(run_id)
        except Exception as error:  # Redis down, or anything else: the run must not dangle
            logger.warning("run couldn't be queued: %s", type(error).__name__)
            await store.mark_not_queued(run_id)
            raise HTTPException(503, "the run couldn't be queued; submit it again") from None
        return summary(job, session.identity())

    @router.get("/api/runs")
    async def list_runs(
        session: Annotated[WebSession, Depends(signed_in)],
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        before: datetime | None = None,
        before_id: uuid.UUID | None = None,
        scope: Scope = "all",
        package: Annotated[str | None, Query(max_length=255)] = None,
        member: Annotated[str | None, Query(max_length=255)] = None,
        state: str | None = None,
        outcome: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[RunSummary]:
        """The runs you may see, newest first (DS-93 adds the search; every part is optional).

        ``scope``: ``all`` (yours and, as a team admin, your members'), ``mine``, or ``team``
        (your members' only; refused with 403 if you administer no team). ``package`` and
        ``member`` match part of the name, any case. ``outcome`` matches only runs with a report.
        ``since`` and ``until`` bound when the run was submitted. Next page: ``before`` and
        ``before_id``, the last run's ``created_at`` and ``id``.
        """
        if state is not None and state not in JOB_STATES:
            raise HTTPException(422, f"state must be one of: {', '.join(JOB_STATES)}")
        if outcome is not None and outcome not in OUTCOME_ORDER:
            raise HTTPException(422, f"outcome must be one of: {', '.join(OUTCOME_ORDER)}")
        caller = session.identity()
        where = RunFilter(scope=scope, package=package or None, member=member or None,
                          state=state, outcome=outcome, since=since, until=until)  # fmt: skip
        try:
            rows = await run_store().list_visible(caller, limit, before, before_id, where)
        except NotATeamAdmin:
            raise HTTPException(403, "you don't administer a team") from None
        return [summary(job, caller, found) for job, found in rows]

    @router.get("/api/runs/{run_id}")
    async def run_detail(
        run_id: uuid.UUID, session: Annotated[WebSession, Depends(signed_in)]
    ) -> RunDetail:
        store, caller = run_store(), session.identity()
        job = await store.get(run_id, caller)
        if job is None:
            raise not_found()
        steps = [
            StepView(
                step=s.step,
                node=s.node,
                tool=s.tool,
                status=s.status,
                error=s.error,
                started_at=s.started_at,
                finished_at=s.finished_at,
            )
            for s in await store.steps(run_id)
        ]
        report = await store.report(run_id)
        has_report = report is not None
        return RunDetail(
            **summary(job, caller, report.outcome if report else None).model_dump(),
            model=model_used(job.model_config_snapshot),
            steps=steps,
            guard_decisions=await store.guard_decisions(run_id),
            has_report=has_report,
        )

    @router.get("/api/runs/{run_id}/report")
    async def run_report(
        run_id: uuid.UUID, session: Annotated[WebSession, Depends(signed_in)]
    ) -> ReportView:
        store = run_store()
        if await store.get(run_id, session.identity()) is None:
            raise not_found()
        report = await store.report(run_id)
        if report is None:
            raise HTTPException(404, "this run has no report yet")
        return ReportView(
            outcome=report.outcome, floor=report.floor, rules_version=report.rules_version,
            summary=report.summary, claims=report.claims,
            model_report_rejected=report.model_report_rejected, created_at=report.created_at,
        )  # fmt: skip

    @router.post("/api/runs/{run_id}/cancel")
    async def cancel(
        run_id: uuid.UUID, session: Annotated[WebSession, Depends(csrf_checked)]
    ) -> RunSummary:
        store, caller = run_store(), session.identity()
        job = await store.get(run_id, caller)
        if job is None:
            raise not_found()
        if job.owner_sub != caller.subject:
            raise HTTPException(403, "only the run's owner can cancel it")
        if not await store.cancel(run_id, caller.subject):
            raise HTTPException(409, "this run has already finished")
        updated = await store.get(run_id, caller)
        return summary(updated or job, caller)

    # --- Model settings: admins manage, everyone picks (DS-83, DS-85) --------------------------

    def config_store() -> ConfigStore:
        if configs is None:
            raise HTTPException(503, "model settings aren't available on this server")
        return configs

    def is_manager(session: WebSession) -> bool:
        return MANAGER_ROLE in session.roles

    def managing(session: WebSession) -> ConfigStore:
        """The store, for an admin on an instance that has model settings at all."""
        store = config_store()
        if not is_manager(session):
            raise HTTPException(403, "only DepScout's admins manage model settings")
        if not config_policy.allow_user_keys:
            raise HTTPException(403, "this instance doesn't have model settings")
        return store

    async def check_config(config_id: uuid.UUID | None) -> None:
        """A run may name any of the instance's settings, while the instance still allows it."""
        if config_id is None:
            return
        config = await config_store().get(config_id)
        if config is None:
            raise HTTPException(404, "no model setting with this ID")
        if problem := config_policy.problem(config.provider, config.base_url):
            raise HTTPException(400, f"that model setting can't be used: {problem}")

    @router.get("/api/provider-configs")
    async def list_configs(session: Annotated[WebSession, Depends(signed_in)]) -> ConfigList:
        manager = is_manager(session)
        allowed = config_policy.allow_user_keys
        return ConfigList(
            allowed=allowed,
            can_manage=manager and allowed,
            providers=list(config_policy.providers()) if manager else [],
            base_urls=list(config_policy.base_urls()) if manager else [],
            configs=await config_store().list(manager) if allowed else [],
        )

    @router.post("/api/provider-configs", status_code=201)
    async def add_config(
        body: ConfigRequest, session: Annotated[WebSession, Depends(csrf_checked)]
    ) -> ConfigView:
        store = managing(session)
        if problem := config_policy.problem(body.provider, body.base_url):
            raise HTTPException(400, problem)
        try:
            return await store.add(session.subject, body, master, config_policy)
        except TooManyConfigs:
            raise HTTPException(409, "there are too many model settings; remove one") from None
        except SecretError:
            raise HTTPException(503, "API keys can't be stored on this server") from None

    @router.post("/api/provider-configs/{config_id}/test", status_code=202)
    async def test_config(
        config_id: uuid.UUID, session: Annotated[WebSession, Depends(csrf_checked)]
    ) -> ConfigView:
        store = managing(session)
        if queue is None:
            raise HTTPException(503, "tests aren't available on this server")
        refusal = await limiter.hit(
            [(f"{user_key(session.subject)}:config-tests", Limit(TESTS_PER_MINUTE, 60))]
        )
        if refusal is not None:
            raise HTTPException(
                429,
                f"too many tests: {refusal.limit.describe()} per admin",
                headers={"Retry-After": str(refusal.retry_after)},
            )
        if not await store.mark_test(config_id, requested=True):
            raise HTTPException(404, "no model setting with this ID")
        try:
            await queue.enqueue_probe(config_id)
        except Exception as error:  # Redis down: the setting mustn't show "testing" for ever
            logger.warning("test couldn't be queued: %s", type(error).__name__)
            await store.mark_test(config_id, requested=False)
            raise HTTPException(503, "the test couldn't be queued; try again") from None
        config = await store.get(config_id)
        if config is None:
            raise HTTPException(404, "no model setting with this ID")
        return config

    @router.delete("/api/provider-configs/{config_id}", status_code=204)
    async def remove_config(
        config_id: uuid.UUID, session: Annotated[WebSession, Depends(csrf_checked)]
    ) -> Response:
        try:
            removed = await managing(session).remove(config_id)
        except ConfigInUse:
            raise HTTPException(409, "a run that hasn't finished uses this setting") from None
        if not removed:
            raise HTTPException(404, "no model setting with this ID")
        return Response(status_code=204)

    app.include_router(router)
    return app
