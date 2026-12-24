"""scoped wake brief grants

Revision ID: 037
Revises: 036
Create Date: 2026-12-24 00:31:05.627750

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "037"
down_revision: str | Sequence[str] | None = "036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "brief_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("area_id", sa.Uuid(), nullable=False),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["area_id"], ["life_areas.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["question_id"], ["captures.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_brief_grants_owner_user_id"), "brief_grants", ["owner_user_id"], unique=False)
    op.create_index(op.f("ix_brief_grants_question_id"), "brief_grants", ["question_id"], unique=False)
    op.create_index(op.f("ix_brief_grants_token_hash"), "brief_grants", ["token_hash"], unique=True)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_brief_grants_token_hash"), table_name="brief_grants")
    op.drop_index(op.f("ix_brief_grants_question_id"), table_name="brief_grants")
    op.drop_index(op.f("ix_brief_grants_owner_user_id"), table_name="brief_grants")
    op.drop_table("brief_grants")
