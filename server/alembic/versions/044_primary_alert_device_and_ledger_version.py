"""primary alert device + optimistic-lock versions for ledger rows

Revision ID: 044
Revises: 043
Create Date: 2026-12-25 21:30:00.000000

Cycle 4 (c3 ledger gaps 1 and 5):

- ``devices.is_primary_alert_device`` / ``devices.alerts_opt_in``: only
  the primary registered phone receives schedule alerts by default; a
  secondary phone opts in explicitly. Backfill elects the earliest
  registered ``ios-`` notification install per owner (collector devices
  with other id shapes are never elected by migration). The partial
  unique index keeps concurrent elections to one primary per owner.
- ``notifications.version`` / ``planning_profiles.version``:
  optimistic-lock tokens for the JSON delivery-ledger / sync-registry
  read-modify-writes. Concurrent fired-vs-dismiss used to lose one
  event; the stale writer now raises and the endpoint retries.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "044"
down_revision: str | Sequence[str] | None = "043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "devices",
        sa.Column("is_primary_alert_device", sa.Boolean(),
                  nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "devices",
        sa.Column("alerts_opt_in", sa.Boolean(),
                  nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "notifications",
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "planning_profiles",
        sa.Column("version", sa.Integer(), nullable=False, server_default="0"),
    )
    # Elect the earliest ios- notification install per owner as primary.
    # Other device shapes (collectors, web) are never elected here; the
    # first phone to register after upgrade claims an empty primary slot
    # at runtime instead.
    bind = op.get_bind()
    truth = "1" if bind.dialect.name == "sqlite" else "true"
    active = "1" if bind.dialect.name == "sqlite" else "true"
    op.execute(
        f"""
        UPDATE devices SET is_primary_alert_device = {truth}
        WHERE is_active = {active}
          AND user_id IS NOT NULL
          AND id LIKE 'ios-%'
          AND id = (
              SELECT d2.id FROM devices d2
              WHERE d2.user_id = devices.user_id
                AND d2.is_active = {active}
                AND d2.id LIKE 'ios-%'
              ORDER BY d2.created_at ASC, d2.id ASC
              LIMIT 1
          )
        """
    )
    op.create_index(
        "uq_devices_one_primary_alert_per_user", "devices", ["user_id"],
        unique=True,
        sqlite_where=sa.text("is_primary_alert_device AND is_active"),
        postgresql_where=sa.text("is_primary_alert_device AND is_active"),
    )


def downgrade() -> None:
    op.drop_index("uq_devices_one_primary_alert_per_user", table_name="devices")
    op.drop_column("planning_profiles", "version")
    op.drop_column("notifications", "version")
    op.drop_column("devices", "alerts_opt_in")
    op.drop_column("devices", "is_primary_alert_device")
