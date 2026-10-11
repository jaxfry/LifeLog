"""index workflow outbox lease expiry

Revision ID: 026
Revises: 025
"""

from alembic import op

revision = "026"
down_revision = "025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_workflow_outbox_lease_expires_at",
        "workflow_outbox",
        ["lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_workflow_outbox_lease_expires_at", table_name="workflow_outbox")
