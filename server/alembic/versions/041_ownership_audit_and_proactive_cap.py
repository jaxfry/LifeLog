"""ownership audit log and proactive daily cap

Revision ID: 041
Revises: 040
Create Date: 2026-12-24 18:00:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "041"
down_revision: str | Sequence[str] | None = "040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_audit_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("actor_type", sa.String(), nullable=False),
        sa.Column("actor_id", sa.String(length=200), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("target_type", sa.String(length=80), nullable=True),
        sa.Column("target_id", sa.String(length=200), nullable=True),
        sa.Column("evidence_type", sa.String(length=80), nullable=True),
        sa.Column("evidence_id", sa.String(length=200), nullable=True),
        sa.Column("detail", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "actor_type IN ('owner','agent','proactive','system','import')",
            name="ck_agent_audit_actor_type",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_agent_audit_owner_created", "agent_audit_events",
                    ["owner_user_id", "created_at"])
    op.create_index("ix_agent_audit_owner_action", "agent_audit_events",
                    ["owner_user_id", "action"])
    op.create_index(op.f("ix_agent_audit_events_owner_user_id"), "agent_audit_events",
                    ["owner_user_id"])
    op.create_index(op.f("ix_agent_audit_events_actor_type"), "agent_audit_events",
                    ["actor_type"])
    op.create_index(op.f("ix_agent_audit_events_action"), "agent_audit_events", ["action"])
    op.create_index(op.f("ix_agent_audit_events_created_at"), "agent_audit_events",
                    ["created_at"])
    op.add_column(
        "attention_policies",
        sa.Column("proactive_daily_cap", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(
        "ck_attention_policy_proactive_cap", "attention_policies",
        "proactive_daily_cap >= 0 AND proactive_daily_cap <= 50",
    )


def downgrade() -> None:
    op.drop_constraint("ck_attention_policy_proactive_cap", "attention_policies", type_="check")
    op.drop_column("attention_policies", "proactive_daily_cap")
    op.drop_table("agent_audit_events")
