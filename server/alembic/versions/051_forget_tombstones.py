"""forget tombstones: content-free re-derivation suppression keys

Revision ID: 051
Revises: 050
Create Date: 2026-12-26 00:00:00.000000

Megaloop I (export/forget completeness): a forget must survive
reprocessing, re-polling and restore. ``forget_tombstones`` stores only
SHA-256 hashes of derivation/dedupe/identity keys, never the keys.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "051"
down_revision: str | Sequence[str] | None = "050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "forget_tombstones",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('structure_derivation','claim_derivation',"
            "'open_loop_dedupe','entity_identity','source_record')",
            name="ck_forget_tombstones_kind",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_forget_tombstones_owner_user_id", "forget_tombstones",
        ["owner_user_id"])
    op.create_index(
        "ix_forget_tombstones_kind", "forget_tombstones", ["kind"])
    op.create_index(
        "ix_forget_tombstones_key_hash", "forget_tombstones", ["key_hash"])
    op.create_index(
        "ix_forget_tombstones_owner_kind", "forget_tombstones",
        ["owner_user_id", "kind"])


def downgrade() -> None:
    op.drop_index("ix_forget_tombstones_owner_kind", table_name="forget_tombstones")
    op.drop_index("ix_forget_tombstones_key_hash", table_name="forget_tombstones")
    op.drop_index("ix_forget_tombstones_kind", table_name="forget_tombstones")
    op.drop_index(
        "ix_forget_tombstones_owner_user_id", table_name="forget_tombstones")
    op.drop_table("forget_tombstones")
