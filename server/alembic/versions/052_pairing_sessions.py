"""QR pairing sessions (megaloop K onboarding)

Revision ID: 052
Revises: 051
Create Date: 2026-12-26

Single-use, expiring pairing invitations. Only hashes of codes/tokens
are stored; the device key is minted at redemption.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "052"
down_revision: str | Sequence[str] | None = "051"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pairing_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("short_code_hash", sa.String(), nullable=False),
        sa.Column("claim_token_hash", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="pending"),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("device_kind", sa.String(), nullable=False, server_default="phone"),
        sa.Column("scope_copy", sa.String(), nullable=False),
        sa.Column("device_name", sa.String(), nullable=True),
        sa.Column("device_public_key", sa.String(), nullable=True),
        sa.Column("sas", sa.String(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("device_id", sa.String(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("redeemed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','claimed','approved','redeemed','expired','revoked')",
            name="ck_pairing_sessions_status",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_pairing_sessions_owner_status", "pairing_sessions",
        ["owner_user_id", "status"],
    )
    op.create_index(
        "ix_pairing_sessions_code_hash", "pairing_sessions", ["code_hash"]
    )
    op.create_index(
        "ix_pairing_sessions_owner_user_id", "pairing_sessions", ["owner_user_id"]
    )
    op.create_index(
        "ix_pairing_sessions_claim_token_hash", "pairing_sessions",
        ["claim_token_hash"],
    )
    op.create_index(
        "ix_pairing_sessions_status", "pairing_sessions", ["status"]
    )


def downgrade() -> None:
    op.drop_table("pairing_sessions")
