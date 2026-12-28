"""Users' model settings, with their API keys under envelope encryption (DS-83).

``provider_configs`` holds a provider, a model, an address from the instance's allowlist and,
optionally, an API key: encrypted under a per-row data key, which is itself encrypted under the
master key the database never holds. Only the key's last four characters are in the clear.
``jobs.provider_config_id`` names the config a run uses (none: the instance's default); a config
can't be deleted while a run still names it.

Revision ID: 0005
Revises: 0004
Created: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "provider_configs",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("owner", sa.String(length=255), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=False),
        sa.Column("base_url", sa.String(length=500), nullable=True),
        sa.Column("encrypted_key", sa.LargeBinary(), nullable=True),
        sa.Column("data_key_wrapped", sa.LargeBinary(), nullable=True),
        sa.Column("master_key_id", sa.String(length=16), nullable=True),
        sa.Column("key_last4", sa.String(length=4), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "scope IN ('instance', 'team', 'user')", name=op.f("ck_provider_configs_scope")
        ),
        sa.CheckConstraint(
            "(encrypted_key IS NULL) = (data_key_wrapped IS NULL)"
            " AND (encrypted_key IS NULL) = (master_key_id IS NULL)"
            " AND (encrypted_key IS NULL) = (key_last4 IS NULL)",
            name=op.f("ck_provider_configs_key_parts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_provider_configs")),
    )
    op.create_index(
        op.f("ix_provider_configs_owner_created_at"),
        "provider_configs",
        ["owner", "created_at"],
        unique=False,
    )
    op.add_column("jobs", sa.Column("provider_config_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_jobs_provider_config_id_provider_configs"),
        "jobs",
        "provider_configs",
        ["provider_config_id"],
        ["id"],
    )
    op.create_index(
        op.f("ix_jobs_provider_config_id"), "jobs", ["provider_config_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_jobs_provider_config_id"), table_name="jobs")
    op.drop_constraint(
        op.f("fk_jobs_provider_config_id_provider_configs"), "jobs", type_="foreignkey"
    )
    op.drop_column("jobs", "provider_config_id")
    op.drop_index(op.f("ix_provider_configs_owner_created_at"), table_name="provider_configs")
    op.drop_table("provider_configs")
