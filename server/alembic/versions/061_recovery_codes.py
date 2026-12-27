"""recovery codes for self-serve account recovery (megaloop CX)

Revision ID: 061
Revises: 060
Create Date: 2026-12-26 00:00:00.000000

- New ``recovery_codes`` table: one-time codes issued at self-serve
  signup / step-up regeneration, stored only as SHA-256 hashes,
  burned on use (``used_at``). No email reset exists (no email
  provider); this table is the whole recovery mechanism.
- Existing accounts simply have no codes until the owner generates
  a batch in Settings; nothing about their sign-in changes.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "061"
down_revision: str | Sequence[str] | None = "060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recovery_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code_hash"),
    )
    op.create_index(
        "ix_recovery_codes_user_id", "recovery_codes", ["user_id"])
    op.create_index(
        "ix_recovery_codes_code_hash", "recovery_codes", ["code_hash"])


def downgrade() -> None:
    op.drop_index("ix_recovery_codes_code_hash", table_name="recovery_codes")
    op.drop_index("ix_recovery_codes_user_id", table_name="recovery_codes")
    op.drop_table("recovery_codes")
