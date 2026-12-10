"""separate interpretation, authority and conclusion confidence

Revision ID: 031
Revises: 030
Create Date: 2026-10-22 21:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "031"
down_revision: str | Sequence[str] | None = "030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "memory_claims",
        sa.Column("interpretation_confidence", sa.Float(), nullable=True),
    )
    op.add_column(
        "memory_claims",
        sa.Column("evidence_authority", sa.Float(), nullable=True),
    )
    op.add_column(
        "memory_claims",
        sa.Column("authority_class", sa.String(), nullable=True),
    )
    op.add_column(
        "memory_claims",
        sa.Column("conclusion_confidence", sa.Float(), nullable=True),
    )
    op.create_check_constraint(
        "ck_memory_claims_interpretation_confidence",
        "memory_claims",
        "interpretation_confidence IS NULL OR "
        "(interpretation_confidence >= 0 AND interpretation_confidence <= 1)",
    )
    op.create_check_constraint(
        "ck_memory_claims_evidence_authority",
        "memory_claims",
        "evidence_authority IS NULL OR (evidence_authority >= 0 AND evidence_authority <= 1)",
    )
    op.create_check_constraint(
        "ck_memory_claims_conclusion_confidence",
        "memory_claims",
        "conclusion_confidence IS NULL OR "
        "(conclusion_confidence >= 0 AND conclusion_confidence <= 1)",
    )
    op.create_check_constraint(
        "ck_memory_claims_authority_class",
        "memory_claims",
        "authority_class IS NULL OR authority_class IN "
        "('direct_user','reported_third_party','model_inference','authoritative_record')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        "ck_memory_claims_authority_class",
        "memory_claims",
        type_="check",
    )
    op.drop_constraint(
        "ck_memory_claims_conclusion_confidence",
        "memory_claims",
        type_="check",
    )
    op.drop_constraint(
        "ck_memory_claims_evidence_authority",
        "memory_claims",
        type_="check",
    )
    op.drop_constraint(
        "ck_memory_claims_interpretation_confidence",
        "memory_claims",
        type_="check",
    )
    op.drop_column("memory_claims", "conclusion_confidence")
    op.drop_column("memory_claims", "authority_class")
    op.drop_column("memory_claims", "evidence_authority")
    op.drop_column("memory_claims", "interpretation_confidence")
