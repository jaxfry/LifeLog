"""Durable conversation continuity and explicit, versioned user declarations."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, Column, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Conversation(SQLModel, table=True):
    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint(
            "memory_mode IN ('contribute','private')",
            name="ck_conversations_memory_mode",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    area_id: uuid.UUID | None = Field(default=None, foreign_key="life_areas.id", index=True)
    timezone: str = Field(default="UTC", nullable=False)
    memory_mode: str = Field(default="contribute", nullable=False)
    memory_mode_changed_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class ConversationTurn(SQLModel, table=True):
    __tablename__ = "conversation_turns"
    __table_args__ = (
        UniqueConstraint("conversation_id", "request_id", "role", name="uq_conversation_turn_request_role"),
        CheckConstraint("role IN ('user','assistant')", name="ck_conversation_turn_role"),
        CheckConstraint("status IN ('pending','completed','failed')", name="ck_conversation_turn_status"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    conversation_id: uuid.UUID = Field(foreign_key="conversations.id", nullable=False, index=True)
    request_id: str = Field(nullable=False, max_length=200)
    role: str = Field(nullable=False)
    content: str = Field(sa_column=Column(Text, nullable=False))
    status: str = Field(default="completed", nullable=False)
    result: dict = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    retracted_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False, index=True)


class UserContext(SQLModel, table=True):
    """A user's declaration, never a model-inferred personality fact."""

    __tablename__ = "user_context"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "kind", "key", "revision", name="uq_user_context_revision"),
        CheckConstraint(
            "kind IN ('background','goal','instruction','preference','decision')",
            name="ck_user_context_kind",
        ),
        CheckConstraint("visibility IN ('global','private')", name="ck_user_context_visibility"),
        CheckConstraint("revision > 0", name="ck_user_context_revision"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    area_id: uuid.UUID | None = Field(default=None, foreign_key="life_areas.id", index=True)
    kind: str = Field(nullable=False, index=True)
    key: str = Field(nullable=False, max_length=100, index=True)
    content: str = Field(sa_column=Column(Text, nullable=False))
    revision: int = Field(default=1, nullable=False)
    is_current: bool = Field(default=True, nullable=False, index=True)
    visibility: str = Field(default="global", nullable=False)
    source_capture_id: uuid.UUID = Field(foreign_key="captures.id", nullable=False, index=True)
    observed_at: datetime = Field(default_factory=_utcnow, nullable=False, index=True)
    withdrawn_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
