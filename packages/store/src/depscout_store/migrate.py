"""``depscout-migrate``: bring DepScout's Postgres database to the current schema.

    DEPSCOUT_DATABASE_URL=postgresql://depscout:...@postgres:5432/depscout depscout-migrate

The address comes from the environment only, never from the command line (where ``ps`` would
show the password), and is never printed. Alembic runs with its configuration built here, so no
``alembic.ini`` is needed.
"""

import argparse
import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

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
