"""derived-data subject tags (megaloop AY)

Revision ID: 059
Revises: 058
Create Date: 2026-12-26 00:00:00.000000

- ``memory_claims`` / ``memory_readings`` / ``open_loops`` gain
  ``subject_id`` + ``subject_kind`` (self|other|unknown) so subject
  walls stop failing closed on ALL derived recall: a claim/reading/
  thread provably inside a grant's partition is readable, one from
  another partition (or mixed/unknown lineage) is not, and
  corroboration never crosses partitions.
- ``search_documents`` gains ``subject_kind`` so an unknown-attribution
  projection no longer reads as owner-self behind a wall.
- Backfill: pre-existing derived rows are owner-self (the same legacy
  assumption NULL subject_id already carried), except readings whose
  capture already sits in a proxy partition. Claims/open-loops with
  proxy lineage are re-tagged by the runtime backfill
  (``subjects.backfill_derived_subject_tags``) / on assignment, since
  unanimity across evidence rows is not a one-line UPDATE.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "059"
down_revision: str | Sequence[str] | None = "058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("memory_claims", "memory_readings", "open_loops")


def upgrade() -> None:
    # SQLite cannot ALTER-add an FK constraint; PG (the deployment
    # target) gets the real FK, SQLite gets the column+index.
    is_pg = op.get_bind().dialect.name == "postgresql"
    for table in _TABLES:
        # Fresh ForeignKey per column: reusing one object across tables
        # raises "This ForeignKey already has a parent" on PG
        # (integration-11 AW-script re-run caught it; SQLite hid it).
        fk = [sa.ForeignKey("subjects.id")] if is_pg else []
        op.add_column(table, sa.Column(
            "subject_id", sa.Uuid(), *fk, nullable=True))
        op.add_column(table, sa.Column(
            "subject_kind", sa.String(), nullable=False,
            server_default="unknown"))
        op.create_index(f"ix_{table}_subject_id", table, ["subject_id"])
        # Legacy rows predate partitions: owner-self, as NULL already meant.
        op.execute(sa.text(
            f"UPDATE {table} SET subject_kind = 'self'"))
    op.add_column("search_documents", sa.Column(
        "subject_kind", sa.String(), nullable=False, server_default="self"))
    op.create_index(
        "ix_search_documents_subject_kind", "search_documents", ["subject_kind"])
    bind = op.get_bind()
    rows = bind.execute(sa.text(
        "SELECT r.id, c.subject_id FROM memory_readings r "
        "JOIN captures c ON c.id = r.capture_id "
        "WHERE c.subject_id IS NOT NULL")).fetchall()
    for reading_id, subject_id in rows:
        bind.execute(sa.text(
            "UPDATE memory_readings SET subject_id = :sid, "
            "subject_kind = 'other' WHERE id = :rid"),
            {"sid": subject_id, "rid": reading_id})


def downgrade() -> None:
    op.drop_index("ix_search_documents_subject_kind", "search_documents")
    op.drop_column("search_documents", "subject_kind")
    for table in _TABLES:
        op.drop_index(f"ix_{table}_subject_id", table)
        op.drop_column(table, "subject_kind")
        op.drop_column(table, "subject_id")
