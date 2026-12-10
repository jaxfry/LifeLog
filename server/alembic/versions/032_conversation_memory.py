"""conversation memory modes and turn retraction

Revision ID: 032
Revises: 031
Create Date: 2026-10-22 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "032"
down_revision: str | Sequence[str] | None = "031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema.

    Existing conversations default to private so enabling this migration cannot
    retroactively extract memory from conversations the user already had.
    New conversations receive the model default (contribute) unless the client
    explicitly chooses private.
    """
    op.add_column(
        "conversations",
        sa.Column(
            "memory_mode",
            sa.String(length=20),
            nullable=False,
            server_default="private",
        ),
    )
    op.add_column(
        "conversations",
        sa.Column(
            "timezone",
            sa.String(length=100),
            nullable=False,
            server_default="UTC",
        ),
    )
    op.add_column(
        "conversations",
        sa.Column("memory_mode_changed_at", sa.DateTime(), nullable=True),
    )
    op.create_check_constraint(
        "ck_conversations_memory_mode",
        "conversations",
        "memory_mode IN ('contribute','private')",
    )
    op.add_column(
        "conversation_turns",
        sa.Column("retracted_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("conversation_turns", "retracted_at")
    op.drop_constraint(
        "ck_conversations_memory_mode",
        "conversations",
        type_="check",
    )
    op.drop_column("conversations", "memory_mode_changed_at")
    op.drop_column("conversations", "memory_mode")
    op.drop_column("conversations", "timezone")
