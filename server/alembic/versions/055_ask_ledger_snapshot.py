"""ask ledger calibration snapshot (antihardcode round 2, REAUDIT-c3 §6; renumbered 054->055 at
integration-4, O owns 054)

Revision ID: 055
Revises: 054
Create Date: 2026-12-26 00:00:00.000000

ask_ledger_entries gains a JSONB snapshot of the decision-time scores
(existence/label confidence, kind, detector, components, ceilings, kind
distribution, value inputs, band words shown) so a verdict can be joined
to the numbers that produced the ask, not to the live structure's
mutated scores. Legacy rows keep {} (no snapshot was taken; honest
absence, not a fabricated backfill).
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "055"
down_revision: str | Sequence[str] | None = "054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ask_ledger_entries",
        sa.Column("snapshot", JSONB, nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("ask_ledger_entries", "snapshot")
