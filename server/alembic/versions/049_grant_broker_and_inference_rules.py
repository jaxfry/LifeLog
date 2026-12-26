"""finer grant algebra + dry-run inference rules

Revision ID: 049
Revises: 048 (renumbered in megaloop integration 1; was 045 on impl-f)
Create Date: 2026-12-25 23:59:00.000000

Megaloop F (MCP + grant broker + exit proof):
- ``client_access_grants`` gains stream_types / window_start / window_end /
  purpose / mode / tier / max_response_chars. Legacy rows default to
  all-streams, no window, no purpose, mode='act', tier='foreground' so
  existing capability behaviour is unchanged; new grants derive mode
  from capabilities at issue time.
- ``inference_rules`` table for disabled -> dry_run -> ratify-enable
  automation proposals.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "049"
down_revision: str | Sequence[str] | None = "048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "client_access_grants",
        sa.Column("stream_types", postgresql.JSONB(), nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column("client_access_grants",
                  sa.Column("window_start", sa.DateTime(), nullable=True))
    op.add_column("client_access_grants",
                  sa.Column("window_end", sa.DateTime(), nullable=True))
    op.add_column("client_access_grants",
                  sa.Column("purpose", sa.String(length=200), nullable=True))
    op.add_column(
        "client_access_grants",
        sa.Column("mode", sa.String(length=20), nullable=False, server_default="act"),
    )
    op.add_column(
        "client_access_grants",
        sa.Column("tier", sa.String(length=20), nullable=False,
                  server_default="foreground"),
    )
    op.add_column("client_access_grants",
                  sa.Column("max_response_chars", sa.Integer(), nullable=True))

    op.create_table(
        "inference_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("condition", postgresql.JSONB(), nullable=False),
        sa.Column("effect", postgresql.JSONB(), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("dry_run_evaluations", sa.Integer(), nullable=False),
        sa.Column("dry_run_hits", sa.Integer(), nullable=False),
        sa.Column("dry_run_log", postgresql.JSONB(), nullable=False),
        sa.Column("last_evaluated_at", sa.DateTime(), nullable=True),
        sa.Column("ratified_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "state IN ('disabled','dry_run','enabled','rejected')",
            name="ck_inference_rules_state",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_inference_rules_owner_state", "inference_rules",
                    ["owner_user_id", "state"])
    op.create_index(op.f("ix_inference_rules_owner_user_id"), "inference_rules",
                    ["owner_user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_inference_rules_owner_user_id"), table_name="inference_rules")
    op.drop_index("ix_inference_rules_owner_state", table_name="inference_rules")
    op.drop_table("inference_rules")
    for column in ("max_response_chars", "tier", "mode", "purpose",
                   "window_end", "window_start", "stream_types"):
        op.drop_column("client_access_grants", column)
