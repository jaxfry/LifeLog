"""Agent-first layer models: client tokens, suppressed facts, audit.

These are the anti-lock-in mechanism, not posture: a client (Solace, an
agent, a future device) holds a scoped, revocable token; revoking it makes
the client a stranger again. Suppressed facts are the lemons guard: a fact
can be true and still not worth surfacing.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Column, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ClientToken(SQLModel, table=True):
    """Scoped, revocable read token for an external client of LifeLog."""

    __tablename__ = "client_tokens"
    __table_args__ = (
        Index("ix_client_tokens_user_active", "user_id", "is_active"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    name: str = Field(nullable=False)  # e.g. "solace", "homework-agent"
    token_hash: str = Field(nullable=False, unique=True, index=True)
    # Life Area slugs this client may see. Empty = no area-scoped data.
    area_slugs: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    # Data classes: commitments, events, facts. Empty = none.
    data_classes: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    is_active: bool = Field(default=True, nullable=False, index=True)
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    revoked_at: datetime | None = None


class SuppressedFact(SQLModel, table=True):
    """'Stop bringing this up.' Negative memory with a reason."""

    __tablename__ = "suppressed_facts"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    # Case-insensitive substring matched against fact text/predicate.
    pattern: str = Field(nullable=False, index=True)
    reason: str | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)


class AgentAuditEntry(SQLModel, table=True):
    """Append-only audit for agent/client actions (tools, proactive, briefs)."""

    __tablename__ = "agent_audit_entries"
    __table_args__ = (
        Index("ix_agent_audit_user_created", "user_id", "created_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    actor: str = Field(nullable=False, index=True)  # "agent", "solace", "proactive", "user"
    action: str = Field(nullable=False, index=True)
    detail: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
