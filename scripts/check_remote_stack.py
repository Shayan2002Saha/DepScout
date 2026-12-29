"""Check the running Compose stack end to end: the Phase 2 gate and what it rests on (DS-47).

    docker compose -f deploy/compose/docker-compose.yml up -d --build
    docker compose -f deploy/compose/docker-compose.yml cp \\
        proxy:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
    uv run python scripts/check_remote_stack.py [--ca caddy-root.crt]

It logs in as the stack's test accounts (dev-user, dev-admin, dev-outsider) through the test client
`depscout-dev-test`, with the passwords and client secret `depscout-setup` wrote to
deploy/compose/.env. It prints a PASS or FAIL line per check and never prints a secret or a token.
It needs the live internet (an assessment fetches from PyPI, OSV and GitHub), so it is a manual
check, not part of CI. Running it uses up some of dev-outsider's rate limit for the current minute.
"""

import argparse
import asyncio
import base64
import hashlib
import html
import json
import os
import re
import secrets
import subprocess
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
# The app file includes the MCP stack's file, so this reaches every service, whichever file the
# stack was started with (DS-58).
DOCKER = ["docker"]
COMPOSE = ["docker", "compose", "-f", str(ROOT / "deploy" / "compose" / "docker-compose.app.yml")]
APP_SERVICES = {"api", "postgres", "ollama", "agent", "web"}
OUTCOMES = {"avoid", "adopt_with_caution", "no_blocking_findings", "needs_review"}
ENV_FILE = ROOT / "deploy" / "compose" / ".env"
BASE = "https://localhost"
PASSWORDS = {"dev-user": "DEPSCOUT_DEV_USER_PASSWORD", "dev-admin": "DEPSCOUT_DEV_ADMIN_PASSWORD"}
GUARD_POLICY = "v2"  # the guards' current policy (DS-86)
MCP_URL = f"{BASE}/mcp"
TOKEN_URL = f"{BASE}/auth/realms/depscout/protocol/openid-connect/token"
TOOL_SCOPES = "registry:read vuln:read analysis:static assess:run jobs:read"
ALL_TOOLS = {
    "get_package_metadata", "list_versions", "check_provenance", "osv_lookup", "typosquat_check",
    "diff_versions", "static_scan", "assess_package", "get_job_status", "get_job_result",
}  # fmt: skip
ANALYSIS_TOOLS = {"diff_versions", "static_scan"}  # need the verified or admin role
NETWORK_PROBE = (
    "import os, socket\n"
    "def blocked(f):\n"
    "    try:\n"
    "        f(); return False\n"
    "    except Exception:\n"
    "        return True\n"
    "print(blocked(lambda: socket.getaddrinfo('pypi.org', 443)),"
    " blocked(lambda: socket.create_connection(('1.1.1.1', 443), timeout=3)),"
    " sorted(n for _, n in socket.if_nameindex()),"
    " any(w in k for k in os.environ for w in ('REDIS', 'TOKEN', 'PASSWORD', 'SECRET')))\n"
)


@dataclass
class Result:
    name: str
    passed: bool
    detail: str
    skipped: bool = False  # not applicable: the web app's services aren't running


# --- Logging in and calling -----------------------------------------------------------------


def read_env() -> dict[str, str]:
    if not ENV_FILE.exists():
        raise SystemExit(f"{ENV_FILE} not found: run `uv run depscout-setup` first")
    pairs = (line.split("=", 1) for line in ENV_FILE.read_text().splitlines() if "=" in line)
    return {key.strip(): value.strip() for key, value in pairs if not key.startswith("#")}


async def token(env: dict[str, str], user: str, scope: str = TOOL_SCOPES) -> str:
    password = env[f"DEPSCOUT_DEV_{user.removeprefix('dev-').upper()}_PASSWORD"]
    async with httpx.AsyncClient(timeout=30) as http:
        response = await http.post(
            TOKEN_URL,
            data={
                "client_id": "depscout-dev-test",
                "client_secret": env["DEPSCOUT_TEST_CLIENT_SECRET"],
                "grant_type": "password",
                "username": user,
                "password": password,
                "scope": f"openid {scope}",
            },
        )
    if response.status_code != 200:
        raise RuntimeError(f"Keycloak refused the login for {user} (HTTP {response.status_code})")
    access: str = response.json()["access_token"]
    return access


async def tool_names(bearer: str) -> set[str]:
    from fastmcp import Client

    async with Client(MCP_URL, auth=bearer) as client:
        return {tool.name for tool in await client.list_tools()}


async def call(bearer: str, tool: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
    """(succeeded, structured result or error text); a new connection per call."""
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    async with Client(MCP_URL, auth=bearer) as client:
        try:
            result = await client.call_tool(tool, arguments)
        except ToolError as error:
            return False, str(error)
    return True, result.structured_content


async def wait_for_job(bearer: str, job_id: str, seconds: float = 300) -> dict[str, Any]:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ok, status = await call(bearer, "get_job_status", {"job_id": job_id})
        if not ok:
            raise RuntimeError(f"polling failed: {status}")
        if status["state"] in ("succeeded", "failed"):
            done: dict[str, Any] = status
            return done
        await asyncio.sleep(2)
    raise RuntimeError(f"job not finished within {seconds:g} seconds")


def compose(*args: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(  # noqa: S603
        [*COMPOSE, *args], capture_output=True, text=True, timeout=180, check=False, env=env
    )
    return done.stdout + done.stderr


def docker(*args: str) -> str:
    done = subprocess.run(  # noqa: S603
        [*DOCKER, *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return done.stdout + done.stderr


# --- The checks -----------------------------------------------------------------------------


async def check_gate(env: dict[str, str]) -> Result:
    user = await tool_names(await token(env, "dev-user"))
    admin = await tool_names(await token(env, "dev-admin"))
    passed = user == ALL_TOOLS - ANALYSIS_TOOLS and admin == ALL_TOOLS
    return Result(
        "Phase 2 gate: tools/list follows the token's scopes",
        passed,
        f"dev-user sees {len(user)} (no {', '.join(sorted(ALL_TOOLS - user)) or '-'}), "
        f"dev-admin sees {len(admin)}",
    )


async def check_call_refused(env: dict[str, str]) -> Result:
    ok, answer = await call(
        await token(env, "dev-user"), "static_scan", {"name": "idna", "version": "3.10"}
    )
    refused = not ok and "scope" in str(answer).lower()
    return Result(
        "A hidden tool can't be called anyway",
        refused,
        f"dev-user calling static_scan: {'refused' if refused else 'ALLOWED'}",
    )


async def check_no_login(env: dict[str, str]) -> Result:
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"accept": "application/json, text/event-stream"}
    no_scope = await token(env, "dev-user", scope="")  # a real login, but not for DepScout
    async with httpx.AsyncClient(timeout=30) as http:
        anonymous = await http.post(MCP_URL, json=request, headers=headers)
        wrong = await http.post(
            MCP_URL, json=request, headers={**headers, "authorization": f"Bearer {no_scope}"}
        )
    passed = anonymous.status_code == 401 and wrong.status_code == 401
    return Result(
        "No way in without a login for DepScout",
        passed,
        f"no token: HTTP {anonymous.status_code}; a token without DepScout's audience: "
        f"HTTP {wrong.status_code}",
    )


async def check_assessment_and_ownership(env: dict[str, str]) -> list[Result]:
    user, admin = await token(env, "dev-user"), await token(env, "dev-admin")
    outsider = await token(env, "dev-outsider")
    ok, job = await call(user, "assess_package", {"name": "idna", "version": "3.10"})
    if not ok:
        failed = Result("An assessment runs on the worker and the scanner", False, str(job))
        return [failed]
    status = await wait_for_job(user, job["job_id"])
    ok, outcome = await call(user, "get_job_result", {"job_id": job["job_id"]})
    checks = outcome["result"]["checks"] if ok and status["state"] == "succeeded" else {}
    scan = checks.get("static_scan", {}).get("status") if isinstance(checks, dict) else None
    results = [
        Result(
            "An assessment runs on the worker and the scanner",
            status["state"] == "succeeded" and scan == "completed",
            f"idna 3.10: job {status['state']}, outcome "
            f"{outcome['result']['outcome']['outcome'] if ok else '-'}, static_scan {scan}",
        )
    ]
    sees = [
        (await call(who, "get_job_status", {"job_id": job["job_id"]}))[0]
        for who in (admin, outsider)
    ]
    results.append(
        Result(
            "A job is visible only to its owner and their team admins",
            sees == [True, False],
            f"dev-user's job: dev-admin (admin of team dev) "
            f"{'sees it' if sees[0] else 'DOES NOT see it'}, dev-outsider "
            f"{'SEES IT' if sees[1] else 'gets no job with this ID'}",
        )
    )
    return results


async def check_rate_limits(env: dict[str, str]) -> Result:
    from fastmcp import Client
    from fastmcp.exceptions import ToolError

    limit = int(env.get("DEPSCOUT_LIMIT_QUICK_PER_MINUTE") or 60)
    flooder, other = await token(env, "dev-outsider"), await token(env, "dev-admin")
    allowed, refusal = 0, ""
    async with Client(MCP_URL, auth=flooder) as client:
        # Fixed one-minute windows: a flood that crosses a minute boundary can get up to twice the
        # limit through (EXPLANATION §5.13), so allow for that before expecting a refusal.
        for _ in range(2 * limit + 5):
            try:
                await client.call_tool("typosquat_check", {"name": "reqeusts"})
                allowed += 1
            except ToolError as error:
                refusal = str(error)
                break
    other_ok, _ = await call(other, "typosquat_check", {"name": "reqeusts"})
    passed = 0 < allowed <= 2 * limit and "rate limit reached" in refusal and other_ok
    return Result(
        "One user flooding is limited, another is not",
        passed,
        f"dev-outsider: refused after {allowed} calls (limit {limit} per minute); "
        f"dev-admin meanwhile: {'allowed' if other_ok else 'REFUSED'}",
    )


async def check_account_page(env: dict[str, str]) -> Result:
    """The account page's token must name the user and carry their account roles (DS-51)."""
    realm_admin = f"{BASE}/auth/admin/realms/depscout"
    async with httpx.AsyncClient(timeout=30) as http:
        login = await http.post(
            f"{BASE}/auth/realms/master/protocol/openid-connect/token",
            data={
                "client_id": "admin-cli",
                "grant_type": "password",
                "username": "admin",
                "password": env["KEYCLOAK_ADMIN_PASSWORD"],
            },
        )
        headers = {"authorization": f"Bearer {login.json()['access_token']}"}
        client = (
            await http.get(
                f"{realm_admin}/clients", params={"clientId": "account-console"}, headers=headers
            )
        ).json()[0]["id"]
        user = (
            await http.get(
                f"{realm_admin}/users",
                params={"username": "dev-user", "exact": "true"},
                headers=headers,
            )
        ).json()[0]["id"]
        sample = (
            await http.get(
                f"{realm_admin}/clients/{client}/evaluate-scopes/generate-example-access-token",
                params={"userId": user, "scope": "openid"},
                headers=headers,
            )
        ).json()
    roles = (sample.get("resource_access") or {}).get("account", {}).get("roles", [])
    passed = "sub" in sample and "manage-account" in roles
    return Result(
        "The account page's token names the user",
        passed,
        f"user ID {'present' if 'sub' in sample else 'MISSING'}, account roles: "
        f"{', '.join(roles) or 'NONE'} (else the page says 'Something went wrong')",
    )


async def check_consent_page(env: dict[str, str]) -> Result:
    """The consent page links to the account page and to sign-out (DS-51)."""
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as http:
        page = await http.get(
            f"{BASE}/auth/realms/depscout/protocol/openid-connect/auth",
            params={
                "client_id": "depscout-cli",  # a client that asks for consent, like MCP clients
                "response_type": "code",
                "redirect_uri": "http://127.0.0.1:9999/callback",
                "scope": "openid registry:read",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        action = html.unescape(re.search(r'action="([^"]+)"', page.text).group(1))  # type: ignore[union-attr]
        consent = await http.post(
            action,
            data={"username": "dev-user", "password": env["DEPSCOUT_DEV_USER_PASSWORD"]},
        )
        # Keycloak may pass through a "login-actions" step before the consent page.
        while consent.status_code in (302, 303) and "/login-actions/" in consent.headers.get(
            "location", ""
        ):
            consent = await http.get(consent.headers["location"])
    if consent.status_code in (302, 303):
        return Result(
            "The consent page links to the account page and sign-out",
            False,
            f"no consent page: sent to {consent.headers.get('location', '?').split('?')[0]}",
        )
    links = {html.unescape(href) for href in re.findall(r'href="([^"]+)"', consent.text)}
    text = html.unescape(re.sub(r"<[^>]+>", " ", consent.text))
    passed = (
        consent.status_code == 200
        and "Didn't type your password just now?" in text  # an apostrophe Keycloak renders right
        and "/auth/realms/depscout/account" in links
        and "/auth/realms/depscout/protocol/openid-connect/logout" in links
    )
    return Result(
        "The consent page links to the account page and sign-out",
        passed,
        "the check-who line and both links shown"
        if passed
        else f"HTTP {consent.status_code}, links: {sorted(links)}",
    )


def check_server_copies(since: str) -> Result:
    counts: dict[str, int] = {}
    for line in compose("logs", "--since", since, "mcp-server").splitlines():
        if '"POST /mcp' in line:
            copy = line.split("|", 1)[0].strip()
            counts[copy] = counts.get(copy, 0) + 1
    passed = len(counts) >= 2 and all(count > 0 for count in counts.values())
    spread = ", ".join(f"{copy} {count}" for copy, count in sorted(counts.items()))
    return Result(
        "Requests spread over the server copies, any copy answers for any job",
        passed,
        f"MCP requests during this run: {spread or 'none found in the logs'}",
    )


def check_isolation() -> list[Result]:
    probe = compose("exec", "-T", "scanner", "python", "-c", NETWORK_PROBE).strip().splitlines()
    last = probe[-1] if probe else ""
    scanner_ok = last.startswith("True True ['lo'] False")
    guarddog = compose("exec", "-T", "worker", "sh", "-c", "test -e /opt/scanners && echo present")
    return [
        Result(
            "The scanner has no network and no secrets",
            scanner_ok,
            f"DNS blocked, internet blocked, interfaces, secrets present: {last or 'no answer'}",
        ),
        Result(
            "The worker has no GuardDog",
            "present" not in guarddog,
            "GuardDog only in the scanner image" if "present" not in guarddog else "FOUND",
        ),
    ]


async def sign_in(
    browser: httpx.AsyncClient, env: dict[str, str], user: str = "dev-user"
) -> tuple[dict[str, str], httpx.Response, httpx.Response, httpx.Response]:
    """Sign in to the web app as ``user`` (dev-user, or dev-admin), as a browser does: the login
    URL's query, and the answers from the start, the return to the app, and the session."""
    from urllib.parse import parse_qs, urlsplit

    start = await browser.get(f"{BASE}/app/login")
    login_url = start.headers.get("location", "")
    query = {k: v[0] for k, v in parse_qs(urlsplit(login_url).query).items()}
    page = await browser.get(login_url)
    form = re.search(r'id="kc-form-login"[^>]*action="([^"]+)"', page.text)
    if form is None:
        raise RuntimeError("no Keycloak login form for the web app")
    sent = await browser.post(
        html.unescape(form.group(1)),
        data={"username": user, "password": env[PASSWORDS[user]]},
    )
    back = await browser.get(sent.headers.get("location", ""))
    me = await browser.get(f"{BASE}/app/api/session")
    return query, start, back, me


async def check_web_app(env: dict[str, str]) -> list[Result]:
    """The web app's sign-in, CSRF and sign-out, as a browser does them (DS-58)."""
    results: list[Result] = []
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as browser:
        query, start, back, me = await sign_in(browser, env)
        user = me.json().get("user", {}) if me.status_code == 200 else {}
        seen = " ".join(
            r.text + json.dumps(dict(r.headers.multi_items())) for r in (start, back, me)
        )
        cookie = next(
            (h for h in back.headers.get_list("set-cookie") if "__Host-depscout_session" in h), ""
        )
        flags = all(f in cookie.lower() for f in ("httponly", "secure", "samesite=lax", "path=/"))
        results.append(
            Result(
                "The web app signs in with the password, PKCE, and a cookie only",
                query.get("prompt") == "login"
                and query.get("code_challenge_method") == "S256"
                and back.status_code == 303
                and user.get("name") == "dev-user"
                and "dev" in user.get("teams", [])
                and flags
                and "eyJ" not in seen,  # no JWT (ID or access token) reached the browser
                f"prompt={query.get('prompt')}, PKCE {query.get('code_challenge_method')}; "
                f"signed in as {user.get('name')} (teams {user.get('teams')}); session cookie "
                f"{'HttpOnly, Secure, SameSite=Lax' if flags else 'FLAGS MISSING'}; tokens in "
                f"the browser: {'FOUND' if 'eyJ' in seen else 'none'}",
            )
        )
        csrf = me.json().get("csrf_token", "") if me.status_code == 200 else ""
        no_token = await browser.post(f"{BASE}/app/logout")
        other_site = await browser.post(
            f"{BASE}/app/logout",
            headers={"origin": "https://evil.example", "x-csrf-token": csrf},
        )
        results.append(
            Result(
                "Changing requests need the CSRF token and DepScout's own origin",
                no_token.status_code == 403 and other_site.status_code == 403,
                f"without the token: HTTP {no_token.status_code}; from another site: HTTP "
                f"{other_site.status_code}",
            )
        )
        # Runs (DS-59): submit and cancel one; submit another and leave it for sign-out.
        headers = {"x-csrf-token": csrf}
        run = {"name": "idna", "version": "3.10"}
        first = (await browser.post(f"{BASE}/app/api/runs", json=run, headers=headers)).json()
        first_id = uuid.UUID(first["id"])  # parsed: only ever a UUID in the commands below
        in_queue = f"redis-cli --user depscout zscore arq:pipeline {first_id}"
        queued = compose("exec", "-T", "redis", "sh", "-c", in_queue)
        stored = sql(
            "SELECT state, agent_credential IS NOT NULL, owner_teams::text "  # noqa: S608 (UUID)
            f"FROM jobs WHERE id = '{first_id}'"
        )
        cancel_url = f"{BASE}/app/api/runs/{first_id}/cancel"
        cancelled = (await browser.post(cancel_url, headers=headers)).json()
        second = (await browser.post(f"{BASE}/app/api/runs", json=run, headers=headers)).json()
        second_id = uuid.UUID(second["id"])
        results.append(
            Result(
                "A run is stored, queued with its ID only, and cancelled",
                first.get("state") == "queued"
                and queued.strip() not in ("", "(nil)")
                # An agent worker may have taken it already (DS-62).
                and stored.split("|", 1)[0] in ("queued", "running", "waiting_on_tool")
                and stored.endswith("|t|{dev}")
                and cancelled.get("state") == "cancelled",
                f"submitted: {first.get('state')}; in arq:pipeline: "
                f"{'yes' if queued.strip() not in ('', '(nil)') else 'NO'}; "
                f"row: {stored or 'none'} "
                f"(state | sealed credential | owner's teams); cancelled: {cancelled.get('state')}",
            )
        )
        out = await browser.post(f"{BASE}/app/logout", headers={"x-csrf-token": csrf})
        after = await browser.get(f"{BASE}/app/api/session")
        # Still signed in to Keycloak in this browser? Ask for a login without a password.
        # (depscout-web requires PKCE on every login, so the probe sends a challenge too.)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        silent = await browser.get(
            f"{BASE}/auth/realms/depscout/protocol/openid-connect/auth",
            params={"client_id": "depscout-web", "response_type": "code", "scope": "openid",
                    "redirect_uri": f"{BASE}/app/callback", "prompt": "none",
                    "state": secrets.token_urlsafe(8),
                    "code_challenge": challenge.rstrip(b"=").decode(),
                    "code_challenge_method": "S256"},
        )  # fmt: skip
        still_in = "code=" in silent.headers.get("location", "")
        results.append(
            Result(
                "Signing out ends the web app's login only",
                out.status_code == 200 and after.status_code == 401 and still_in,
                f"sign-out: HTTP {out.status_code}; the web app afterwards: HTTP "
                f"{after.status_code}; the browser still signed in to Keycloak: "
                f"{'yes' if still_in else 'NO'}",
            )
        )
        stopped = sql(
            "SELECT state, state_reason, agent_credential IS NULL FROM jobs "  # noqa: S608 (UUID)
            f"WHERE id = '{second_id}'"
        )
        role = sql("SELECT string_agg(DISTINCT usename, ',') FROM pg_stat_activity "
                   "WHERE datname = 'depscout' AND application_name = ''")  # fmt: skip
        results.append(
            Result(
                "Signing out stops the sign-in's runs; the API logs in as depscout_api",
                stopped == "needs_review|authorization ended: you signed out|t"
                and "depscout_api" in role.split(","),
                f"the other run after sign-out: {stopped or 'none'}; database logins: {role}",
            )
        )
    return results


async def check_web_pages() -> Result:
    """The web app's pages come from the web container, with strict headers (DS-64)."""
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as browser:
        page = await browser.get(f"{BASE}/app/")
        deep = await browser.get(f"{BASE}/app/runs/{uuid.uuid4()}")  # a link into the app
        script = re.search(r'src="(/app/assets/[^"]+\.js)"', page.text)
        built = await browser.get(f"{BASE}{script.group(1)}") if script else None
        missing = await browser.get(f"{BASE}/app/assets/no-such-file.js")
        api = await browser.get(f"{BASE}/app/api/session")
    policy = page.headers.get("content-security-policy", "")
    strict = (
        "script-src 'self'" in policy
        and "frame-ancestors 'none'" in policy
        and "unsafe-inline" not in policy
        and "<script>" not in page.text  # no inline script for the policy to have to allow
    )
    return Result(
        "The web app's pages are served with strict headers, deep links work",
        page.status_code == 200
        and "text/html" in page.headers.get("content-type", "")
        and strict
        and deep.status_code == 200
        and deep.text == page.text
        and built is not None
        and built.status_code == 200
        and "immutable" in built.headers.get("cache-control", "")
        and missing.status_code == 404
        and api.status_code == 401,  # the App API's routes still reach the App API
        f"page: HTTP {page.status_code}, policy {'strict' if strict else 'MISSING OR LOOSE'}; "
        f"deep link: HTTP {deep.status_code}; script: HTTP "
        f"{built.status_code if built else 'not found'}; a missing file: HTTP "
        f"{missing.status_code}; /app/api/session: HTTP {api.status_code}",
    )


async def check_agent_run(env: dict[str, str], seconds: float = 600) -> list[Result]:
    """A run goes from the web app to a report on an agent worker, as the user (DS-62)."""
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as browser:
        *_, me = await sign_in(browser, env)
        headers = {"x-csrf-token": me.json()["csrf_token"]}
        run = {"name": "idna", "version": "3.10", "question": "Is this version safe to use?"}
        submitted = (await browser.post(f"{BASE}/app/api/runs", json=run, headers=headers)).json()
        run_id = uuid.UUID(submitted["id"])  # parsed: only ever a UUID in the queries below
        started, detail = time.monotonic(), {}
        while time.monotonic() - started < seconds:
            detail = (await browser.get(f"{BASE}/app/api/runs/{run_id}")).json()
            if detail.get("finished_at"):
                break
            await asyncio.sleep(3)
        took = time.monotonic() - started
        report = (await browser.get(f"{BASE}/app/api/runs/{run_id}/report")).json()
        await browser.post(f"{BASE}/app/logout", headers=headers)
    steps = detail.get("steps", [])
    row = sql(
        "SELECT agent_credential IS NULL, input_tokens > 0, model_config_snapshot->>'model' "  # noqa: S608 (UUID)
        f"FROM jobs WHERE id = '{run_id}'"
    )
    kept = sql(f"SELECT count(*) FROM langgraph.checkpoints WHERE thread_id = '{run_id}'")  # noqa: S608 (UUID)
    decisions = sql(
        "SELECT count(*), count(*) FILTER (WHERE policy_version = '" + GUARD_POLICY + "'), "  # noqa: S608 (UUID)
        "count(*) FILTER (WHERE source = 'logprobs'), count(*) FILTER (WHERE verdict = 'flag'), "
        f"count(*) FILTER (WHERE guard = 'claim') FROM guard_decisions WHERE job_id = '{run_id}'"
    )
    tools = [s.get("tool") for s in steps]
    logs = compose("logs", "--no-log-prefix", "--since", "15m", "agent")
    return [
        Result(
            "A run finishes on an agent worker, with its steps and a report",
            detail.get("state") in ("succeeded", "needs_review")
            and tools[:1] == ["assess_package"]
            and all(s.get("status") == "completed" for s in steps[:1])
            and report.get("outcome") in OUTCOMES,
            f"{detail.get('state')} in {took:.0f} s ({detail.get('state_reason') or 'no reason'}); "
            f"steps: {', '.join(f'{s.get("tool")} {s.get("status")}' for s in steps) or 'none'}; "
            f"outcome {report.get('outcome')} (floor {report.get('floor')})",
        ),
        Result(
            "A finished run keeps no credential and no checkpoints",
            row.startswith("t|t|") and kept == "0",
            f"credential deleted | tokens counted | model: {row or 'none'}; checkpoints: {kept}",
        ),
        Result(
            "The run's guard decisions are stored, judged by its own model (Phase 4)",
            _decisions_ok(decisions),
            _decisions_detail(decisions),
        ),
        Result(
            "The agent called the tools as the user, never logging a token or the question",
            "eyJ" not in logs and run["question"] not in logs and bool(steps),
            f"{len(steps)} tool steps over MCP; tokens or the question in the agent's log: "
            f"{'FOUND' if 'eyJ' in logs or run['question'] in logs else 'none'}",
        ),
    ]


def _decisions_ok(row: str) -> bool:
    """Some decisions, all under the current policy and from log-probabilities (DS-79, DS-86)."""
    try:
        total, current, logprobs, _, _ = (int(n) for n in row.split("|"))
    except ValueError:
        return False
    return total > 0 and current == total and logprobs == total


def _decisions_detail(row: str) -> str:
    try:
        total, current, logprobs, flagged, claims = (int(n) for n in row.split("|"))
    except ValueError:
        return f"couldn't read them: {row or 'none'}"
    return (
        f"{total} decisions ({claims} on claims, {flagged} withheld or rejected); policy "
        f"{GUARD_POLICY}: {current}; from log-probabilities: {logprobs}"
    )


async def check_model_settings(env: dict[str, str]) -> list[Result]:
    """Model settings: admins manage, everyone else is refused; a key never comes back (DS-85)."""
    path = f"{BASE}/app/api/provider-configs"
    dummy = "sk-check-" + secrets.token_hex(12)  # stands for an API key; never printed
    async with (
        httpx.AsyncClient(timeout=30, follow_redirects=False) as admin,
        httpx.AsyncClient(timeout=30, follow_redirects=False) as user,
    ):
        *_, admin_me = await sign_in(admin, env, "dev-admin")
        *_, user_me = await sign_in(user, env, "dev-user")
        ha = {"x-csrf-token": admin_me.json()["csrf_token"]}
        hu = {"x-csrf-token": user_me.json()["csrf_token"]}
        admin_view = (await admin.get(path)).json()
        user_view = (await user.get(path)).json()
        setting = {"label": "stack check", "provider": "ollama", "model": "qwen3.5:4b"}
        refused = await user.post(path, headers=hu, json=setting | {"api_key": dummy})
        added_status, leaked, removed = None, False, None
        if admin_view.get("allowed"):
            added = await admin.post(path, headers=ha, json=setting | {"api_key": dummy})
            added_status = added.status_code
            listed = await admin.get(path)
            leaked = dummy in added.text or dummy in listed.text
            if added.status_code == 201:
                config = added.json()["id"]
                removed = (await admin.delete(f"{path}/{config}", headers=ha)).status_code
        for browser, headers in ((admin, ha), (user, hu)):
            await browser.post(f"{BASE}/app/logout", headers=headers)
    allowed = bool(admin_view.get("allowed"))
    results = [
        Result(
            "Only admins manage model settings (DS-85)",
            refused.status_code == 403
            and user_view.get("can_manage") is False
            and admin_view.get("can_manage") is allowed,
            f"dev-user adding: HTTP {refused.status_code}, can_manage "
            f"{user_view.get('can_manage')}; dev-admin can_manage {admin_view.get('can_manage')} "
            f"(settings {'on' if allowed else 'off'} on this instance)",
        )
    ]
    if allowed:
        results.append(
            Result(
                "An admin's API key is sealed and never comes back",
                added_status == 201 and not leaked and removed == 204,
                f"added: HTTP {added_status}; key in an answer: {'FOUND' if leaked else 'no'}; "
                f"removed: HTTP {removed}",
            )
        )
    return results


# The live Phase 3 gate (DS-65): a short time budget for the run, so arq's claim on it lapses after
# 120 + 30 + 10 s instead of about 17 minutes.
GATE_AGENT_ENV = {"DEPSCOUT_AGENT_RUN_SECONDS": "120", "DEPSCOUT_AGENT_ARQ_GRACE": "30"}


async def check_phase3_gate(env: dict[str, str]) -> list[Result]:
    """A run's worker is killed while a tool job runs; the other worker resumes it, and each step
    reached the MCP servers exactly once (DS-65). Scales the agent to two workers for the gate,
    and back to one afterwards."""
    since = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    compose("up", "-d", "--no-deps", "--scale", "agent=2", "agent",
            env={**os.environ, **GATE_AGENT_ENV})  # fmt: skip
    workers = compose("ps", "-q", "agent").split()
    try:
        deadline = time.monotonic() + 120
        while not all("Test connection" in docker("logs", w) for w in workers):
            if time.monotonic() > deadline:
                raise RuntimeError("the two agent workers didn't start")
            await asyncio.sleep(2)
        async with httpx.AsyncClient(timeout=30, follow_redirects=False) as browser:
            *_, me = await sign_in(browser, env)
            headers = {"x-csrf-token": me.json()["csrf_token"]}
            run = {"name": "idna", "version": "3.10"}
            submitted = (
                await browser.post(f"{BASE}/app/api/runs", json=run, headers=headers)
            ).json()
            run_id = uuid.UUID(submitted["id"])  # parsed: only ever a UUID in the queries below
            # Kill the worker while the assessment's tool job runs: its ID stored, no result yet.
            in_flight = (
                "SELECT count(*) FROM job_steps s LEFT JOIN tool_results r ON r.step_id = s.id "  # noqa: S608 (UUID)
                f"WHERE s.job_id = '{run_id}' AND s.step = 1 AND s.tool_job_id IS NOT NULL "
                "AND r.step_id IS NULL"
            )
            deadline = time.monotonic() + 120
            while sql(in_flight) != "1":
                if time.monotonic() > deadline:
                    raise RuntimeError("the run's tool job was never seen in flight")
                await asyncio.sleep(0.1)
            killed = next(w for w in workers if f"run {run_id} started, try 1" in docker("logs", w))
            docker("update", "--restart=no", killed)  # so the other worker must take it over
            docker("kill", killed)
            started = time.monotonic()
            detail: dict[str, Any] = {}
            while time.monotonic() - started < 480:
                detail = (await browser.get(f"{BASE}/app/api/runs/{run_id}")).json()
                if detail.get("finished_at"):
                    break
                await asyncio.sleep(5)
            took = time.monotonic() - started
            report = (await browser.get(f"{BASE}/app/api/runs/{run_id}/report")).json()
            await browser.post(f"{BASE}/app/logout", headers=headers)
        other = next(w for w in workers if w != killed)
        other_log = docker("logs", other)
        killed_log = docker("logs", killed)
        steps = [
            line.split("|")
            for line in sql(
                "SELECT step, tool, args_hash, status FROM job_steps "  # noqa: S608 (UUID)
                f"WHERE job_id = '{run_id}' ORDER BY step"
            ).splitlines()
            if line
        ]
        calls = compose("logs", "--no-log-prefix", "--since", since, "mcp-server")
    finally:
        compose("up", "-d", "--no-deps", "--scale", "agent=1", "agent")  # back to the usual
    counted = {
        f"{tool} (step {step})": calls.count(f"tool call {tool} args={args_hash} ")
        for step, tool, args_hash, _ in steps
    }
    resumed = f"run {run_id} started, try 2" in other_log
    return [
        Result(
            "Phase 3 gate: a killed worker's run is resumed by the other worker",
            f"run {run_id} started, try 1" in killed_log
            and resumed
            and "polling its earlier tool job" in other_log
            and detail.get("state") in ("succeeded", "needs_review")
            and report.get("outcome") is not None,
            f"worker {killed[:12]} killed during the assessment job; worker {other[:12]} "
            f"{'resumed it (try 2), polling the same job' if resumed else 'DID NOT resume it'}; "
            f"{detail.get('state')} {took:.0f} s after the kill, outcome {report.get('outcome')}",
        ),
        Result(
            "Phase 3 gate: no tool call was repeated (counted at the MCP servers)",
            bool(counted)
            and all(n == 1 for n in counted.values())
            and all(status == "completed" for *_, status in steps),
            ", ".join(f"{name}: {n} call{'s' if n != 1 else ''}" for name, n in counted.items())
            or "no steps",
        ),
    ]


def sql(query: str) -> str:
    """One query on the stack's Postgres, as the database's owner, from inside its container."""
    out = compose("exec", "-T", "postgres", "psql", "-U", "depscout", "-d", "depscout",
                  "-tA", "-c", query)  # fmt: skip
    return out.strip()


def check_phase3_services() -> list[Result]:
    """Postgres and Ollama answer, each only on its own internal network (DS-56)."""
    ready = compose("exec", "-T", "postgres", "pg_isready", "-U", "depscout", "-d", "depscout")
    models = compose("exec", "-T", "ollama", "ollama", "list")
    model = read_env().get("DEPSCOUT_LLM_MODEL") or "qwen3.5:4b"
    # From an MCP server copy: neither name resolves, since it isn't on their networks.
    reach = compose(
        "exec", "-T", "mcp-server", "python", "-c",
        "import socket\n"
        "def found(h):\n"
        "    try:\n"
        "        socket.getaddrinfo(h, None); return True\n"
        "    except OSError:\n"
        "        return False\n"
        "print(found('postgres'), found('ollama'))",
    ).strip()  # fmt: skip
    # From Ollama: no DNS and no route out (its image has bash, not Python).
    out = compose(
        "exec", "-T", "ollama", "bash", "-c",
        "getent hosts pypi.org >/dev/null && echo dns; "
        "timeout 5 bash -c 'exec 3<>/dev/tcp/1.1.1.1/443' 2>/dev/null && echo internet; echo done",
    ).strip()  # fmt: skip
    return [
        Result(
            "Postgres and Ollama answer, with the model in place",
            "accepting connections" in ready and model in models,
            f"Postgres: {'ready' if 'accepting' in ready else ready or 'no answer'}; "
            f"model {model}: {'present' if model in models else 'MISSING'}",
        ),
        Result(
            "The MCP server can't reach Postgres or Ollama",
            reach.endswith("False False"),
            f"postgres, ollama resolvable from mcp-server: {reach or 'no answer'}",
        ),
        Result(
            "Ollama has no internet",
            out.endswith("done") and "dns" not in out and "internet" not in out,
            f"DNS and internet from ollama: {out.replace(chr(10), ' ') or 'no answer'}",
        ),
    ]


# --- Running --------------------------------------------------------------------------------


async def run(ca: Path, gate: bool = False) -> list[Result]:
    os.environ["SSL_CERT_FILE"] = str(ca)  # the stack's own certificate authority
    env = read_env()
    since = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    results: list[Result] = []
    steps: list[Callable[[], Awaitable[Result | list[Result]]]] = [
        lambda: check_gate(env),
        lambda: check_call_refused(env),
        lambda: check_no_login(env),
        lambda: check_assessment_and_ownership(env),
        lambda: check_rate_limits(env),
        lambda: check_account_page(env),
        lambda: check_consent_page(env),
    ]
    app_running = set(compose("ps", "--status", "running", "--services").split()) >= APP_SERVICES
    if app_running:
        steps.append(check_web_pages)
        steps.append(lambda: check_web_app(env))
        steps.append(lambda: check_agent_run(env))
        steps.append(lambda: check_model_settings(env))
        if gate:
            steps.append(lambda: check_phase3_gate(env))
    for step in steps:
        try:
            outcome = await step()
        except Exception as error:  # a broken step is a failure, not a crash of the whole run
            outcome = Result("(a check could not run)", False, f"{type(error).__name__}: {error}")
        results.extend(outcome if isinstance(outcome, list) else [outcome])
    results.append(check_server_copies(since))
    results.extend(check_isolation())
    if app_running:
        results.extend(check_phase3_services())
    else:
        results.append(
            Result(
                "The web app, Postgres and Ollama",
                True,
                "not running: the stack was started with docker-compose.yml only (MCP stack)",
                skipped=True,
            )
        )
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--ca", type=Path, default=ROOT / "caddy-root.crt",
                        help="Caddy's root certificate (default: ./caddy-root.crt)")  # fmt: skip
    parser.add_argument("--json", action="store_true", help="print the results as JSON")
    parser.add_argument(
        "--gate",
        action="store_true",
        help="also run the Phase 3 gate (DS-65): kills an agent worker mid-run; takes minutes",
    )
    args = parser.parse_args()
    if not args.ca.is_file():
        raise SystemExit(f"{args.ca} not found: copy Caddy's root certificate out (see --help)")
    results = asyncio.run(run(args.ca, gate=args.gate))
    if args.json:
        print(json.dumps([r.__dict__ for r in results], indent=1))
    else:
        width = max(len(r.name) for r in results)
        for r in results:
            mark = "SKIP" if r.skipped else ("PASS" if r.passed else "FAIL")
            print(f"{mark}  {r.name.ljust(width)}  {r.detail}")
        ran = [r for r in results if not r.skipped]
        skipped = len(results) - len(ran)
        print(f"\n{sum(r.passed for r in ran)}/{len(ran)} checks passed"
              + (f" ({skipped} skipped)" if skipped else ""))  # fmt: skip
    sys.exit(0 if all(r.passed for r in results) else 1)


if __name__ == "__main__":
    main()
