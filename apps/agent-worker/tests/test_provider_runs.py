"""Runs with the user's own model setting: the key opened in memory, for the run only (DS-83)."""

import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from agent_testing import FakeRunner, ScriptedProvider, assessment
from sqlalchemy import text
from worker_testing import Database, database, harness, script

from depscout_agent_worker.run import assessment_run, cleaned, probe_config
from depscout_llm.provider import ModelProvider, ProviderUnavailable
from depscout_llm.settings import LlmSettings
from depscout_llm.testing import ScriptedChatModel, calls
from depscout_store.secrets import MasterKey, seal_key

pytestmark = pytest.mark.anyio
MASTER = b"q" * 32
KEY = "sk-user-key-7a6b5c4d"
ALLOWING = LlmSettings(allow_user_keys=True)


@pytest.fixture
def db() -> Iterator[Database]:
    with database() as created:
        yield created


def config(
    db: Database,
    key: str | None = KEY,
    model: str = "qwen3:8b",
    provider: str = "ollama",
    base_url: str = "http://ollama:11434",
) -> uuid.UUID:
    config_id = uuid.uuid4()
    sealed = seal_key(MasterKey(MASTER), config_id, key) if key else None
    with db.owner.begin() as c:
        c.execute(
            text("INSERT INTO provider_configs (id, scope, owner, label, provider, model,"
                 " base_url, encrypted_key, data_key_wrapped, master_key_id, key_last4)"
                 " VALUES (:id, 'instance', 'instance', 'Shared', :provider, :model,"
                 " :base_url, :key, :wrapped, :kid, :last4)"),
            {"id": config_id, "model": model, "provider": provider, "base_url": base_url,
             "key": sealed.encrypted_key if sealed else None,
             "wrapped": sealed.data_key_wrapped if sealed else None,
             "kid": sealed.master_key_id if sealed else None,
             "last4": sealed.last4 if sealed else None},
        )  # fmt: skip
    return config_id


@dataclass
class Builder:
    """Stands in for provider_from_config: records what it was given, hands out a script."""

    given: list[tuple[str, str, str | None, str | None]] = field(default_factory=list)

    def __call__(
        self, settings: LlmSettings, provider: str, model: str, base_url: str | None,
        key: str | None,
    ) -> ModelProvider:  # fmt: skip
        if problem := settings.user_config_problem(provider, base_url):
            raise ProviderUnavailable(problem)
        self.given.append((provider, model, base_url, key))
        return ScriptedProvider(script(), model=model)


async def run(db: Database, run_id: uuid.UUID, builder: Builder, **context: object) -> str:
    fake = FakeRunner(results={"assess_package": assessment()})
    async with harness(db, script(), fake, master_key=MASTER) as h:
        h.context.llm = context.get("llm", ALLOWING)  # type: ignore[assignment]
        h.context.config_providers = builder
        if context.get("no_master"):
            h.context.settings = h.context.settings.__class__(
                **{**h.context.settings.__dict__, "master_key": None}
            )
        return await assessment_run({"context": h.context, "job_try": 1}, str(run_id))


@pytest.mark.postgres
async def test_a_run_uses_its_owners_setting_with_the_key_opened_for_it(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    config_id = config(db)
    run_id = db.new_run(provider_config_id=config_id)
    builder = Builder()
    assert await run(db, run_id, builder) == "succeeded"
    assert builder.given == [("ollama", "qwen3:8b", "http://ollama:11434", KEY)]
    job = db.one("SELECT model_config_snapshot FROM jobs WHERE id = :id", id=run_id)
    assert job.model_config_snapshot["model"] == "qwen3:8b"
    assert job.model_config_snapshot["provider_config_id"] == str(config_id)
    assert KEY not in caplog.text and KEY not in str(job.model_config_snapshot)


@pytest.mark.postgres
async def test_a_run_without_a_setting_uses_the_instances_default(db: Database) -> None:
    builder = Builder()
    assert await run(db, db.new_run(), builder) == "succeeded"
    assert builder.given == []


@pytest.mark.postgres
async def test_a_setting_the_instance_no_longer_allows_fails_the_run(db: Database) -> None:
    run_id = db.new_run(provider_config_id=config(db))
    assert await run(db, run_id, Builder(), llm=LlmSettings()) == "failed"
    reason = db.one("SELECT state_reason FROM jobs WHERE id = :id", id=run_id)[0]
    assert reason == (
        "the run's model setting can't be used: this instance doesn't allow users' own model "
        "settings"
    )


@pytest.mark.postgres
async def test_a_key_this_worker_cant_open_fails_the_run(db: Database) -> None:
    run_id = db.new_run(provider_config_id=config(db))
    assert await run(db, run_id, Builder(), no_master=True) == "failed"
    reason = db.one("SELECT state_reason FROM jobs WHERE id = :id", id=run_id)[0]
    assert reason == "the run's API key can't be opened on this worker"


@pytest.mark.postgres
async def test_a_setting_without_a_key_needs_no_master_key(db: Database) -> None:
    builder = Builder()
    run_id = db.new_run(provider_config_id=config(db, key=None))
    assert await run(db, run_id, builder, no_master=True) == "succeeded"
    assert builder.given[0][3] is None


@pytest.mark.postgres
async def test_a_run_uses_an_openai_compatible_setting(db: Database) -> None:
    # DS-84: Ollama's /v1, as the live run used; the instance allows openai and that address.
    llm = LlmSettings(allow_user_keys=True, allowed_providers=("ollama", "openai"),
                      allowed_base_urls=("http://ollama:11434/v1",))  # fmt: skip
    builder = Builder()
    config_id = config(db, provider="openai", base_url="http://ollama:11434/v1")
    run_id = db.new_run(provider_config_id=config_id)
    assert await run(db, run_id, builder, llm=llm) == "succeeded"
    assert builder.given == [("openai", "qwen3:8b", "http://ollama:11434/v1", KEY)]


# --- Test connection (DS-85) --------------------------------------------------------------------


class Raising(ScriptedChatModel):
    """A model whose provider refuses the key, quoting it, as OpenAI's errors do."""

    def _generate(self, *args: object, **kwargs: object) -> Any:
        raise PermissionError(f"Incorrect API key provided: {KEY}")


async def probe(db: Database, config_id: uuid.UUID, chat: ScriptedChatModel) -> str:
    def builder(settings: LlmSettings, provider: str, model: str, base_url: str | None,
                key: str | None) -> ModelProvider:  # fmt: skip
        if problem := settings.user_config_problem(provider, base_url):
            raise ProviderUnavailable(problem)
        scripted = ScriptedProvider(chat, model=model)
        # Kept as the real providers keep it, so the task can clean it from the detail.
        scripted.api_key = key  # type: ignore[attr-defined]
        return scripted

    async with harness(db, script(), FakeRunner(), master_key=MASTER) as h:
        h.context.llm = ALLOWING
        h.context.config_providers = builder
        return await probe_config({"context": h.context}, str(config_id))


@pytest.mark.postgres
async def test_a_working_setting_passes_its_test(db: Database) -> None:
    config_id = config(db)
    chat = ScriptedChatModel(answers=[calls(("add", {"a": 2, "b": 3}))])
    assert await probe(db, config_id, chat) == "passed"
    row = db.one("SELECT tested_at, test_passed, test_detail FROM provider_configs")
    assert row.tested_at and row.test_passed is True
    assert row.test_detail.startswith("a valid call to add(a=2, b=3)")


@pytest.mark.postgres
async def test_a_failing_setting_is_recorded_without_the_key(
    db: Database, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    config_id = config(db)
    assert await probe(db, config_id, Raising()) == "failed"
    row = db.one("SELECT test_passed, test_detail FROM provider_configs")
    assert row.test_passed is False
    assert row.test_detail.startswith("the model couldn't be asked: PermissionError")
    assert KEY not in row.test_detail and KEY not in caplog.text


@pytest.mark.postgres
async def test_a_setting_the_instance_no_longer_allows_fails_its_test(db: Database) -> None:
    config_id = config(db, base_url="http://keycloak:8080")
    assert await probe(db, config_id, ScriptedChatModel()) == "failed"
    detail = db.one("SELECT test_detail FROM provider_configs")[0]
    assert detail == "the model setting can't be used: that address isn't one this instance allows"


def test_a_probe_detail_never_keeps_the_key() -> None:
    assert cleaned(f"failed with {KEY} in it", KEY) == "failed with [key] in it"
    assert len(cleaned("x" * 999, None)) == 300


@pytest.mark.postgres
async def test_a_setting_that_isnt_the_instances_is_refused(db: Database) -> None:
    # Settings are the instance's, managed by admins (DS-85): an old per-user one isn't used.
    config_id = config(db)
    with db.owner.begin() as c:
        c.execute(text("UPDATE provider_configs SET scope = 'user', owner = 'user-1'"))
    run_id = db.new_run(provider_config_id=config_id)
    assert await run(db, run_id, Builder()) == "failed"
    reason = db.one("SELECT state_reason FROM jobs WHERE id = :id", id=run_id)[0]
    assert reason == "the run's model setting isn't one of DepScout's own"
