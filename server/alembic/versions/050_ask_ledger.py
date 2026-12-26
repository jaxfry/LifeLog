"""ask ledger: one decaying ask budget across surfaces (AMENDMENTS-1 §1)

Revision ID: 050
Revises: 049
Create Date: 2026-12-26 00:00:00.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "050"
down_revision: str | Sequence[str] | None = "049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ask_ledger_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("ask_class", sa.String(), nullable=False),
        sa.Column("subject_type", sa.String(), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("surface", sa.String(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=True),
        sa.Column("budget_phase", sa.String(), nullable=False),
        sa.Column("value_score", sa.Float(), nullable=False),
        sa.Column("surfaced_at", sa.DateTime(), nullable=False),
        sa.Column("verdict", sa.String(), nullable=True),
        sa.Column("verdict_at", sa.DateTime(), nullable=True),
        sa.Column("deliberation_ms", sa.Integer(), nullable=True),
        sa.Column("surface_privacy_tier", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "ask_class IN ('structure','merge_split','dormant_reask',"
            "'commitment','scope')",
            name="ck_ask_ledger_class",
        ),
        sa.CheckConstraint(
            "surface IN ('inbox','brief','voice_wake','voice_session',"
            "'push','digest')",
            name="ck_ask_ledger_surface",
        ),
        sa.CheckConstraint(
            "budget_phase IN ('cold','forming','steady')",
            name="ck_ask_ledger_phase",
        ),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('ratified','corrected',"
            "'rejected','deferred','ignored','expired','suppressed')",
            name="ck_ask_ledger_verdict",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"],
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ask_ledger_owner_surfaced", "ask_ledger_entries",
                    ["owner_user_id", "surfaced_at"])
    op.create_index("ix_ask_ledger_owner_subject", "ask_ledger_entries",
                    ["owner_user_id", "subject_type", "subject_id"])
    op.create_index("ix_ask_ledger_owner_outstanding", "ask_ledger_entries",
                    ["owner_user_id", "verdict"])
    op.create_index(op.f("ix_ask_ledger_entries_owner_user_id"),
                    "ask_ledger_entries", ["owner_user_id"])
    op.create_index(op.f("ix_ask_ledger_entries_ask_class"),
                    "ask_ledger_entries", ["ask_class"])
    op.create_index(op.f("ix_ask_ledger_entries_subject_id"),
                    "ask_ledger_entries", ["subject_id"])
    op.create_index(op.f("ix_ask_ledger_entries_batch_id"),
                    "ask_ledger_entries", ["batch_id"])
    op.create_index(op.f("ix_ask_ledger_entries_surfaced_at"),
                    "ask_ledger_entries", ["surfaced_at"])
    op.create_index(op.f("ix_ask_ledger_entries_verdict"),
                    "ask_ledger_entries", ["verdict"])


def downgrade() -> None:
    op.drop_table("ask_ledger_entries")
