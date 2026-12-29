"""Model settings: admins manage, everyone picks; keys sealed, never shown, never echoed (DS-83,
DS-85)."""

import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from api_testing import DEV_ADMIN, OUTSIDER, FakeAgent, RunsHarness, harness_with_runs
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


# --- Admins add, list and remove; everyone else sees and picks (DS-85) -------------------------


def test_an_admins_key_is_sealed_and_only_its_last_four_characters_come_back(
    h: RunsHarness, db_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    h.sign_in(DEV_ADMIN)
    response = add(h, api_key=KEY)
    assert response.status_code == 201
    created = response.json()
    assert created["key_last4"] == "3210" and "api_key" not in created
    listed = h.request("GET", PATH)
    assert KEY not in response.text and KEY not in listed.text
    assert listed.json()["can_manage"] is True
    assert listed.json()["configs"][0]["id"] == created["id"]
    assert KEY not in caplog.text
    [row] = stored(db_url)
    assert KEY.encode() not in row.encrypted_key and row.base_url == "http://ollama:11434"
    assert open_key(MasterKey(MASTER), row.id, row.encrypted_key, row.data_key_wrapped,
                    row.master_key_id) == KEY  # fmt: skip


def test_settings_are_the_instances_and_record_which_admin_added_them(
    h: RunsHarness, db_url: str
) -> None:
    h.sign_in(DEV_ADMIN)
    add(h)
    engine = create_engine(engine_url(db_url), poolclass=NullPool)
    with engine.connect() as c:
        row = c.execute(text("SELECT scope, owner, created_by FROM provider_configs")).one()
    assert tuple(row) == ("instance", "instance", "admin-1")


def test_users_who_arent_admins_cant_add_test_or_remove(h: RunsHarness) -> None:
    with h.browser() as admin:
        admin.sign_in(DEV_ADMIN)
        config = add(admin, api_key=KEY).json()["id"]
    h.sign_in()  # dev-user: the "user" role only
    csrf = {"x-csrf-token": h.csrf()}
    assert add(h).status_code == 403
    assert h.request("POST", f"{PATH}/{config}/test", headers=csrf).status_code == 403
    assert h.request("DELETE", f"{PATH}/{config}", headers=csrf).status_code == 403
    assert "only DepScout's admins" in add(h).text
    assert h.queue.probes == []


def test_everyone_sees_the_settings_by_name_and_model_only(h: RunsHarness) -> None:
    with h.browser() as admin:
        admin.sign_in(DEV_ADMIN)
        add(admin, api_key=KEY, label="Shared GPU", model="qwen3:8b")
    h.sign_in()
    listed = h.request("GET", PATH).json()
    assert listed["allowed"] is True and listed["can_manage"] is False
    assert listed["providers"] == [] and listed["base_urls"] == []
    [config] = listed["configs"]
    assert (config["label"], config["provider"], config["model"]) == (
        "Shared GPU",
        "ollama",
        "qwen3:8b",
    )
    assert config["base_url"] is None and config["key_last4"] is None
    assert config["test_detail"] is None


def test_a_bad_request_never_echoes_the_key(h: RunsHarness) -> None:
    h.sign_in(DEV_ADMIN)
    response = add(h, model="not a model name!", api_key=KEY)
    assert response.status_code == 422
    assert KEY not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "model"]
    response = add(h, api_key={"value": KEY})  # the wrong type: FastAPI would quote it
    assert response.status_code == 422 and KEY not in response.text


def test_settings_are_refused_unless_the_instance_has_them(db_url: str) -> None:
    for h in harness_with_runs(db_url, master_key=MASTER):  # the default policy: off
        h.sign_in(DEV_ADMIN)
        listed = h.request("GET", PATH).json()
        assert listed["allowed"] is False and listed["can_manage"] is False
        assert add(h, api_key=KEY).status_code == 403


@pytest.mark.parametrize(
    "address", ["http://keycloak:8080", "http://mcp-server:8000", "http://169.254.169.254"]
)
def test_only_an_allowed_address_is_accepted(h: RunsHarness, address: str) -> None:
    h.sign_in(DEV_ADMIN)
    response = add(h, base_url=address)
    assert response.status_code == 400
    assert "address isn't one this instance allows" in response.text


def test_a_provider_that_isnt_built_is_refused(h: RunsHarness) -> None:
    h.sign_in(DEV_ADMIN)
    assert add(h, provider="anthropic").status_code == 400


def test_a_key_isnt_taken_where_there_is_no_master_key(db_url: str) -> None:
    for h in harness_with_runs(db_url, policy=ALLOWING):
        h.sign_in(DEV_ADMIN)
        assert add(h, api_key=KEY).status_code == 503
        assert add(h).status_code == 201  # no key: no master key needed


def test_the_instance_has_at_most_so_many_settings(h: RunsHarness) -> None:
    h.sign_in(DEV_ADMIN)
    for i in range(MAX_CONFIGS):
        assert add(h, label=f"c{i}").status_code == 201
    assert add(h, label="one too many").status_code == 409


def test_an_admin_removes_a_setting(h: RunsHarness) -> None:
    h.sign_in(DEV_ADMIN)
    config = add(h).json()["id"]
    path = f"{PATH}/{config}"
    assert h.request("DELETE", path, headers={"x-csrf-token": h.csrf()}).status_code == 204
    assert h.request("DELETE", path, headers={"x-csrf-token": h.csrf()}).status_code == 404
    assert h.request("GET", PATH).json()["configs"] == []


# --- Runs that name a setting -------------------------------------------------------------------


def shared(h: RunsHarness, **body: object) -> str:
    """A setting an admin added, in another browser."""
    with h.browser() as admin:
        admin.sign_in(DEV_ADMIN)
        return str(add(admin, **body).json()["id"])


def test_any_user_runs_with_a_setting_and_the_queue_carries_only_the_runs_id(
    h: RunsHarness, db_url: str
) -> None:
    config = shared(h, api_key=KEY)
    h.sign_in()  # dev-user
    response = h.submit(provider_config_id=config)
    assert response.status_code == 202
    run_id = uuid.UUID(response.json()["id"])
    assert h.queue.queued == [run_id]  # the run's ID, nothing else
    assert str(FakeAgent(db_url).row(run_id).provider_config_id) == config
    with h.browser() as other:
        other.sign_in(OUTSIDER)
        assert other.submit(provider_config_id=config).status_code == 202


def test_a_run_cant_name_a_setting_that_doesnt_exist(h: RunsHarness) -> None:
    h.sign_in()
    assert h.submit(provider_config_id=str(uuid.uuid4())).status_code == 404


def test_a_setting_the_instance_no_longer_allows_cant_be_used(db_url: str) -> None:
    for h in harness_with_runs(db_url, policy=ALLOWING, master_key=MASTER):
        h.sign_in(DEV_ADMIN)
        config = add(h).json()["id"]
    for h in harness_with_runs(db_url, master_key=MASTER):  # settings turned off since
        h.sign_in()
        response = h.submit(provider_config_id=config)
        assert response.status_code == 400 and "can't be used" in response.text


def test_a_setting_in_use_by_an_unfinished_run_cant_be_removed(h: RunsHarness, db_url: str) -> None:
    config = shared(h)
    h.sign_in()
    run_id = uuid.UUID(h.submit(provider_config_id=config).json()["id"])
    with h.browser() as admin:
        admin.sign_in(DEV_ADMIN)
        path = f"{PATH}/{config}"
        assert (
            admin.request("DELETE", path, headers={"x-csrf-token": admin.csrf()}).status_code == 409
        )
        FakeAgent(db_url).move(run_id, "succeeded")
        assert (
            admin.request("DELETE", path, headers={"x-csrf-token": admin.csrf()}).status_code == 204
        )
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


# --- Test connection (DS-85) --------------------------------------------------------------------


def test_a_test_is_queued_with_only_the_settings_id(h: RunsHarness) -> None:
    h.sign_in(DEV_ADMIN)
    config = add(h, api_key=KEY).json()["id"]
    response = h.request("POST", f"{PATH}/{config}/test", headers={"x-csrf-token": h.csrf()})
    assert response.status_code == 202 and KEY not in response.text
    assert h.queue.probes == [uuid.UUID(config)]  # the setting's ID, nothing else
    listed = h.request("GET", PATH).json()["configs"][0]
    assert listed["test_requested_at"] and listed["tested_at"] is None  # testing


def test_the_workers_answer_shows_to_admins(h: RunsHarness, db_url: str) -> None:
    h.sign_in(DEV_ADMIN)
    config = add(h).json()["id"]
    h.request("POST", f"{PATH}/{config}/test", headers={"x-csrf-token": h.csrf()})
    engine = create_engine(engine_url(db_url), poolclass=NullPool)
    with engine.begin() as c:  # what the agent worker writes
        c.execute(text("UPDATE provider_configs SET tested_at = now(), test_passed = true,"
                       " test_detail = 'a valid call to add(a=2, b=3) (1.2 s)'"))  # fmt: skip
    listed = h.request("GET", PATH).json()["configs"][0]
    assert listed["test_passed"] is True and listed["test_detail"].startswith("a valid call")
    assert listed["tested_at"] >= listed["test_requested_at"]


def test_tests_are_rate_limited(h: RunsHarness) -> None:
    h.sign_in(DEV_ADMIN)
    config = add(h).json()["id"]
    codes = [
        h.request("POST", f"{PATH}/{config}/test", headers={"x-csrf-token": h.csrf()}).status_code
        for _ in range(6)
    ]
    assert codes == [202] * 5 + [429]


def test_a_test_that_couldnt_be_queued_doesnt_show_as_testing(h: RunsHarness) -> None:
    h.sign_in(DEV_ADMIN)
    config = add(h).json()["id"]
    h.queue.fail = True
    response = h.request("POST", f"{PATH}/{config}/test", headers={"x-csrf-token": h.csrf()})
    assert response.status_code == 503
    assert h.request("GET", PATH).json()["configs"][0]["test_requested_at"] is None
