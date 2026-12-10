"""shared attention policy

Revision ID: 033
Revises: 032
Create Date: 2026-10-22 22:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "033"
down_revision: str | Sequence[str] | None = "032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "attention_policies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("level", sa.String(), nullable=False, server_default="interrupt_for_consequences"),
        sa.Column("digest_hour", sa.Integer(), nullable=False, server_default="18"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "level IN ('off','digest','interrupt_for_consequences')",
            name="ck_attention_policy_level",
        ),
        sa.CheckConstraint(
            "digest_hour >= 0 AND digest_hour <= 23",
            name="ck_attention_policy_digest_hour",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_user_id", name="uq_attention_policy_owner"),
    )
    op.create_index(
        "ix_attention_policies_owner_user_id",
        "attention_policies",
        ["owner_user_id"],
    )
    op.create_index("ix_attention_policies_level", "attention_policies", ["level"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_attention_policies_level", table_name="attention_policies")
    op.drop_index("ix_attention_policies_owner_user_id", table_name="attention_policies")
    op.drop_table("attention_policies")
