"""ask ledger: life-map is a surfacing surface (megaloop O)

Revision ID: 054
Revises: 053
Create Date: 2026-12-26 00:00:00.000000
"""
from collections.abc import Sequence

from alembic import op

revision: str = "054"
down_revision: str | Sequence[str] | None = "053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = ("surface IN ('inbox','brief','voice_wake','voice_session',"
        "'push','digest')")
_NEW = ("surface IN ('inbox','brief','voice_wake','voice_session',"
        "'push','digest','map')")


def upgrade() -> None:
    with op.batch_alter_table("ask_ledger_entries") as batch:
        batch.drop_constraint("ck_ask_ledger_surface", type_="check")
        batch.create_check_constraint("ck_ask_ledger_surface", _NEW)


def downgrade() -> None:
    # Map-surface rows would violate the old constraint; they are audit
    # rows, so relabel them to the nearest pre-054 surface first.
    op.execute(
        "UPDATE ask_ledger_entries SET surface='inbox' WHERE surface='map'"
    )
    with op.batch_alter_table("ask_ledger_entries") as batch:
        batch.drop_constraint("ck_ask_ledger_surface", type_="check")
        batch.create_check_constraint("ck_ask_ledger_surface", _OLD)
