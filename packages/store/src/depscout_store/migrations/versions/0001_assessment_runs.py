"""Assessment runs: jobs, steps, tool results, reports (DS-57).

Drafted by Alembic from ``depscout_store.tables`` and reviewed; a test checks the two still match.
Also creates the empty ``langgraph`` schema, where LangGraph's checkpointer will keep its own
tables (DS-62).

Revision ID: 0001
Revises: (none, the first)
Created: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("owner_sub", sa.String(length=255), nullable=False),
        sa.Column("team", sa.String(length=255), nullable=True),
        sa.Column("package", sa.String(length=255), nullable=False),
        sa.Column("version", sa.String(length=100), nullable=True),
        sa.Column("compare_to", sa.String(length=100), nullable=True),
        sa.Column("question", sa.Text(), nullable=True),
        sa.Column("state", sa.String(length=32), server_default="queued", nullable=False),
        sa.Column("state_reason", sa.Text(), nullable=True),
        sa.Column(
            "model_config_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("input_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("agent_credential", sa.LargeBinary(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "NOT (state IN ('succeeded', 'failed', 'needs_review', 'cancelled')) OR (finished_at IS NOT NULL AND agent_credential IS NULL)",
            name=op.f("ck_jobs_finished"),
        ),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'waiting_on_tool', 'guarding', 'succeeded', 'failed', 'needs_review', 'cancelled')",
            name=op.f("ck_jobs_state"),
        ),
        sa.CheckConstraint("input_tokens >= 0 AND output_tokens >= 0", name=op.f("ck_jobs_tokens")),
        sa.CheckConstraint(
            "question IS NULL OR char_length(question) <= 2000", name=op.f("ck_jobs_question")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
    )
    op.create_index(
        op.f("ix_jobs_owner_sub_created_at"), "jobs", ["owner_sub", "created_at"], unique=False
    )
    op.create_index(op.f("ix_jobs_state"), "jobs", ["state"], unique=False)
    op.create_table(
        "job_steps",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("node", sa.String(length=64), nullable=False),
        sa.Column("tool", sa.String(length=64), nullable=True),
        sa.Column("args_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="running", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "args_hash IS NULL OR args_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_job_steps_args_hash")
        ),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed')", name=op.f("ck_job_steps_status")
        ),
        sa.CheckConstraint(
            "(tool IS NULL) = (args_hash IS NULL)", name=op.f("ck_job_steps_tool_has_hash")
        ),
        sa.CheckConstraint("step >= 0", name=op.f("ck_job_steps_step")),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_job_steps_job_id_jobs"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_steps")),
        sa.UniqueConstraint(
            "job_id", "step", "tool", "args_hash", name=op.f("uq_job_steps_idempotency")
        ),
    )
    op.create_table(
        "reports",
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("floor", sa.String(length=32), nullable=False),
        sa.Column("rules_version", sa.String(length=20), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "claims",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "model_report_rejected", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(CASE outcome WHEN 'no_blocking_findings' THEN 0 WHEN 'adopt_with_caution' THEN 1 WHEN 'needs_review' THEN 2 WHEN 'avoid' THEN 3 END) >= (CASE floor WHEN 'no_blocking_findings' THEN 0 WHEN 'adopt_with_caution' THEN 1 WHEN 'needs_review' THEN 2 WHEN 'avoid' THEN 3 END)",
            name=op.f("ck_reports_not_below_floor"),
        ),
        sa.CheckConstraint(
            "floor IN ('no_blocking_findings', 'adopt_with_caution', 'needs_review', 'avoid')",
            name=op.f("ck_reports_floor"),
        ),
        sa.CheckConstraint("jsonb_typeof(claims) = 'array'", name=op.f("ck_reports_claims")),
        sa.CheckConstraint(
            "outcome IN ('no_blocking_findings', 'adopt_with_caution', 'needs_review', 'avoid')",
            name=op.f("ck_reports_outcome"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_reports_job_id_jobs"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("job_id", name=op.f("pk_reports")),
    )
    op.create_table(
        "tool_results",
        sa.Column("step_id", sa.BigInteger(), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "untrusted_flags",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "size_bytes = octet_length(result::text) AND size_bytes <= 1048576",
            name=op.f("ck_tool_results_size"),
        ),
        sa.ForeignKeyConstraint(
            ["step_id"],
            ["job_steps.id"],
            name=op.f("fk_tool_results_step_id_job_steps"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("step_id", name=op.f("pk_tool_results")),
    )
    op.execute("CREATE SCHEMA IF NOT EXISTS langgraph")


def downgrade() -> None:
    # Without CASCADE: if LangGraph's checkpoints are there, the downgrade stops instead of
    # deleting them.
    op.execute("DROP SCHEMA IF EXISTS langgraph")
    op.drop_table("tool_results")
    op.drop_table("reports")
    op.drop_table("job_steps")
    op.drop_index(op.f("ix_jobs_state"), table_name="jobs")
    op.drop_index(op.f("ix_jobs_owner_sub_created_at"), table_name="jobs")
    op.drop_table("jobs")
