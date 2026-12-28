"""Every guard decision, stored with its run (DS-79; ADR-0007).

``guard_decisions`` holds one row per decision: what was judged (a path in a tool result, or a
claim), the hash of exactly what the judge was sent, the verdict, the probability and its source,
and the threshold and policy version it was judged against. The judged text itself isn't stored.
``(job_id, guard, content_hash, policy_version)`` is unique: a resumed run finds its earlier
decision instead of asking the judge again.

Revision ID: 0004
Revises: 0003
Created: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "guard_decisions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("step_id", sa.BigInteger(), nullable=True),
        sa.Column("guard", sa.String(length=16), nullable=False),
        sa.Column("target", sa.String(length=200), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("verdict", sa.String(length=16), nullable=False),
        sa.Column("probability", sa.Float(), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=True),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("policy_version", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "guard IN ('injection', 'claim')", name=op.f("ck_guard_decisions_guard")
        ),
        sa.CheckConstraint(
            "verdict IN ('pass', 'flag', 'inconclusive')", name=op.f("ck_guard_decisions_verdict")
        ),
        sa.CheckConstraint(
            "source IS NULL OR source IN ('logprobs', 'stated')",
            name=op.f("ck_guard_decisions_source"),
        ),
        sa.CheckConstraint(
            "content_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_guard_decisions_content_hash")
        ),
        sa.CheckConstraint(
            "probability IS NULL OR probability BETWEEN 0 AND 1",
            name=op.f("ck_guard_decisions_probability"),
        ),
        sa.CheckConstraint("threshold BETWEEN 0 AND 1", name=op.f("ck_guard_decisions_threshold")),
        sa.CheckConstraint(
            "(probability IS NULL) = (source IS NULL)",
            name=op.f("ck_guard_decisions_probability_has_source"),
        ),
        sa.CheckConstraint(
            "(verdict = 'inconclusive') = (probability IS NULL)",
            name=op.f("ck_guard_decisions_inconclusive_has_no_answer"),
        ),
        sa.CheckConstraint(
            "verdict <> 'inconclusive' OR reason IS NOT NULL",
            name=op.f("ck_guard_decisions_inconclusive_has_reason"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_guard_decisions_job_id_jobs"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["step_id"],
            ["job_steps.id"],
            name=op.f("fk_guard_decisions_step_id_job_steps"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_guard_decisions")),
        sa.UniqueConstraint(
            "job_id",
            "guard",
            "content_hash",
            "policy_version",
            name=op.f("uq_guard_decisions_judged_once"),
        ),
    )
    op.create_index(
        op.f("ix_guard_decisions_job_id_id"), "guard_decisions", ["job_id", "id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_guard_decisions_job_id_id"), table_name="guard_decisions")
    op.drop_table("guard_decisions")
