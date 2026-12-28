"""Helpers for the agent worker's tests (DS-62): a real Postgres as the agent role, a scripted
model, fake tools that ask for the user's token, and a fake Keycloak token endpoint."""

import base64
import contextlib
import secrets
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from agent_testing import FakeRunner, ScriptedProvider
from langchain_core.messages import AIMessage
from sqlalchemy import Engine, text
from store_testing import as_user, empty_database, engine

from depscout_agent.tools import ToolResult, ToolRunner, ToolSpec
from depscout_agent_worker.__main__ import checkpointer
from depscout_agent_worker.records import RunRecords
from depscout_agent_worker.run import RunnerFactory, WorkerContext
from depscout_agent_worker.settings import WorkerSettings
from depscout_llm.testing import ScriptedChatModel, calls, say
from depscout_store.credentials import seal
from depscout_store.migrate import apply_roles, upgrade

RUN_KEY = secrets.token_bytes(32)


def submit(outcome: str = "adopt_with_caution", step: int = 2) -> AIMessage:
    report = {"outcome": outcome, "summary": "S.", "claims": [{"statement": "c", "step": step}]}
    return calls(("submit_report", report))


def script() -> ScriptedChatModel:
    return ScriptedChatModel(
        answers=[calls(("osv_lookup", {"name": "urllib3"})), say("."), submit()]
    )


def settings(database_url: str = "postgresql://unused", **changes: Any) -> WorkerSettings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "redis_url": "redis://unused",
        "keycloak_url": "http://keycloak.test/auth/realms/depscout",
        "agent_client_secret": "agent-secret",
        "run_key": RUN_KEY,
        **changes,
    }
    return WorkerSettings(**values)


def env_key(key: bytes = RUN_KEY) -> str:
    return base64.urlsafe_b64encode(key).decode().rstrip("=")


@dataclass
class FakeKeycloak:
    """The token endpoint: renews a refresh token, rotating it, or refuses (sign-in ended)."""

    refuse: bool = False
    renewals: list[dict[str, str]] = field(default_factory=list)
    expires_in: int = 300

    def handler(self, request: httpx.Request) -> httpx.Response:
        form = dict(httpx.QueryParams(request.content.decode()))
        self.renewals.append(form)
        if self.refuse:
            return httpx.Response(400, json={"error": "invalid_grant"})
        n = len(self.renewals)
        return httpx.Response(
            200,
            json={
                "access_token": f"access-{n}",
                "expires_in": self.expires_in,
                "refresh_token": f"refresh-{n + 1}",
            },
        )

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@dataclass
class UserRunner:
    """FakeRunner's answers, each call made with the user's current token (as over MCP)."""

    fake: FakeRunner
    token: Any
    tokens: list[str] = field(default_factory=list)

    async def list_tools(self) -> list[ToolSpec]:
        return await self.fake.list_tools()

    async def call(
        self, name: str, arguments: dict[str, Any], *, job_id: str | None = None,
        on_job: Any = None,
    ) -> ToolResult:  # fmt: skip
        try:
            self.tokens.append(await self.token())
        except Exception as error:  # McpToolRunner turns any failure into a failed step
            return ToolResult(False, error=f"the tool couldn't be reached ({error})")
        return await self.fake.call(name, arguments)


@dataclass
class Database:
    owner_url: str
    agent_url: str
    owner: Engine

    def new_run(self, credential: str | None = "refresh-1", **columns: Any) -> uuid.UUID:
        run_id = uuid.uuid4()
        sealed = seal(RUN_KEY, run_id, credential) if credential is not None else None
        values = {"package": "urllib3", "version": "1.26.5", "question": "Safe?",
                  "provider_config_id": None, **columns}  # fmt: skip
        with self.owner.begin() as c:
            c.execute(
                text(
                    "INSERT INTO jobs (id, owner_sub, package, version, question, agent_credential,"
                    " provider_config_id) VALUES (:id, 'user-1', :package, :version, :question,"
                    " :credential, :provider_config_id)"
                ),
                {"id": run_id, "credential": sealed, **values},
            )
        return run_id

    def one(self, sql: str, **params: Any) -> Any:
        with self.owner.connect() as c:
            return c.execute(text(sql), params).one()

    def all(self, sql: str, **params: Any) -> list[Any]:
        with self.owner.connect() as c:
            return list(c.execute(text(sql), params).all())

    def cancel(self, run_id: uuid.UUID) -> None:
        with self.owner.begin() as c:
            c.execute(
                text(
                    "UPDATE jobs SET state = 'cancelled', finished_at = now(),"
                    " agent_credential = NULL WHERE id = :id"
                ),
                {"id": run_id},
            )


@contextlib.contextmanager
def database() -> Iterator[Database]:
    """A migrated database with the roles, as its owner, and the agent role's address."""
    with empty_database() as url:
        upgrade(url)
        password = secrets.token_urlsafe(24)
        apply_roles(url, {"DEPSCOUT_DB_AGENT_PASSWORD": password})
        with engine(url) as owner:
            yield Database(url, as_user(url, "depscout_agent", password), owner)


@dataclass
class Harness:
    context: WorkerContext
    keycloak: FakeKeycloak
    runners: list[UserRunner]


@contextlib.asynccontextmanager
async def harness(
    db: Database,
    model: ScriptedChatModel,
    fake: FakeRunner | None,
    keycloak: FakeKeycloak | None = None,
    clock: Any = None,
    runner_factory: RunnerFactory | None = None,
    **changes: Any,
) -> AsyncIterator[Harness]:
    """A worker context on the test database, as the agent role, with fakes around it: tools
    from ``fake`` (each call with the user's token), or from ``runner_factory``."""
    keycloak = keycloak or FakeKeycloak()
    runners: list[UserRunner] = []

    def fake_factory(_: WorkerSettings, token: Any) -> ToolRunner:
        assert fake is not None
        runners.append(UserRunner(fake, token))
        return runners[-1]

    factory = runner_factory or fake_factory

    worker_settings = settings(db.agent_url, **changes)
    records = RunRecords.connect(db.agent_url, pool_size=2)
    try:
        async with checkpointer(db.agent_url, 2) as saver, keycloak.client() as http:
            context = WorkerContext(
                worker_settings, records, ScriptedProvider(model), saver, http, factory
            )
            if clock is not None:
                context.clock = clock
            yield Harness(context, keycloak, runners)
    finally:
        await records.close()
