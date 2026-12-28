"""Users' own model settings: keys sealed, never shown, never echoed (DS-83)."""

import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from api_testing import OUTSIDER, FakeAgent, RunsHarness, harness_with_runs
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool
from store_testing import empty_database

from depscout_api.providers import MAX_CONFIGS, ConfigPolicy
from depscout_llm.settings import LlmSettings
from depscout_store.migrate import engine_url, upgrade
from depscout_store.secrets import MasterKey, open_key

pytestmark = pytest.mark.postgres
MASTER = b"k" * 32
KEY = "sk-live-9f8e7d6c5b4a3210"
ALLOWING = ConfigPolicy(allow_user_keys=True)
PATH = "/app/api/provider-configs"


@pytest.fixture
def db_url() -> Iterator[str]:
    with empty_database() as url:
        upgrade(url)
        yield url


@pytest.fixture
def h(db_url: str) -> Iterator[RunsHarness]:
    yield from harness_with_runs(db_url, policy=ALLOWING, master_key=MASTER)


def add(h: RunsHarness, **body: object) -> Any:
    config = {"label": "My GPU box", "provider": "ollama", "model": "qwen3:8b"} | body
    return h.request("POST", PATH, json=config, headers={"x-csrf-token": h.csrf()})


def stored(db_url: str) -> list[Any]:
    engine = create_engine(engine_url(db_url), poolclass=NullPool)
    with engine.connect() as c:
        return list(c.execute(text(
            "SELECT id, encrypted_key, data_key_wrapped, master_key_id, key_last4, base_url"
            " FROM provider_configs ORDER BY created_at"
        )).all())  # fmt: skip


# --- Adding, listing, removing ----------------------------------------------------------------


def test_a_key_is_sealed_and_only_its_last_four_characters_come_back(
    h: RunsHarness, db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    h.sign_in()
    response = add(h, api_key=KEY)
    assert response.status_code == 201
    created = response.json()
    assert created["key_last4"] == "3210" and "api_key" not in created
    listed = h.request("GET", PATH)
    assert KEY not in response.text and KEY not in listed.text
    assert listed.json()["configs"][0]["id"] == created["id"]
    assert KEY not in caplog.text
    [row] = stored(db_url)
    assert KEY.encode() not in row.encrypted_key and row.base_url == "http://ollama:11434"
    assert open_key(MasterKey(MASTER), row.id, row.encrypted_key, row.data_key_wrapped,
                    row.master_key_id) == KEY  # fmt: skip


def test_a_config_without_a_key_has_no_key_parts(h: RunsHarness, db_url: str) -> None:
    h.sign_in()
    assert add(h).json()["key_last4"] is None
    [row] = stored(db_url)
    assert row.encrypted_key is None and row.master_key_id is None


def test_a_bad_request_never_echoes_the_key(h: RunsHarness) -> None:
    h.sign_in()
    response = add(h, model="not a model name!", api_key=KEY)
    assert response.status_code == 422
    assert KEY not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "model"]
    response = add(h, api_key={"value": KEY})  # the wrong type: FastAPI would quote it
    assert response.status_code == 422 and KEY not in response.text


def test_users_configs_are_refused_unless_the_instance_allows_them(db_url: str) -> None:
    for h in harness_with_runs(db_url, master_key=MASTER):  # the default policy: off
        h.sign_in()
        assert h.request("GET", PATH).json()["allowed"] is False
        response = add(h, api_key=KEY)
        assert response.status_code == 403


@pytest.mark.parametrize(
    "address", ["http://keycloak:8080", "http://mcp-server:8000", "http://169.254.169.254"]
)
def test_only_an_allowed_address_is_accepted(h: RunsHarness, address: str) -> None:
    h.sign_in()
    response = add(h, base_url=address)
    assert response.status_code == 400
    assert "address isn't one this instance allows" in response.text


def test_a_provider_that_isnt_built_is_refused(h: RunsHarness) -> None:
    h.sign_in()
    assert add(h, provider="anthropic").status_code == 400


def test_a_key_isnt_taken_where_there_is_no_master_key(db_url: str) -> None:
    for h in harness_with_runs(db_url, policy=ALLOWING):
        h.sign_in()
        assert add(h, api_key=KEY).status_code == 503
        assert add(h).status_code == 201  # no key: no master key needed


def test_each_user_sees_and_removes_only_their_own(h: RunsHarness) -> None:
    h.sign_in()
    mine = add(h, api_key=KEY).json()["id"]
    with h.browser() as other:
        other.sign_in(OUTSIDER)
        assert other.request("GET", PATH).json()["configs"] == []
        gone = other.request("DELETE", f"{PATH}/{mine}", headers={"x-csrf-token": other.csrf()})
        assert gone.status_code == 404
    assert (
        h.request("DELETE", f"{PATH}/{mine}", headers={"x-csrf-token": h.csrf()}).status_code == 204
    )
    assert h.request("GET", PATH).json()["configs"] == []


def test_a_user_has_at_most_so_many_configs(h: RunsHarness) -> None:
    h.sign_in()
    for i in range(MAX_CONFIGS):
        assert add(h, label=f"c{i}").status_code == 201
    assert add(h, label="one too many").status_code == 409


# --- Runs that name a config -------------------------------------------------------------------


def test_a_run_names_its_owners_config_and_the_queue_carries_only_its_id(
    h: RunsHarness, db_url: str
) -> None:
    h.sign_in()
    config = add(h, api_key=KEY).json()["id"]
    response = h.submit(provider_config_id=config)
    assert response.status_code == 202
    run_id = uuid.UUID(response.json()["id"])
    assert h.queue.queued == [run_id]  # the run's ID, nothing else
    assert str(FakeAgent(db_url).row(run_id).provider_config_id) == config


def test_a_run_cant_name_someone_elses_config(h: RunsHarness) -> None:
    h.sign_in()
    config = add(h).json()["id"]
    with h.browser() as other:
        other.sign_in(OUTSIDER)
        response = other.request("POST", "/app/api/runs", json={"name": "idna",
                                 "provider_config_id": config},
                                 headers={"x-csrf-token": other.csrf()})  # fmt: skip
        assert response.status_code == 404


def test_a_config_the_instance_no_longer_allows_cant_be_used(db_url: str) -> None:
    for h in harness_with_runs(db_url, policy=ALLOWING, master_key=MASTER):
        h.sign_in()
        config = add(h).json()["id"]
    for h in harness_with_runs(db_url, master_key=MASTER):  # user configs turned off since
        h.sign_in()
        response = h.submit(provider_config_id=config)
        assert response.status_code == 400 and "can't be used" in response.text


def test_a_config_in_use_by_an_unfinished_run_cant_be_removed(h: RunsHarness, db_url: str) -> None:
    h.sign_in()
    config = add(h).json()["id"]
    run_id = uuid.UUID(h.submit(provider_config_id=config).json()["id"])
    path = f"{PATH}/{config}"
    assert h.request("DELETE", path, headers={"x-csrf-token": h.csrf()}).status_code == 409
    FakeAgent(db_url).move(run_id, "succeeded")
    assert h.request("DELETE", path, headers={"x-csrf-token": h.csrf()}).status_code == 204
    assert FakeAgent(db_url).row(run_id).provider_config_id is None  # the run keeps its snapshot


# --- The App API's copy of the policy matches the model layer's --------------------------------


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"DEPSCOUT_LLM_ALLOW_USER_KEYS": "true"},
        {"DEPSCOUT_LLM_ALLOW_USER_KEYS": "true", "DEPSCOUT_LLM_ALLOWED_PROVIDERS": "ollama,openai"},
        {"DEPSCOUT_LLM_ALLOW_USER_KEYS": "true", "DEPSCOUT_LLM_BASE_URL": "http://gpu:11434/",
         "DEPSCOUT_LLM_ALLOWED_BASE_URLS": "http://gpu:11434, https://llm.example/"},
    ],
)  # fmt: skip
def test_the_api_and_the_worker_judge_configs_alike(env: dict[str, str]) -> None:
    api, worker = ConfigPolicy.from_env(env), LlmSettings.from_env(env)
    for provider in ("ollama", "openai", "anthropic"):
        for address in (None, "http://ollama:11434", "http://gpu:11434", "https://llm.example",
                        "http://keycloak:8080", "https://api.openai.com/v1"):  # fmt: skip
            assert api.problem(provider, address) == worker.user_config_problem(provider, address)
