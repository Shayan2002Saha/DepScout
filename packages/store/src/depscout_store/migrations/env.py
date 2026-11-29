"""Alembic's environment for DepScout: online migrations only, address from ``migrate.config``."""

from alembic import context
from sqlalchemy import create_engine, pool

from depscout_store.tables import Base

target_metadata = Base.metadata


def run_migrations_online() -> None:
    url = context.config.attributes["url"]
    engine = create_engine(url, poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("offline (SQL script) migrations aren't supported; run against a database")
run_migrations_online()
