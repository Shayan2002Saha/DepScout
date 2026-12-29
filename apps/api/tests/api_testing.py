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
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, insert, select, update
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from depscout_api.app import create_app
from depscout_api.oidc import Oidc
from depscout_api.providers import ConfigPolicy
from depscout_api.runs import RunStore
from depscout_api.sessions import MemoryStore, Sealer, Sessions
from depscout_api.settings import ApiSettings
from depscout_core.ratelimit import MemoryCounter
from depscout_store.migrate import engine_url
from depscout_store.tables import FINISHED_STATES, GuardDecision, Job, JobStep, Report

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


EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
RUN_KEY = secrets.token_bytes(32)

DEV_USER = {
    "sub": "user-1",
    "preferred_username": "dev-user",
    "realm_access": {"roles": ["user"]},
    "groups": ["/teams/dev"],
}
DEV_ADMIN = {
    "sub": "admin-1",
    "preferred_username": "dev-admin",
    "realm_access": {"roles": ["admin"]},
    "groups": ["/teams/dev", "/teams/dev/admins"],
}
OUTSIDER = {
    "sub": "outsider-1",
    "preferred_username": "dev-outsider",
    "realm_access": {"roles": ["user"]},
    "groups": [],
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
    refresh_tokens: dict[str, dict[str, Any]] = field(default_factory=dict)  # -> user with sid
    access_tokens: dict[str, dict[str, Any]] = field(default_factory=dict)
    exchanges: list[dict[str, str]] = field(default_factory=list)  # each exchange's form
    agent_tokens: list[str] = field(default_factory=list)  # refresh tokens given to the agent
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
        """Tokens for a sign-in; ``user`` carries the sign-in's ``sid`` (one per login)."""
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
        self.access_tokens[access] = user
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
        if form.get("grant_type") == EXCHANGE:
            return self._exchange(form)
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
            user = login["user"] | {"sid": secrets.token_urlsafe(12)}  # a new sign-in
            return httpx.Response(200, json=self._tokens(user, query.get("nonce")))
        if form["grant_type"] == "refresh_token":
            self.refreshes += 1
            user = self.refresh_tokens.get(form.get("refresh_token", ""))
            if user is None or self.ended:
                ended = {"error": "invalid_grant", "error_description": "Session not active"}
                return httpx.Response(400, json=ended)
            return httpx.Response(200, json=self._tokens(user, None))
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    def _exchange(self, form: dict[str, str]) -> httpx.Response:
        """Standard token exchange, by the agent client, of a user's web-app access token."""
        if form.get("client_id") != "depscout-agent" or form.get("client_secret") != "agent-secret":
            return httpx.Response(401, json={"error": "unauthorized_client"})
        self.exchanges.append(form)
        if self.ended or form.get("subject_token") not in self.access_tokens:
            return httpx.Response(400, json={"error": "invalid_request",
                                             "error_description": "Invalid token"})  # fmt: skip
        refresh = "agent-" + secrets.token_urlsafe(24)
        access = secrets.token_urlsafe(24)
        self.agent_tokens.append(refresh)
        self.issued += [access, refresh]
        body = {"access_token": access, "refresh_token": refresh, "expires_in": 300,
                "refresh_expires_in": 28800}  # fmt: skip
        return httpx.Response(200, json=body)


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


def harness(**setting_changes: Any) -> Iterator[Harness]:  # without runs (DS-58)
    clock = Clock()
    keycloak = FakeKeycloak(clock)
    store = MemoryStore(clock)
    http = httpx.AsyncClient(transport=httpx.MockTransport(keycloak.handle))
    s = settings(**setting_changes)
    app = create_app(s, Sessions(store, Sealer(s.secret_key), clock), Oidc(s, http, clock),
                     MemoryCounter(clock), clock)  # fmt: skip
    with TestClient(app, base_url=PUBLIC, follow_redirects=False) as client:
        yield Harness(client, keycloak, clock, store)


# --- Runs (DS-59) ---------------------------------------------------------------------------


@dataclass
class FakeQueue:
    """Stands in for arq: records the run IDs it was given, or fails when told to."""

    queued: list[uuid.UUID] = field(default_factory=list)
    probes: list[uuid.UUID] = field(default_factory=list)  # Test connection requests (DS-85)
    fail: bool = False

    async def enqueue(self, run_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("Redis unavailable")
        self.queued.append(run_id)

    async def enqueue_probe(self, config_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("Redis unavailable")
        self.probes.append(config_id)


@dataclass
class RunsHarness(Harness):
    app: Any = None
    runs: RunStore | None = None
    queue: FakeQueue = field(default_factory=FakeQueue)
    db_url: str = ""

    @contextmanager
    def browser(self) -> Iterator["RunsHarness"]:
        """Another browser: its own cookies, so its own sign-in."""
        with TestClient(self.app, base_url=PUBLIC, follow_redirects=False) as client:
            yield replace(self, client=client, responses=[])

    def submit(self, **body: Any) -> Any:
        run = {"name": "idna", "version": "3.10"} | body
        return self.request(
            "POST", "/app/api/runs", json=run, headers={"x-csrf-token": self.csrf()}
        )


def harness_with_runs(
    db_url: str, policy: ConfigPolicy | None = None, **setting_changes: Any
) -> Iterator[RunsHarness]:
    """The App API with runs on a real Postgres at ``db_url`` (migrated), and a fake queue."""
    clock = Clock()
    keycloak = FakeKeycloak(clock)
    store = MemoryStore(clock)
    http = httpx.AsyncClient(transport=httpx.MockTransport(keycloak.handle))
    s = settings(database_url=db_url, agent_client_secret="agent-secret", run_key=RUN_KEY,
                 **setting_changes)  # fmt: skip
    # No connection pool: each test client runs the app in its own event loop.
    runs = RunStore(create_async_engine(engine_url(db_url), poolclass=NullPool))
    queue = FakeQueue()
    app = create_app(s, Sessions(store, Sealer(s.secret_key), clock), Oidc(s, http, clock),
                     MemoryCounter(clock), clock, runs=runs, queue=queue,
                     policy=policy)  # fmt: skip
    with TestClient(app, base_url=PUBLIC, follow_redirects=False) as client:
        yield RunsHarness(client, keycloak, clock, store, app=app, runs=runs, queue=queue,
                          db_url=db_url)  # fmt: skip


class FakeAgent:
    """Does to a run's rows what the agent worker will (DS-61, DS-62), as the database's owner."""

    def __init__(self, db_url: str) -> None:
        self.engine = create_engine(engine_url(db_url), poolclass=NullPool)

    def move(self, run_id: uuid.UUID, state: str) -> None:
        finished = state in FINISHED_STATES
        with self.engine.begin() as c:
            c.execute(
                update(Job).where(Job.id == run_id).values(
                    state=state, updated_at=func.now(),
                    started_at=func.coalesce(Job.started_at, func.now()),
                    finished_at=func.now() if finished else None,
                    **({"agent_credential": None} if finished else {}),
                )
            )  # fmt: skip

    def start(self, run_id: uuid.UUID, snapshot: dict[str, Any]) -> None:
        with self.engine.begin() as c:
            c.execute(update(Job).where(Job.id == run_id).values(model_config_snapshot=snapshot))

    def step(self, run_id: uuid.UUID, step: int, node: str, tool: str | None = None) -> None:
        args = hashlib.sha256(f"{tool}-{step}".encode()).hexdigest() if tool else None
        with self.engine.begin() as c:
            c.execute(insert(JobStep).values(job_id=run_id, step=step, node=node, tool=tool,
                                             args_hash=args, status="completed"))  # fmt: skip

    def guard_decision(self, run_id: uuid.UUID, step: int | None, **values: Any) -> None:
        """A guard decision, as the agent records it (DS-79); ``step`` is the step's number."""
        with self.engine.begin() as c:
            step_id = (
                None
                if step is None
                else c.execute(
                    select(JobStep.id).where(JobStep.job_id == run_id, JobStep.step == step)
                ).scalar_one()
            )
            row = {
                "guard": "injection",
                "target": "$.readme.untrusted_content",
                "content_hash": "a" * 64,
                "verdict": "flag",
                "probability": 0.87,
                "source": "logprobs",
                "threshold": 0.2,
                "policy_version": "v1",
                **values,
            }
            c.execute(insert(GuardDecision).values(job_id=run_id, step_id=step_id, **row))

    def report(self, run_id: uuid.UUID, outcome: str, floor: str) -> None:
        with self.engine.begin() as c:
            c.execute(insert(Report).values(job_id=run_id, outcome=outcome, floor=floor,
                                            rules_version="2", summary="A summary.",
                                            claims=[{"statement": "s", "steps": [1]}]))  # fmt: skip

    def row(self, run_id: uuid.UUID) -> Job:
        """The run as stored, read fresh."""
        with Session(self.engine) as session:
            job = session.get(Job, run_id)
            if job is None:
                raise LookupError(f"no run {run_id}")
            return job
