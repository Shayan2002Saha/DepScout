"""DepScout's database roles: each can do exactly its job (DS-59)."""

import secrets
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import ProgrammingError
from store_testing import as_user, empty_database, engine

from depscout_store.credentials import CredentialError, open_sealed, seal
from depscout_store.migrate import apply_roles, upgrade


@pytest.fixture
def api_db() -> Iterator[tuple[str, Engine]]:
    """A migrated database, its owner's address, and an engine logged in as depscout_api."""
    with empty_database() as url:
        upgrade(url)
        password = secrets.token_urlsafe(24)
        assert apply_roles(url, {"DEPSCOUT_DB_API_PASSWORD": password}) == ["depscout_api"]
        with engine(as_user(url, "depscout_api", password)) as api:
            yield url, api


@pytest.mark.postgres
def test_the_api_role_can_submit_read_and_update_a_runs_state(
    api_db: tuple[str, Engine],
) -> None:
    _, api = api_db
    with api.begin() as c:
        run_id = c.execute(
            text(
                "INSERT INTO jobs (owner_sub, package, owner_teams) "
                "VALUES ('u', 'idna', ARRAY['dev']) RETURNING id"
            )
        ).scalar_one()
        c.execute(
            text(
                "UPDATE jobs SET state = 'cancelled', finished_at = now(), "
                "state_reason = 'cancelled by you' WHERE id = :id"
            ),
            {"id": run_id},
        )
        assert c.execute(text("SELECT state FROM jobs")).scalar_one() == "cancelled"
        # Reading the agent's tables is allowed.
        c.execute(text("SELECT count(*) FROM job_steps"))
        c.execute(text("SELECT count(*) FROM tool_results"))
        c.execute(text("SELECT count(*) FROM reports"))


@pytest.mark.postgres
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE jobs SET owner_sub = 'someone-else'",  # a run's owner never changes
        "UPDATE jobs SET model_config_snapshot = '{}'",
        "DELETE FROM jobs",
        "INSERT INTO job_steps (job_id, step, node) VALUES (gen_random_uuid(), 0, 'plan')",
        "UPDATE reports SET outcome = 'no_blocking_findings'",
        "CREATE TABLE extra (id int)",
    ],
)
def test_the_api_role_can_do_nothing_else(api_db: tuple[str, Engine], statement: str) -> None:
    _, api = api_db
    with pytest.raises(ProgrammingError, match="permission denied"), api.begin() as c:
        c.execute(text(statement))


@pytest.mark.postgres
def test_setting_up_roles_again_changes_nothing_but_the_password(
    api_db: tuple[str, Engine],
) -> None:
    url, _ = api_db
    new = secrets.token_urlsafe(24)
    assert apply_roles(url, {"DEPSCOUT_DB_API_PASSWORD": new}) == ["depscout_api"]
    with engine(as_user(url, "depscout_api", new)) as api, api.connect() as c:
        assert c.execute(text("SELECT count(*) FROM jobs")).scalar_one() == 0


@pytest.mark.postgres
def test_a_password_with_quotes_is_stored_safely(api_db: tuple[str, Engine]) -> None:
    url, _ = api_db
    tricky = "it's'; DROP TABLE jobs; --"
    apply_roles(url, {"DEPSCOUT_DB_API_PASSWORD": tricky})
    encoded = "it%27s%27%3B%20DROP%20TABLE%20jobs%3B%20--"  # the same password, URL-encoded
    with engine(as_user(url, "depscout_api", encoded)) as api, api.connect() as c:
        assert c.execute(text("SELECT count(*) FROM jobs")).scalar_one() == 0


@pytest.mark.postgres
def test_without_a_password_no_role_is_touched() -> None:
    with empty_database() as url:
        upgrade(url)
        assert apply_roles(url, {}) == []


def test_a_run_credential_opens_only_for_its_run_and_key() -> None:
    key, run = secrets.token_bytes(32), uuid.uuid4()
    sealed = seal(key, run, "refresh-token")
    assert b"refresh-token" not in sealed
    assert open_sealed(key, run, sealed) == "refresh-token"
    with pytest.raises(CredentialError):
        open_sealed(key, uuid.uuid4(), sealed)  # copied into another run's row
    with pytest.raises(CredentialError):
        open_sealed(secrets.token_bytes(32), run, sealed)  # another key
