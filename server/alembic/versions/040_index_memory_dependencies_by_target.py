"""index memory dependencies by target

Revision ID: 040
Revises: 039
Create Date: 2026-12-24 15:33:28.308043

"""
from alembic import op

revision = "040"
down_revision = "039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_memory_dependency_target", "memory_dependencies", ["owner_user_id", "target_type", "target_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_memory_dependency_target", table_name="memory_dependencies")
