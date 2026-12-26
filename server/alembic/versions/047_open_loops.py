"""open_loops: six-kind cross-stream follow-up tracking

Revision ID: 047
Revises: 046 (renumbered in megaloop integration 1; was 045 on impl-d)
Create Date: 2026-12-25 23:57:00.000000

Megaloop IMPLEMENTATION D (steal/google.md §2/§7): waiting_on_them,
owe_reply, owe_deliverable, owed_to_me, confirmed_watch, inferred_gap.
Deterministic kinds auto-ratify/auto-close; extracted kinds are proposals
with quoted evidence; dropped rows are suppression tombstones; drafts are
staged, never sent.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "047"
down_revision: str | Sequence[str] | None = "046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "open_loops",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=False),
        sa.Column("counterparty_key", sa.String(), nullable=False),
        sa.Column("counterparty_label", sa.String(), nullable=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"), nullable=False),
        sa.Column("topic_tokens", postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("opened_at", sa.DateTime(), nullable=False),
        sa.Column("due_at", sa.DateTime(), nullable=True),
        sa.Column("cadence_baseline_hours", sa.Float(), nullable=True),
        sa.Column("why_now", sa.Text(), nullable=True),
        sa.Column("closure_state", sa.String(), nullable=False),
        sa.Column("closure_evidence", postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"), nullable=False),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("resolution_label", sa.String(), nullable=True),
        sa.Column("snoozed_until", sa.DateTime(), nullable=True),
        sa.Column("snooze_count", sa.Integer(), nullable=False),
        sa.Column("surface_history", postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"), nullable=False),
        sa.Column("draft_text", sa.Text(), nullable=True),
        sa.Column("draft_state", sa.String(), nullable=False),
        sa.Column("draft_staged_at", sa.DateTime(), nullable=True),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('waiting_on_them','owe_reply','owe_deliverable',"
            "'owed_to_me','confirmed_watch','inferred_gap')",
            name="ck_open_loop_kind",
        ),
        sa.CheckConstraint(
            "state IN ('proposed','ratified','snoozed','closed','dropped','suppressed')",
            name="ck_open_loop_state",
        ),
        sa.CheckConstraint(
            "origin IN ('deterministic','extraction','structured','user')",
            name="ck_open_loop_origin",
        ),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_open_loop_confidence"),
        sa.CheckConstraint(
            "closure_state IN ('none','proposed','confirmed')",
            name="ck_open_loop_closure_state",
        ),
        sa.CheckConstraint(
            "draft_state IN ('none','staged','approved','discarded')",
            name="ck_open_loop_draft_state",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_user_id", "dedupe_key", name="uq_open_loop_owner_dedupe"),
    )
    op.create_index("ix_open_loops_owner_user_id", "open_loops", ["owner_user_id"])
    op.create_index("ix_open_loops_kind", "open_loops", ["kind"])
    op.create_index("ix_open_loops_state", "open_loops", ["state"])
    op.create_index("ix_open_loops_dedupe_key", "open_loops", ["dedupe_key"])
    op.create_index("ix_open_loops_counterparty_key", "open_loops", ["counterparty_key"])
    op.create_index("ix_open_loops_opened_at", "open_loops", ["opened_at"])
    op.create_index("ix_open_loops_due_at", "open_loops", ["due_at"])
    op.create_index(
        "ix_open_loops_owner_state_due", "open_loops", ["owner_user_id", "state", "due_at"]
    )
    op.create_index(
        "ix_open_loops_owner_counterparty_state",
        "open_loops",
        ["owner_user_id", "counterparty_key", "state"],
    )


def downgrade() -> None:
    op.drop_table("open_loops")
