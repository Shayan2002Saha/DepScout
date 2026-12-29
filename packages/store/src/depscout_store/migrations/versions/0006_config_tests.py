"""Admin-managed model settings, and Test connection (DS-85).

Settings become the instance's: admins add, test and remove them; every user picks one for a run.
``created_by`` records which admin added a setting. The App API records when an admin asked for a
test (``test_requested_at``); an agent worker, the only part that can open the key, runs the
one-tool probe and records the answer (``tested_at``, ``test_passed``, ``test_detail``, cleaned of
the key and of providers' own error text).

Revision ID: 0006
Revises: 0005
Created: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = ("test_requested_at", "tested_at", "test_passed", "test_detail", "created_by")


def upgrade() -> None:
    op.add_column(
        "provider_configs",
        sa.Column("test_requested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "provider_configs", sa.Column("tested_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("provider_configs", sa.Column("test_passed", sa.Boolean(), nullable=True))
    op.add_column(
        "provider_configs", sa.Column("test_detail", sa.String(length=300), nullable=True)
    )
    op.add_column(
        "provider_configs", sa.Column("created_by", sa.String(length=255), nullable=True)
    )


def downgrade() -> None:
    for column in reversed(COLUMNS):
        op.drop_column("provider_configs", column)
