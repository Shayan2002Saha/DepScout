"""The owner's username on each run, so team admins can search runs by member (DS-93).

``owner_username`` is the ``preferred_username`` of the user who submitted the run, copied when it
was submitted, as ``owner_teams`` is. Runs from before this migration have none. There's no index:
the search is a case-insensitive substring match, which an ordinary index can't serve, and a team
admin's search is already narrowed by ``owner_teams``' index.

The App API's role inserts runs with a table-wide grant, so it can write the new column with no
change to the grants.

Revision ID: 0007
Revises: 0006
Created: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("owner_username", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "owner_username")
