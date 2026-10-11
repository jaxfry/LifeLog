"""Add durable workflow leases/outbox and versioned recall embeddings.

Revision ID: 018
Revises: 017
"""

import pgvector.sqlalchemy
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "018"
down_revision = "017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "processing_jobs",
        sa.Column("work_key", sa.String(), nullable=False, server_default="root"),
    )
    op.add_column("processing_jobs", sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"))
    op.add_column(
        "processing_jobs",
        sa.Column("dependency_job_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default="[]"),
    )
    op.add_column("processing_jobs", sa.Column("lease_token", sa.Uuid(), nullable=True))
    op.add_column("processing_jobs", sa.Column("lease_expires_at", sa.DateTime(), nullable=True))
    op.add_column("processing_jobs", sa.Column("heartbeat_at", sa.DateTime(), nullable=True))
    op.add_column("processing_jobs", sa.Column("available_at", sa.DateTime(), nullable=True))
    op.drop_constraint("uq_processing_job_stage_version", "processing_jobs", type_="unique")
    op.create_unique_constraint(
        "uq_processing_job_stage_version",
        "processing_jobs",
        ["target_type", "target_id", "stage", "input_version", "work_key"],
    )
    op.create_index("ix_processing_jobs_work_key", "processing_jobs", ["work_key"])
    op.create_index("ix_processing_jobs_lease_token", "processing_jobs", ["lease_token"])
    op.create_index("ix_processing_jobs_lease_expires_at", "processing_jobs", ["lease_expires_at"])
    op.create_index("ix_processing_jobs_heartbeat_at", "processing_jobs", ["heartbeat_at"])
    op.create_index("ix_processing_jobs_available_at", "processing_jobs", ["available_at"])

    op.create_table(
        "workflow_outbox",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("topic", sa.String(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("deduplication_key", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
        sa.Column("dispatched_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','dispatching','dispatched','failed','cancelled')",
            name="ck_workflow_outbox_status",
        ),
        sa.UniqueConstraint("deduplication_key", name="uq_workflow_outbox_deduplication"),
    )
    op.create_index("ix_workflow_outbox_topic", "workflow_outbox", ["topic"])
    op.create_index("ix_workflow_outbox_deduplication_key", "workflow_outbox", ["deduplication_key"])
    op.create_index("ix_workflow_outbox_status", "workflow_outbox", ["status"])
    op.create_index("ix_workflow_outbox_available_at", "workflow_outbox", ["available_at"])
    op.create_index(
        "ix_workflow_outbox_dispatch",
        "workflow_outbox",
        ["status", "available_at", "created_at"],
    )

    op.create_table(
        "embedding_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("search_document_id", sa.Uuid(), sa.ForeignKey("search_documents.id"), nullable=False),
        sa.Column("embedding", pgvector.sqlalchemy.Vector(dim=768), nullable=False),
        sa.Column("embedding_model", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "search_document_id", "embedding_model", "content_hash", name="uq_embedding_record_version"
        ),
    )
    op.create_index("ix_embedding_records_owner_user_id", "embedding_records", ["owner_user_id"])
    op.create_index("ix_embedding_records_search_document_id", "embedding_records", ["search_document_id"])
    op.create_index("ix_embedding_records_embedding_model", "embedding_records", ["embedding_model"])
    op.create_index("ix_embedding_records_content_hash", "embedding_records", ["content_hash"])
    op.create_index("ix_embedding_records_is_current", "embedding_records", ["is_current"])
    op.create_index(
        "ix_embedding_records_current", "embedding_records", ["search_document_id", "is_current"]
    )


def downgrade() -> None:
    op.drop_table("embedding_records")
    op.drop_table("workflow_outbox")
    op.drop_constraint("uq_processing_job_stage_version", "processing_jobs", type_="unique")
    for column in (
        "available_at", "heartbeat_at", "lease_expires_at", "lease_token", "dependency_job_ids", "max_attempts", "work_key"
    ):
        op.drop_column("processing_jobs", column)
    op.create_unique_constraint(
        "uq_processing_job_stage_version",
        "processing_jobs",
        ["target_type", "target_id", "stage", "input_version"],
    )
