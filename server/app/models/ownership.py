"""Ownership audit: who/what/when for proactive actions and agent writes.

Rows are deliberately content-free: ids, action names, counts and hashes only,
never titles or note text. A ``commitment_forgotten`` row therefore doubles as
the forget tombstone without retaining what was forgotten.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AgentAuditEvent(SQLModel, table=True):
    __tablename__ = "agent_audit_events"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('owner','agent','proactive','system','import')",
            name="ck_agent_audit_actor_type",
        ),
        Index("ix_agent_audit_owner_created", "owner_user_id", "created_at"),
        Index("ix_agent_audit_owner_action", "owner_user_id", "action"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    actor_type: str = Field(nullable=False, index=True)
    # Grant id for agent writes; never a token or secret.
    actor_id: str | None = Field(default=None, max_length=200)
    action: str = Field(nullable=False, index=True)
    target_type: str | None = Field(default=None, max_length=80)
    target_id: str | None = Field(default=None, max_length=200)
    evidence_type: str | None = Field(default=None, max_length=80)
    evidence_id: str | None = Field(default=None, max_length=200)
    # Counts/kinds/hashes only — callers must not put user content here.
    detail: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    revoked_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False, index=True)


class ForgetTombstone(SQLModel, table=True):
    """Content-free suppression key: forgotten things must not re-derive.

    Only a SHA-256 of the derivation/dedupe/identity key is stored, never
    the key itself (keys embed seed features / counterparty / quotes).
    Checked before inference proposals, open-loop upserts and restore, so
    a forget survives reprocessing, re-polling and export->restore.
    """

    __tablename__ = "forget_tombstones"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('structure_derivation','claim_derivation','open_loop_dedupe',"
            "'entity_identity','source_record')",
            name="ck_forget_tombstones_kind",
        ),
        Index("ix_forget_tombstones_owner_kind", "owner_user_id", "kind"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    kind: str = Field(nullable=False, index=True)
    key_hash: str = Field(nullable=False, max_length=64, index=True)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
