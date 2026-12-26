"""subject partitions and walls (megaloop Y)

Revision ID: 057
Revises: 056
Create Date: 2026-12-26 00:00:00.000000

- New ``subjects`` table: whose life a partition is about, with recorded
  consent (pending/granted/revoked/ended + basis). One self per owner.
- Nullable ``subject_id`` FK on captures/events/commitments/
  search_documents/brief_grants. NULL = owner-self partition: legacy
  rows keep their historical meaning, and legacy grants (empty
  ``subject_ids``, ``scope_all_subjects=false``) stay self-only when a
  proxy partition appears -- no retroactive widening.
- ``client_access_grants.subject_ids`` / ``scope_all_subjects``.
"""
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from alembic import op

revision: str = "057"
down_revision: str | Sequence[str] | None = "056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PARTITION_TABLES = ("captures", "events", "commitments", "search_documents")


def upgrade() -> None:
    op.create_table(
        "subjects",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_user_id", UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(), nullable=False, server_default="proxy"),
        sa.Column("consent_status", sa.String(), nullable=False,
                  server_default="pending"),
        sa.Column("consent_basis", sa.String(length=40), nullable=True),
        sa.Column("consent_note", sa.String(length=1000), nullable=True),
        sa.Column("consent_recorded_at", sa.DateTime(), nullable=True),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("end_reason", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "slug", name="uq_subject_owner_slug"),
        sa.CheckConstraint(
            "kind IN ('self','household','proxy','client')", name="ck_subjects_kind"),
        sa.CheckConstraint(
            "consent_status IN ('pending','granted','revoked','ended')",
            name="ck_subjects_consent_status"),
        sa.CheckConstraint(
            "consent_basis IS NULL OR consent_basis IN "
            "('self','subject_direct','guardian','legal_proxy','contract')",
            name="ck_subjects_consent_basis"),
    )
    op.create_index("ix_subjects_owner_user_id", "subjects", ["owner_user_id"])
    op.create_index("ix_subjects_slug", "subjects", ["slug"])
    op.create_index("ix_subjects_kind", "subjects", ["kind"])
    op.create_index("ix_subjects_consent_status", "subjects", ["consent_status"])
    op.create_index(
        "uq_subject_owner_self", "subjects", ["owner_user_id"], unique=True,
        sqlite_where=sa.text("kind = 'self'"),
        postgresql_where=sa.text("kind = 'self'"))
    op.create_index(
        "ix_subjects_owner_consent", "subjects",
        ["owner_user_id", "consent_status"])

    for table in _PARTITION_TABLES:
        op.add_column(table, sa.Column(
            "subject_id", UUID(as_uuid=True),
            sa.ForeignKey("subjects.id"), nullable=True))
        op.create_index(f"ix_{table}_subject_id", table, ["subject_id"])
    op.add_column("brief_grants", sa.Column(
        "subject_id", UUID(as_uuid=True),
        sa.ForeignKey("subjects.id", ondelete="CASCADE"), nullable=True))
    op.create_index("ix_brief_grants_subject_id", "brief_grants", ["subject_id"])

    op.add_column("client_access_grants", sa.Column(
        "subject_ids", JSONB, nullable=False, server_default="[]"))
    op.add_column("client_access_grants", sa.Column(
        "scope_all_subjects", sa.Boolean(), nullable=False,
        server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("client_access_grants", "scope_all_subjects")
    op.drop_column("client_access_grants", "subject_ids")
    op.drop_index("ix_brief_grants_subject_id", table_name="brief_grants")
    op.drop_column("brief_grants", "subject_id")
    for table in reversed(_PARTITION_TABLES):
        op.drop_index(f"ix_{table}_subject_id", table_name=table)
        op.drop_column(table, "subject_id")
    op.drop_table("subjects")
