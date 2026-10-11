"""allow evidence-backed class meeting summaries

Revision ID: 024
Revises: 023
"""

from alembic import op

revision = "024"
down_revision = "023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_memory_summaries_scope_type", "memory_summaries", type_="check")
    op.create_check_constraint(
        "ck_memory_summaries_scope_type",
        "memory_summaries",
        "scope_type IN ('entity','topic','relationship','routine','life_area','period','class_meeting')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_memory_summaries_scope_type", "memory_summaries", type_="check")
    op.create_check_constraint(
        "ck_memory_summaries_scope_type",
        "memory_summaries",
        "scope_type IN ('entity','topic','relationship','routine','life_area','period')",
    )
