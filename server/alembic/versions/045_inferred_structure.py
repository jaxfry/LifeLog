"""inferred structure: structures, evidence, memberships, user constraints

Revision ID: 045
Revises: 044
Create Date: 2026-12-26

Megaloop IMPLEMENTATION A (inference engine). Four tables holding only what
Entity/LifeArea/MemoryClaim/ReviewItem cannot: lifecycle + pattern, scored
evidence, soft membership intervals, and durable user corrections.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "045"
down_revision: str | Sequence[str] | None = "044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "inferred_structures",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("label_source", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("existence_confidence", sa.Float(), nullable=False),
        sa.Column("label_confidence", sa.Float(), nullable=False),
        sa.Column("confidence_components", JSONB, nullable=False),
        sa.Column("pattern", JSONB, nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=True),
        sa.Column("life_area_id", sa.Uuid(), nullable=True),
        sa.Column("claim_id", sa.Uuid(), nullable=True),
        sa.Column("valid_from", sa.DateTime(), nullable=True),
        sa.Column("valid_until", sa.DateTime(), nullable=True),
        sa.Column("last_evidence_at", sa.DateTime(), nullable=True),
        sa.Column("evidence_day_count", sa.Integer(), nullable=False),
        sa.Column("source_kinds", JSONB, nullable=False),
        sa.Column("derivation_key", sa.String(), nullable=False),
        sa.Column("detector", sa.String(), nullable=False),
        sa.Column("detector_version", sa.Integer(), nullable=False),
        sa.Column("superseded_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "state IN ('candidate','proposed','ratified','rejected','dormant',"
            "'ended','merged','split','withdrawn')",
            name="ck_inferred_structures_state",
        ),
        sa.CheckConstraint(
            "existence_confidence >= 0 AND existence_confidence <= 1",
            name="ck_inferred_structures_existence",
        ),
        sa.CheckConstraint(
            "label_confidence >= 0 AND label_confidence <= 1",
            name="ck_inferred_structures_label_conf",
        ),
        sa.CheckConstraint(
            "valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from",
            name="ck_inferred_structures_valid_range",
        ),
        sa.ForeignKeyConstraint(["claim_id"], ["memory_claims.id"]),
        sa.ForeignKeyConstraint(["entity_id"], ["entities.id"]),
        sa.ForeignKeyConstraint(["life_area_id"], ["life_areas.id"]),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["superseded_by"], ["inferred_structures.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "owner_user_id", "derivation_key", name="uq_inferred_structure_derivation"
        ),
    )
    op.create_index(
        "ix_inferred_structures_owner_state", "inferred_structures",
        ["owner_user_id", "state"],
    )
    op.create_index(
        "ix_inferred_structures_owner_kind", "inferred_structures",
        ["owner_user_id", "kind"],
    )
    for column in ("owner_user_id", "kind", "state", "entity_id", "life_area_id",
                   "claim_id", "derivation_key"):
        op.create_index(
            f"ix_inferred_structures_{column}", "inferred_structures", [column]
        )

    op.create_table(
        "structure_evidence",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("structure_id", sa.Uuid(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("signal_group", sa.String(), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False),
        sa.Column("detail", JSONB, nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "role IN ('support','contradict','label')",
            name="ck_structure_evidence_role",
        ),
        sa.ForeignKeyConstraint(["structure_id"], ["inferred_structures.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "structure_id", "target_type", "target_id", "role", "signal_group",
            name="uq_structure_evidence_target",
        ),
    )
    op.create_index(
        "ix_structure_evidence_structure", "structure_evidence",
        ["structure_id", "role"],
    )
    op.create_index(
        "ix_structure_evidence_structure_id", "structure_evidence", ["structure_id"]
    )
    op.create_index(
        "ix_structure_evidence_target_id", "structure_evidence", ["target_id"]
    )

    op.create_table(
        "membership_assignments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("structure_id", sa.Uuid(), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("start_time", sa.DateTime(), nullable=False),
        sa.Column("end_time", sa.DateTime(), nullable=False),
        sa.Column("p", sa.Float(), nullable=False),
        sa.Column("band", sa.String(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("method", sa.String(), nullable=False),
        sa.Column("method_version", sa.Integer(), nullable=False),
        sa.Column("components", JSONB, nullable=False),
        sa.Column("derivation_key", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("p >= 0 AND p <= 1", name="ck_membership_assignments_p"),
        sa.CheckConstraint(
            "band IN ('certain','ambiguous','excluded')",
            name="ck_membership_assignments_band",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["structure_id"], ["inferred_structures.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "owner_user_id", "target_type", "target_id", "structure_id",
            "method_version", name="uq_membership_assignment_target",
        ),
    )
    op.create_index(
        "ix_membership_assignments_structure_time", "membership_assignments",
        ["owner_user_id", "structure_id", "start_time"],
    )
    op.create_index(
        "ix_membership_assignments_target", "membership_assignments",
        ["owner_user_id", "target_type", "target_id"],
    )
    for column in ("owner_user_id", "structure_id", "target_id", "start_time",
                   "band", "derivation_key"):
        op.create_index(
            f"ix_membership_assignments_{column}", "membership_assignments", [column]
        )

    op.create_table(
        "user_constraints",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=False),
        sa.Column("constraint_type", sa.String(), nullable=False),
        sa.Column("structure_id", sa.Uuid(), nullable=True),
        sa.Column("target_type", sa.String(), nullable=True),
        sa.Column("target_id", sa.Uuid(), nullable=True),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("source_review_item_id", sa.Uuid(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["source_review_item_id"], ["review_items.id"]),
        sa.ForeignKeyConstraint(["structure_id"], ["inferred_structures.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_user_constraints_owner_type", "user_constraints",
        ["owner_user_id", "constraint_type", "active"],
    )
    op.create_index(
        "ix_user_constraints_structure", "user_constraints",
        ["structure_id", "active"],
    )
    for column in ("owner_user_id", "constraint_type", "structure_id",
                   "target_id", "fingerprint", "active"):
        op.create_index(f"ix_user_constraints_{column}", "user_constraints", [column])


def downgrade() -> None:
    op.drop_table("user_constraints")
    op.drop_table("membership_assignments")
    op.drop_table("structure_evidence")
    op.drop_table("inferred_structures")
