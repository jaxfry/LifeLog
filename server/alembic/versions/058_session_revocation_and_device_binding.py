"""session revocation epoch + device->extension binding (megaloop c8 AI)

Revision ID: 058
Revises: 057
Create Date: 2026-12-26 00:00:00.000000

- ``users.token_version``: access-token revocation epoch (logout-all,
  password change, refresh-token reuse). Existing tokens carry no
  ``tv`` claim and are read as version 0, so nobody is logged out by
  the upgrade itself; the first revocation kills them.
- ``devices.allowed_extension_ids``: extension ids a device key may
  claim on /ingest (finding 11). Backfilled from each device's raw-log
  history so existing multi-extension collectors keep working; a
  device with no history stays unbound and TOFU-binds its first
  extension unless the owner pre-binds it.
"""
import json
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "058"
down_revision: str | Sequence[str] | None = "057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column(
        "token_version", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("refresh_tokens", sa.Column(
        "revoked_reason", sa.String(), nullable=True))
    op.add_column("devices", sa.Column(
        "allowed_extension_ids", JSONB().with_variant(sa.JSON(), "sqlite"),
        nullable=False, server_default="[]"))
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT device_id, extension_id FROM raw_logs "
        "WHERE device_id IS NOT NULL GROUP BY device_id, extension_id"
    )).fetchall()
    by_device: dict[str, list[str]] = {}
    for device_id, extension_id in rows:
        if extension_id:
            by_device.setdefault(device_id, []).append(extension_id)
    for device_id, extension_ids in by_device.items():
        bind.execute(
            sa.text("UPDATE devices SET allowed_extension_ids = CAST(:ids AS jsonb) "
                    "WHERE id = :device_id")
            if bind.dialect.name == "postgresql" else
            sa.text("UPDATE devices SET allowed_extension_ids = :ids "
                    "WHERE id = :device_id"),
            {"ids": json.dumps(sorted(extension_ids)), "device_id": device_id},
        )


def downgrade() -> None:
    op.drop_column("devices", "allowed_extension_ids")
    op.drop_column("refresh_tokens", "revoked_reason")
    op.drop_column("users", "token_version")
