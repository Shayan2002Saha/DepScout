"""Helpers for the Postgres tests: a fresh, empty database per test, on a real Postgres.

The tests need a Postgres they may create databases on: ``DEPSCOUT_TEST_DATABASE_URL`` (an admin
address, such as ``postgresql://postgres:test@127.0.0.1:5433/postgres``). Without it they are
skipped, unless ``DEPSCOUT_REQUIRE_POSTGRES=1`` (as in CI), which makes a missing Postgres a
failure. Each test gets its own database, dropped afterwards.
"""

import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit

import pytest
from sqlalchemy import Engine, create_engine, text

from depscout_store.migrate import engine_url


def admin_url() -> str:
    url = os.environ.get("DEPSCOUT_TEST_DATABASE_URL", "").strip()
    if not url:
        if os.environ.get("DEPSCOUT_REQUIRE_POSTGRES"):
            pytest.fail("DEPSCOUT_REQUIRE_POSTGRES is set but DEPSCOUT_TEST_DATABASE_URL is not")
        pytest.skip("no test Postgres (set DEPSCOUT_TEST_DATABASE_URL)")
    return url


def with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, parts.fragment))


@contextmanager
def empty_database() -> Iterator[str]:
    """The address of a new, empty database, dropped when the block ends."""
    name = f"depscout_test_{secrets.token_hex(4)}"
    admin = create_engine(engine_url(admin_url()), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        yield with_database(admin_url(), name)
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def as_user(url: str, user: str, password: str) -> str:
    """The same address, logged in as another user."""
    parts = urlsplit(url)
    netloc = f"{user}:{password}@{parts.hostname}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


@contextmanager
def owned_by_new_user(url: str) -> Iterator[str]:
    """The same database, handed to a new login with a random password and no superpowers."""
    user, password = f"owner_{secrets.token_hex(4)}", secrets.token_urlsafe(24)
    name = urlsplit(url).path.lstrip("/")
    admin = create_engine(engine_url(admin_url()), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text(f"CREATE ROLE {user} LOGIN PASSWORD '{password}'"))
            connection.execute(text(f'ALTER DATABASE "{name}" OWNER TO {user}'))
        parts = urlsplit(url)
        netloc = f"{user}:{password}@{parts.hostname}" + (f":{parts.port}" if parts.port else "")
        yield urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    finally:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            connection.execute(text(f"DROP ROLE IF EXISTS {user}"))
        admin.dispose()


@contextmanager
def engine(url: str) -> Iterator[Engine]:
    created = create_engine(engine_url(url))
    try:
        yield created
    finally:
        created.dispose()
