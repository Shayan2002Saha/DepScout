"""Envelope encryption of provider API keys, and who can read them (DS-83)."""

import secrets
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from store_testing import as_user, empty_database, engine

from depscout_store.migrate import apply_roles, upgrade
from depscout_store.secrets import MasterKey, SecretError, open_key, seal_key

MASTER = MasterKey(b"m" * 32)
KEY = "sk-test-0123456789abcdef"


def test_a_sealed_key_opens_only_for_its_config_and_master_key() -> None:
    config = uuid.uuid4()
    sealed = seal_key(MASTER, config, KEY)
    assert sealed.last4 == "cdef" and KEY.encode() not in sealed.encrypted_key
    parts = (sealed.encrypted_key, sealed.data_key_wrapped, sealed.master_key_id)
    assert open_key(MASTER, config, *parts) == KEY
    with pytest.raises(SecretError):
        open_key(MASTER, uuid.uuid4(), *parts)  # copied into another row
    with pytest.raises(SecretError, match="another master key"):
        open_key(MasterKey(b"x" * 32), config, *parts)
    altered = bytes([sealed.encrypted_key[0] ^ 1]) + sealed.encrypted_key[1:]
    with pytest.raises(SecretError):
        open_key(MASTER, config, altered, sealed.data_key_wrapped, sealed.master_key_id)


def test_each_config_gets_its_own_data_key() -> None:
    config = uuid.uuid4()
    first, second = seal_key(MASTER, config, KEY), seal_key(MASTER, config, KEY)
    assert first.data_key_wrapped != second.data_key_wrapped
    assert first.encrypted_key != second.encrypted_key


def test_neither_key_shows_in_a_repr() -> None:
    sealed = seal_key(MASTER, uuid.uuid4(), KEY)
    assert KEY not in repr(sealed) and "mmmm" not in repr(MASTER)
    assert repr(sealed) == f"SealedKey(master_key_id={MASTER.key_id!r}, last4='cdef')"


def test_a_short_key_shows_nothing() -> None:
    assert seal_key(MASTER, uuid.uuid4(), "abcd").last4 == ""


def test_the_master_key_is_read_as_setup_writes_it() -> None:
    written = secrets.token_urlsafe(32)
    assert len(MasterKey.from_text(written).key) == 32
    with pytest.raises(SecretError, match="32 bytes"):
        MasterKey.from_text("c2hvcnQ")


# --- In the database -------------------------------------------------------------------------

INSERT = text(
    "INSERT INTO provider_configs (id, scope, owner, label, provider, model, base_url,"
    " encrypted_key, data_key_wrapped, master_key_id, key_last4) VALUES (:id, 'user', 'u',"
    " 'Mine', 'ollama', 'qwen3.5:4b', 'http://ollama:11434', :key, :wrapped, :kid, :last4)"
)


@pytest.fixture
def roles() -> Iterator[tuple[Engine, Engine, Engine]]:
    """The database's owner, the App API's role and the agent's role."""
    with empty_database() as url:
        upgrade(url)
        api_password, agent_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        apply_roles(
            url,
            {
                "DEPSCOUT_DB_API_PASSWORD": api_password,
                "DEPSCOUT_DB_AGENT_PASSWORD": agent_password,
            },
        )
        with (
            engine(url) as owner,
            engine(as_user(url, "depscout_api", api_password)) as api,
            engine(as_user(url, "depscout_agent", agent_password)) as agent,
        ):
            yield owner, api, agent


def sealed_row(config: uuid.UUID) -> dict[str, object]:
    sealed = seal_key(MASTER, config, KEY)
    return {"id": config, "key": sealed.encrypted_key, "wrapped": sealed.data_key_wrapped,
            "kid": sealed.master_key_id, "last4": sealed.last4}  # fmt: skip


@pytest.mark.postgres
def test_the_api_seals_keys_but_can_never_read_them_back(
    roles: tuple[Engine, Engine, Engine],
) -> None:
    _, api, agent = roles
    config = uuid.uuid4()
    with api.begin() as c:
        c.execute(INSERT, sealed_row(config))
        row = c.execute(text("SELECT label, key_last4 FROM provider_configs")).one()
        assert tuple(row) == ("Mine", "cdef")
    for column in ("encrypted_key", "data_key_wrapped", "*"):
        with pytest.raises(ProgrammingError, match="permission denied"), api.begin() as c:
            c.execute(text(f"SELECT {column} FROM provider_configs"))  # noqa: S608
    with agent.begin() as c:  # the agent opens it, for a run
        row = c.execute(
            text("SELECT encrypted_key, data_key_wrapped, master_key_id FROM provider_configs")
        ).one()
    assert open_key(MASTER, config, *row) == KEY


@pytest.mark.postgres
def test_the_agent_can_only_read_configs(roles: tuple[Engine, Engine, Engine]) -> None:
    _, _, agent = roles
    for statement in (
        "UPDATE provider_configs SET model = 'other'",
        "DELETE FROM provider_configs",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"), agent.begin() as c:
            c.execute(text(statement))


@pytest.mark.postgres
def test_a_key_is_all_its_parts_or_none(roles: tuple[Engine, Engine, Engine]) -> None:
    owner, _, _ = roles
    row = sealed_row(uuid.uuid4()) | {"last4": None}
    with pytest.raises(IntegrityError, match="ck_provider_configs_key_parts"), owner.begin() as c:
        c.execute(INSERT, row)
    without = {"id": uuid.uuid4(), "key": None, "wrapped": None, "kid": None, "last4": None}
    with owner.begin() as c:
        c.execute(INSERT, without)  # a config with no key (a local model)


@pytest.mark.postgres
def test_a_config_a_run_names_cant_be_deleted(roles: tuple[Engine, Engine, Engine]) -> None:
    owner, _, _ = roles
    config = uuid.uuid4()
    with owner.begin() as c:
        c.execute(INSERT, sealed_row(config))
        c.execute(
            text("INSERT INTO jobs (owner_sub, package, provider_config_id) VALUES ('u', 'x', :c)"),
            {"c": config},
        )
    with pytest.raises(IntegrityError, match="fk_jobs_provider_config_id"), owner.begin() as c:
        c.execute(text("DELETE FROM provider_configs"))


@pytest.mark.postgres
def test_the_api_asks_for_a_test_and_only_the_agent_answers_it(
    roles: tuple[Engine, Engine, Engine],
) -> None:
    owner, api, agent = roles
    with owner.begin() as c:
        c.execute(INSERT, sealed_row(uuid.uuid4()))
    with api.begin() as c:
        c.execute(text("UPDATE provider_configs SET test_requested_at = now()"))
    with pytest.raises(ProgrammingError, match="permission denied"), api.begin() as c:
        c.execute(text("UPDATE provider_configs SET test_passed = true"))  # not its answer
    with agent.begin() as c:
        c.execute(text("UPDATE provider_configs SET tested_at = now(), test_passed = true,"
                       " test_detail = 'ok'"))  # fmt: skip
    with pytest.raises(ProgrammingError, match="permission denied"), agent.begin() as c:
        c.execute(text("UPDATE provider_configs SET base_url = 'http://elsewhere'"))
