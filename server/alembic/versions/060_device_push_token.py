"""device APNs push token fields (megaloop CH2)

Revision ID: 060
Revises: 059
Create Date: 2026-12-26 00:00:00.000000

- ``devices`` gains ``push_token`` / ``push_environment`` /
  ``push_bundle_id`` / ``push_updated_at`` for APNs routing.
- All nullable: existing devices simply have no push token and keep
  receiving local-notification schedules exactly as before.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "060"
down_revision: str | Sequence[str] | None = "059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("push_token", "push_environment", "push_bundle_id")


def upgrade() -> None:
    for column in _COLUMNS:
        op.add_column("devices", sa.Column(column, sa.String(), nullable=True))
    op.add_column(
        "devices", sa.Column("push_updated_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("devices", "push_updated_at")
    for column in reversed(_COLUMNS):
        op.drop_column("devices", column)
