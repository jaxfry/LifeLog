"""FTS index: 'english' -> 'simple' (anti-hardcode audit B2)

Revision ID: 046
Revises: 045 (renumbered in megaloop integration 1; was 045 on impl-b)
Create Date: 2026-12-25 23:59:00.000000

search_documents' GIN index used the English stemming/stopword config
while queries now use 'simple' so French-immersion and other
non-English content tokenizes intact. An expression index only serves
queries whose expression matches, so the index must be rebuilt with
the same config. (content_chunks already indexed 'simple' since 004;
its query side was the mismatched one.)
"""
from collections.abc import Sequence

from alembic import op

revision: str = "046"
down_revision: str | Sequence[str] | None = "045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP INDEX IF EXISTS ix_search_documents_fts")
    op.execute(
        "CREATE INDEX ix_search_documents_fts ON search_documents "
        "USING gin (to_tsvector('simple', content))"
    )


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP INDEX IF EXISTS ix_search_documents_fts")
    op.execute(
        "CREATE INDEX ix_search_documents_fts ON search_documents "
        "USING gin (to_tsvector('english', content))"
    )
