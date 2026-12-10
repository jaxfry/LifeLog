"""memory readings

Revision ID: 030
Revises: 029
Create Date: 2026-10-22 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "030"
down_revision: str | Sequence[str] | None = "029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "memory_readings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("source_type", sa.String(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("capture_id", sa.Uuid(), nullable=True),
        sa.Column("evidence_document_id", sa.Uuid(), nullable=True),
        sa.Column("evidence_span_id", sa.Uuid(), nullable=True),
        sa.Column("reader", sa.String(), nullable=False),
        sa.Column("reader_version", sa.String(), nullable=False),
        sa.Column("prompt_version", sa.String(), nullable=True),
        sa.Column("model", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("observations", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("coverage", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("derivation_key", sa.String(), nullable=False),
        sa.Column("is_superseded", sa.Boolean(), nullable=False),
        sa.Column("superseded_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','completed','failed','superseded')",
            name="ck_memory_readings_status",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["capture_id"], ["captures.id"]),
        sa.ForeignKeyConstraint(["evidence_document_id"], ["evidence_documents.id"]),
        sa.ForeignKeyConstraint(["evidence_span_id"], ["evidence_spans.id"]),
        sa.ForeignKeyConstraint(["superseded_by"], ["memory_readings.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_user_id", "derivation_key", name="uq_memory_reading_derivation"),
    )
    op.create_index("ix_memory_readings_owner_user_id", "memory_readings", ["owner_user_id"])
    op.create_index("ix_memory_readings_source_type", "memory_readings", ["source_type"])
    op.create_index("ix_memory_readings_source_id", "memory_readings", ["source_id"])
    op.create_index("ix_memory_readings_capture_id", "memory_readings", ["capture_id"])
    op.create_index(
        "ix_memory_readings_evidence_document_id", "memory_readings", ["evidence_document_id"]
    )
    op.create_index("ix_memory_readings_evidence_span_id", "memory_readings", ["evidence_span_id"])
    op.create_index("ix_memory_readings_status", "memory_readings", ["status"])
    op.create_index("ix_memory_readings_derivation_key", "memory_readings", ["derivation_key"])
    op.create_index("ix_memory_readings_is_superseded", "memory_readings", ["is_superseded"])
    op.create_index(
        "ix_memory_readings_source_current",
        "memory_readings",
        ["source_type", "source_id", "is_superseded"],
    )
    op.create_index(
        "ix_memory_readings_owner_created", "memory_readings", ["owner_user_id", "created_at"]
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_memory_readings_owner_created", table_name="memory_readings")
    op.drop_index("ix_memory_readings_source_current", table_name="memory_readings")
    op.drop_index("ix_memory_readings_is_superseded", table_name="memory_readings")
    op.drop_index("ix_memory_readings_derivation_key", table_name="memory_readings")
    op.drop_index("ix_memory_readings_status", table_name="memory_readings")
    op.drop_index("ix_memory_readings_evidence_span_id", table_name="memory_readings")
    op.drop_index("ix_memory_readings_evidence_document_id", table_name="memory_readings")
    op.drop_index("ix_memory_readings_capture_id", table_name="memory_readings")
    op.drop_index("ix_memory_readings_source_id", table_name="memory_readings")
    op.drop_index("ix_memory_readings_source_type", table_name="memory_readings")
    op.drop_index("ix_memory_readings_owner_user_id", table_name="memory_readings")
    op.drop_table("memory_readings")
