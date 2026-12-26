"""nested cost caps: purpose/tier/surface/shadow + budget reservations

Revision ID: 053
Revises: 052
Create Date: 2026-12-26 00:00:00.000000

Megaloop M (cost/latency): ai_usage gains purpose/tier/surface dimensions,
shadow_cost (cheap-tier price of free/unknown-cost calls) and integer
micro-USD mirrors; ai_budget_reservations holds pre-flight reservations so
concurrent jobs cannot all pass the same budget check. Legacy rows keep
NULL purpose/surface and shadow 0; cap sums treat NULL surface as
background (conservative).
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "053"
down_revision: str | Sequence[str] | None = "052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_usage", sa.Column("purpose", sa.String(), nullable=True))
    op.add_column("ai_usage", sa.Column("tier", sa.String(), nullable=True))
    op.add_column("ai_usage", sa.Column("surface", sa.String(), nullable=True))
    op.add_column("ai_usage", sa.Column(
        "shadow_cost", sa.Float(), nullable=False, server_default="0"))
    op.add_column("ai_usage", sa.Column(
        "cost_micro_usd", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("ai_usage", sa.Column(
        "shadow_cost_micro_usd", sa.Integer(), nullable=False, server_default="0"))
    op.create_index("ix_ai_usage_purpose", "ai_usage", ["purpose"])
    op.create_index("ix_ai_usage_surface", "ai_usage", ["surface"])
    op.create_table(
        "ai_budget_reservations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("surface", sa.String(), nullable=False, server_default="background"),
        sa.Column("estimated_micro_usd", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("settled_micro_usd", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="reserved"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("settled_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ai_budget_reservations_owner_user_id",
                    "ai_budget_reservations", ["owner_user_id"])
    op.create_index("ix_ai_budget_reservations_purpose",
                    "ai_budget_reservations", ["purpose"])
    op.create_index("ix_ai_budget_reservations_surface",
                    "ai_budget_reservations", ["surface"])
    op.create_index("ix_ai_budget_reservations_status",
                    "ai_budget_reservations", ["status"])


def downgrade() -> None:
    op.drop_table("ai_budget_reservations")
    op.drop_index("ix_ai_usage_surface", table_name="ai_usage")
    op.drop_index("ix_ai_usage_purpose", table_name="ai_usage")
    for column in ("shadow_cost_micro_usd", "cost_micro_usd", "shadow_cost",
                   "surface", "tier", "purpose"):
        op.drop_column("ai_usage", column)
