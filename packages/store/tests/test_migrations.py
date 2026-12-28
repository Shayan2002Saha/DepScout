"""The migrations build the schema the tables describe, on an empty database, and undo it."""

import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from store_testing import empty_database, engine, owned_by_new_user

from depscout_store.migrate import downgrade, engine_url, main, upgrade
from depscout_store.tables import JOB_STATES, Base

PLAN = Path(__file__).parents[3] / "docs" / "PLAN.md"
TABLES = {"jobs", "job_steps", "tool_results", "reports", "guard_decisions", "provider_configs"}


@pytest.fixture
def database() -> Iterator[str]:
    with empty_database() as url:
        yield url


def tables(url: str) -> set[str]:
    with engine(url) as e:
        return set(inspect(e).get_table_names()) - {"alembic_version"}


def schemas(url: str) -> set[str]:
    with engine(url) as e:
        return set(inspect(e).get_schema_names())


@pytest.mark.postgres
def test_the_migrations_apply_on_an_empty_database(database: str) -> None:
    upgrade(database)
    assert tables(database) == TABLES
    assert "langgraph" in schemas(database)  # empty, for LangGraph's checkpointer


@pytest.mark.postgres
def test_the_tables_match_the_migrations(database: str) -> None:
    # Whatever is added to the tables needs a migration, and the other way round.
    upgrade(database)
    with engine(database) as e, e.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, Base.metadata) == []


@pytest.mark.postgres
def test_downgrading_removes_everything_and_upgrading_again_works(database: str) -> None:
    upgrade(database)
    downgrade(database, "base")
    assert tables(database) == set()
    assert "langgraph" not in schemas(database)
    upgrade(database)
    assert tables(database) == TABLES


@pytest.mark.postgres
def test_downgrading_never_deletes_langgraph_checkpoints(database: str) -> None:
    upgrade(database)
    with engine(database) as e, e.begin() as connection:
        connection.execute(text("CREATE TABLE langgraph.checkpoints (id int)"))
    with pytest.raises(DBAPIError, match=r"other objects depend on it"):
        downgrade(database, "base")
    assert tables(database) == TABLES  # the whole downgrade was rolled back


def test_the_job_states_are_plans_lifecycle() -> None:
    # PLAN.md, "Job lifecycle": `queued → running → (waiting_on_tool ↔ running) → ...`
    section = PLAN.read_text().split("### Job lifecycle", 1)[1]
    lifecycle = re.search(r"`([^`]+)`", section)
    assert lifecycle is not None
    in_plan = list(dict.fromkeys(re.findall(r"[a-z_]+", lifecycle.group(1))))
    assert sorted(in_plan) == sorted(JOB_STATES)


@pytest.mark.parametrize(
    ("given", "used"),
    [
        ("postgresql://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
        ("postgres://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
        ("postgresql+psycopg://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
    ],
)
def test_the_address_always_uses_psycopg_3(given: str, used: str) -> None:
    assert engine_url(given) == used


def test_the_command_needs_an_address_and_never_takes_one_as_an_argument(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DEPSCOUT_DATABASE_URL", raising=False)
    with pytest.raises(SystemExit) as exit_:
        main(["upgrade"])
    assert exit_.value.code == 2
    assert "DEPSCOUT_DATABASE_URL" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["postgresql://u:secret@h/d"])  # not a valid action: refused, not used


@pytest.mark.postgres
def test_the_command_works_for_the_databases_owner_and_never_prints_the_password(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The database's owner, not a superuser: as in a deployment where DepScout owns its database.
    with owned_by_new_user(database) as url:
        monkeypatch.setenv("DEPSCOUT_DATABASE_URL", url)
        main(["upgrade"])
        main(["current"])
        printed = capsys.readouterr()
        password = urlsplit(url).password
        assert password and password not in printed.out and password not in printed.err
        assert tables(url) == TABLES
