"""A step's tool job, stored as soon as DepScout's server hands it out (DS-63).

``job_steps.tool_job_id`` is the ID of the Phase 2 tool job behind a slow tool's step
(``assess_package``, ``static_scan``…). A run resumed after its worker died finds it there and
polls the same job, instead of submitting a new one.

Revision ID: 0003
Revises: 0002
Created: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("job_steps", sa.Column("tool_job_id", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("job_steps", "tool_job_id")
