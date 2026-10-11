"""align timeline session uniqueness across supported databases

Revision ID: 027
Revises: 026
"""

import sqlalchemy as sa
from alembic import op

revision = "027"
down_revision = "026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("uq_timeline_entries_session", table_name="timeline_entries")
    op.create_unique_constraint(
        "uq_timeline_entries_session",
        "timeline_entries",
        ["session_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_timeline_entries_session",
        "timeline_entries",
        type_="unique",
    )
    op.create_index(
        "uq_timeline_entries_session",
        "timeline_entries",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("session_id IS NOT NULL"),
    )
