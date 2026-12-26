"""owner-scoped composite indexes for brief/search recall

Revision ID: 043
Revises: 042
Create Date: 2026-12-25 19:40:00.000000

Brief/search/chat recall is owner-scoped, but search_documents only had
single-column owner/superseded indexes, so the planner walked every
non-superseded document before filtering by owner as the corpus grew.
Commitments/notifications get the same owner-first treatment for the
brief's open-obligation and reminder-state scans.
"""
from collections.abc import Sequence

from alembic import op

revision: str = "043"
down_revision: str | Sequence[str] | None = "042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_search_documents_owner_current", "search_documents",
        ["owner_user_id", "is_superseded", "source_type", "occurred_at"],
    )
    op.create_index(
        "ix_commitments_owner_status_due", "commitments",
        ["owner_user_id", "status", "due_at"],
    )
    op.create_index(
        "ix_notifications_owner_kind_status_sched", "notifications",
        ["owner_user_id", "kind", "status", "scheduled_for"],
    )


def downgrade() -> None:
    op.drop_index("ix_notifications_owner_kind_status_sched", table_name="notifications")
    op.drop_index("ix_commitments_owner_status_due", table_name="commitments")
    op.drop_index("ix_search_documents_owner_current", table_name="search_documents")
