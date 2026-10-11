"""typed timetable occurrence lineage

Revision ID: 023
Revises: 022
"""

import sqlalchemy as sa

from alembic import op

revision = "023"
down_revision = "022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "class_meetings",
        sa.Column("meeting_pattern_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_class_meetings_pattern",
        "class_meetings",
        "course_meeting_patterns",
        ["meeting_pattern_id"],
        ["id"],
    )
    op.create_index(
        "ix_class_meetings_meeting_pattern_id",
        "class_meetings",
        ["meeting_pattern_id"],
    )
    op.create_unique_constraint(
        "uq_class_meeting_pattern_start",
        "class_meetings",
        ["meeting_pattern_id", "scheduled_start_at"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_class_meeting_pattern_start", "class_meetings", type_="unique")
    op.drop_index("ix_class_meetings_meeting_pattern_id", table_name="class_meetings")
    op.drop_constraint("fk_class_meetings_pattern", "class_meetings", type_="foreignkey")
    op.drop_column("class_meetings", "meeting_pattern_id")
