"""Runs for the App API: the owner's teams, and the sign-in a run came from (DS-59).

- ``owner_teams`` replaces ``team``: an admin of *any* of the owner's teams may see a run (the
  Phase 2 rule, §5.9), and a person can be in several teams. ``team`` was never used.
- ``session_ref`` is a fingerprint of the Keycloak sign-in that submitted the run: signing out of
  the web app stops that sign-in's runs.

Database roles and their grants aren't here: they're set up by ``depscout-migrate`` after the
migrations, from the environment (a role is shared by the whole Postgres server, and creating one
needs a privilege a database's owner may not have).

Revision ID: 0002
Revises: 0001
Created: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column(
            "owner_teams",
            postgresql.ARRAY(sa.String(length=255)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
    )
    op.add_column("jobs", sa.Column("session_ref", sa.String(length=64), nullable=True))
    op.create_index(
        op.f("ix_jobs_owner_teams"), "jobs", ["owner_teams"], unique=False, postgresql_using="gin"
    )
    op.create_index(op.f("ix_jobs_session_ref"), "jobs", ["session_ref"], unique=False)
    op.drop_column("jobs", "team")


def downgrade() -> None:
    op.add_column(
        "jobs", sa.Column("team", sa.VARCHAR(length=255), autoincrement=False, nullable=True)
    )
    op.drop_index(op.f("ix_jobs_session_ref"), table_name="jobs")
    op.drop_index(op.f("ix_jobs_owner_teams"), table_name="jobs", postgresql_using="gin")
    op.drop_column("jobs", "session_ref")
    op.drop_column("jobs", "owner_teams")
