"""``depscout-migrate``: bring DepScout's Postgres database to the current schema.

    DEPSCOUT_DATABASE_URL=postgresql://depscout:...@postgres:5432/depscout depscout-migrate

The address comes from the environment only, never from the command line (where ``ps`` would
show the password), and is never printed. Alembic runs with its configuration built here, so no
``alembic.ini`` is needed.

After migrating, it sets up DepScout's database roles (``ROLES``): each role whose password is in
the environment is created or given that password, then granted exactly what it needs, every run.
Roles belong to the whole Postgres server, so they're deployment configuration, not migrations.
"""

import argparse
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, pool, text

URL_VARIABLE = "DEPSCOUT_DATABASE_URL"
MIGRATIONS = Path(__file__).parent / "migrations"


def engine_url(url: str) -> str:
    """The address with psycopg 3 as the driver: ``postgresql://`` means psycopg 2 to SQLAlchemy."""
    for prefix in ("postgresql+psycopg://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    raise ValueError("the database address must start with postgresql://")


def config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS))
    # Passed as an attribute, not an option: options go through ConfigParser, which would
    # misread a `%` in the password.
    cfg.attributes["url"] = engine_url(url)
    return cfg


def upgrade(url: str, revision: str = "head") -> None:
    command.upgrade(config(url), revision)


@dataclass(frozen=True)
class Role:
    name: str
    password_variable: str
    grants: tuple[str, ...]  # SQL GRANT statements, each given exactly what this role needs


ROLES = (
    # The App API (DS-59): submits, reads, cancels and stops runs. It changes only a run's state,
    # reason, times and credential, and only reads steps, results, reports and guard decisions (the
    # agent writes those). It can't delete anything.
    Role(
        "depscout_api",
        "DEPSCOUT_DB_API_PASSWORD",
        (
            "GRANT USAGE ON SCHEMA public TO depscout_api",
            "GRANT SELECT, INSERT ON jobs TO depscout_api",
            "GRANT UPDATE (state, state_reason, updated_at, finished_at, agent_credential) "
            "ON jobs TO depscout_api",
            "GRANT SELECT ON job_steps, tool_results, reports, guard_decisions TO depscout_api",
            # Users' model settings (DS-83): it seals API keys and can't read them back, so it
            # may select every column but the two encrypted ones. Removing a config clears it
            # from the user's finished runs first.
            "GRANT SELECT (id, scope, owner, label, provider, model, base_url, master_key_id, "
            "key_last4, created_at, test_requested_at, tested_at, test_passed, test_detail), "
            "INSERT, DELETE ON provider_configs TO depscout_api",
            # Test connection (DS-85): it asks; an agent worker answers.
            "GRANT UPDATE (test_requested_at) ON provider_configs TO depscout_api",
            "GRANT UPDATE (provider_config_id) ON jobs TO depscout_api",
        ),
    ),
    # The agent workers (DS-62): run an assessment and record it. They read a run, change only its
    # state, reason, times, credential, token counts and model snapshot; add steps and change only
    # their status, error, finish time and tool job (DS-63); add results, reports and guard
    # decisions (DS-79). They can't create or delete a run, rewrite a result, a report or a guard
    # decision (an audit record), or create anything outside the
    # `langgraph` schema, where LangGraph's checkpointer keeps its own tables (it creates them when
    # a worker starts).
    Role(
        "depscout_agent",
        "DEPSCOUT_DB_AGENT_PASSWORD",
        (
            "GRANT USAGE ON SCHEMA public TO depscout_agent",
            "GRANT SELECT ON jobs TO depscout_agent",
            "GRANT UPDATE (state, state_reason, updated_at, started_at, finished_at, "
            "agent_credential, input_tokens, output_tokens, model_config_snapshot) "
            "ON jobs TO depscout_agent",
            "GRANT SELECT, INSERT ON job_steps TO depscout_agent",
            "GRANT UPDATE (status, error, finished_at, tool_job_id) ON job_steps TO depscout_agent",
            "GRANT USAGE ON SEQUENCE job_steps_id_seq TO depscout_agent",
            "GRANT SELECT, INSERT ON tool_results, reports TO depscout_agent",
            "GRANT SELECT, INSERT ON guard_decisions TO depscout_agent",
            "GRANT SELECT ON provider_configs TO depscout_agent",  # opens a run's key (DS-83)
            # ... and records a Test connection's result (DS-85), nothing else.
            "GRANT UPDATE (tested_at, test_passed, test_detail) ON provider_configs "
            "TO depscout_agent",
            "GRANT USAGE ON SEQUENCE guard_decisions_id_seq TO depscout_agent",
            "GRANT USAGE, CREATE ON SCHEMA langgraph TO depscout_agent",
        ),
    ),
)


def apply_roles(url: str, env: Mapping[str, str] = os.environ) -> list[str]:
    """Create or update each role whose password is set; grant it its privileges.

    The password goes to Postgres as a bound value, quoted by Postgres itself (``format('%L')``),
    never pasted into SQL here. Returns the names of the roles set up.
    """
    ready = []
    engine = create_engine(engine_url(url), poolclass=pool.NullPool)
    try:
        for role in ROLES:
            password = env.get(role.password_variable, "").strip()
            if not password:
                continue
            with engine.begin() as connection:
                connection.execute(
                    text("SELECT set_config('depscout.role_password', :password, true)"),
                    {"password": password},
                )
                connection.execute(
                    text(
                        f"""DO $$ BEGIN
                        IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{role.name}') THEN
                          EXECUTE format('ALTER ROLE {role.name} LOGIN PASSWORD %L',
                                         current_setting('depscout.role_password'));
                        ELSE
                          EXECUTE format('CREATE ROLE {role.name} LOGIN PASSWORD %L',
                                         current_setting('depscout.role_password'));
                        END IF;
                        END $$"""
                    )
                )
                for grant in role.grants:
                    connection.execute(text(grant))
            ready.append(role.name)
    finally:
        engine.dispose()
    return ready


def downgrade(url: str, revision: str) -> None:
    command.downgrade(config(url), revision)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="depscout-migrate",
        description=f"Apply DepScout's database migrations (address from {URL_VARIABLE})",
    )
    parser.add_argument("action", choices=["upgrade", "downgrade", "current"], nargs="?",
                        default="upgrade")  # fmt: skip
    parser.add_argument("revision", nargs="?", help="target revision (upgrade: default head)")
    args = parser.parse_args(argv)
    url = os.environ.get(URL_VARIABLE, "").strip()
    if not url:
        print(f"depscout-migrate: set {URL_VARIABLE}", file=sys.stderr)
        sys.exit(2)
    try:
        if args.action == "upgrade":
            upgrade(url, args.revision or "head")
            for name in apply_roles(url):
                print(f"depscout-migrate: role {name} ready")
        elif args.action == "downgrade":
            if not args.revision:
                parser.error("downgrade needs a target revision (for example: base)")
            downgrade(url, args.revision)
        else:
            command.current(config(url))
    except ValueError as error:
        print(f"depscout-migrate: {error}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
