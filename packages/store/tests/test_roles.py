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
                "INSERT INTO jobs (owner_sub, owner_username, package, owner_teams) "
                "VALUES ('u', 'dev-user', 'idna', ARRAY['dev']) RETURNING id"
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
        assert c.execute(text("SELECT owner_username FROM jobs")).scalar_one() == "dev-user"
        # Reading the agent's tables is allowed.
        c.execute(text("SELECT count(*) FROM job_steps"))
        c.execute(text("SELECT count(*) FROM tool_results"))
        c.execute(text("SELECT count(*) FROM reports"))
        c.execute(text("SELECT count(*) FROM guard_decisions"))


@pytest.mark.postgres
@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE jobs SET owner_sub = 'someone-else'",  # a run's owner never changes
        "UPDATE jobs SET owner_username = 'someone-else'",  # nor their name on it (DS-93)
        "UPDATE jobs SET model_config_snapshot = '{}'",
        "DELETE FROM jobs",
        "INSERT INTO job_steps (job_id, step, node) VALUES (gen_random_uuid(), 0, 'plan')",
        "UPDATE reports SET outcome = 'no_blocking_findings'",
        "CREATE TABLE extra (id int)",
        "INSERT INTO guard_decisions (job_id, guard, target, content_hash, verdict, threshold, "
        "policy_version, reason) VALUES (gen_random_uuid(), 'claim', 'claim 0', repeat('a', 64), "
        "'inconclusive', 0.5, 'v1', 'r')",  # the agent records guard decisions
        "DELETE FROM guard_decisions",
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


@pytest.fixture
def agent_db() -> Iterator[tuple[str, Engine]]:
    """A migrated database, its owner's address, and an engine logged in as depscout_agent."""
    with empty_database() as url:
        upgrade(url)
        password = secrets.token_urlsafe(24)
        assert apply_roles(url, {"DEPSCOUT_DB_AGENT_PASSWORD": password}) == ["depscout_agent"]
        with engine(url) as owner, owner.begin() as c:
            c.execute(text("INSERT INTO jobs (owner_sub, package) VALUES ('u', 'idna')"))
        with engine(as_user(url, "depscout_agent", password)) as agent:
            yield url, agent


@pytest.mark.postgres
def test_the_agent_role_can_run_and_record_an_assessment(agent_db: tuple[str, Engine]) -> None:
    _, agent = agent_db
    with agent.begin() as c:
        run_id = c.execute(text("SELECT id FROM jobs")).scalar_one()
        c.execute(text("UPDATE jobs SET state = 'running', started_at = now() WHERE id = :id"),
                  {"id": run_id})  # fmt: skip
        step = c.execute(
            text("INSERT INTO job_steps (job_id, step, node, tool, args_hash) "
                 "VALUES (:id, 1, 'assess', 'assess_package', repeat('a', 64)) RETURNING id"),
            {"id": run_id},
        ).scalar_one()  # fmt: skip
        # A slow tool's job, kept as soon as it's handed out (DS-63).
        c.execute(text("UPDATE job_steps SET tool_job_id = 'job-1' WHERE id = :s"), {"s": step})
        done = "UPDATE job_steps SET status = 'completed', finished_at = now() WHERE id = :s"
        c.execute(text(done), {"s": step})
        result = "INSERT INTO tool_results (step_id, result, size_bytes) VALUES (:s, '{}', 2)"
        c.execute(text(result), {"s": step})
        # A guard decision on that step's result, recorded and read back (DS-79).
        c.execute(
            text("INSERT INTO guard_decisions (job_id, step_id, guard, target, content_hash, "
                 "verdict, probability, source, threshold, policy_version) VALUES (:id, :s, "
                 "'injection', '$.readme.untrusted_content', repeat('b', 64), 'pass', 0.05, "
                 "'logprobs', 0.2, 'v1')"),
            {"id": run_id, "s": step},
        )  # fmt: skip
        assert c.execute(text("SELECT verdict FROM guard_decisions")).scalar_one() == "pass"
        c.execute(
            text("INSERT INTO reports (job_id, outcome, floor, rules_version, summary) "
                 "VALUES (:id, 'avoid', 'avoid', '2', 's')"),
            {"id": run_id},
        )  # fmt: skip
        c.execute(
            text("UPDATE jobs SET state = 'succeeded', finished_at = now(), "
                 "agent_credential = NULL, input_tokens = 10, output_tokens = 5 WHERE id = :id"),
            {"id": run_id},
        )  # fmt: skip
        c.execute(text("CREATE TABLE langgraph.checkpoints (id int)"))  # the checkpointer's own


@pytest.mark.postgres
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO jobs (owner_sub, package) VALUES ('x', 'y')",  # runs come from the App API
        "DELETE FROM jobs",
        "UPDATE jobs SET owner_sub = 'someone-else'",
        "UPDATE jobs SET package = 'other'",
        "UPDATE job_steps SET tool = 'other'",
        "UPDATE tool_results SET size_bytes = 1",
        "UPDATE reports SET outcome = 'no_blocking_findings'",
        "DELETE FROM reports",
        "UPDATE guard_decisions SET verdict = 'pass'",  # an audit record, never rewritten
        "DELETE FROM guard_decisions",
        "CREATE TABLE public.extra (id int)",
    ],
)
def test_the_agent_role_can_do_nothing_else(agent_db: tuple[str, Engine], statement: str) -> None:
    _, agent = agent_db
    with pytest.raises(ProgrammingError, match="permission denied"), agent.begin() as c:
        c.execute(text(statement))
