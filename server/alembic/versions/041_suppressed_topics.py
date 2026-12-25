"""suppressed topics (lemons guard)

Revision ID: 041
Revises: 040
Create Date: 2026-12-24

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "041"
down_revision: str | Sequence[str] | None = "040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "suppressed_topics",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("pattern", sa.String(length=200), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_user_id", "pattern", name="uq_suppressed_topic_owner_pattern"),
    )
    op.create_index(
        op.f("ix_suppressed_topics_owner_user_id"), "suppressed_topics", ["owner_user_id"], unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_suppressed_topics_owner_user_id"), table_name="suppressed_topics")
    op.drop_table("suppressed_topics")
