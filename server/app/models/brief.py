"""A short-lived read grant. The original question and answer stay in memory."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class BriefGrant(SQLModel, table=True):
    __tablename__ = "brief_grants"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    area_id: uuid.UUID = Field(foreign_key="life_areas.id", ondelete="CASCADE")
    question_id: uuid.UUID = Field(foreign_key="captures.id", ondelete="CASCADE", index=True)
    # Subject partition this brief may read; NULL = owner self only.
    subject_id: uuid.UUID | None = Field(
        default=None, foreign_key="subjects.id", ondelete="CASCADE", index=True)
    token_hash: str = Field(unique=True, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    expires_at: datetime


class SuppressedTopic(SQLModel, table=True):
    """'Stop mentioning X.' Owner-scoped, visible, revocable negative memory.

    Ported from the agent-first experiment's SuppressedFact lemons guard: a
    fact can be true and still not worth surfacing. Matching is a
    case/punctuation-insensitive substring over brief/recall text; the
    underlying memory is untouched and returns when the rule is deleted.
    """

    __tablename__ = "suppressed_topics"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "pattern", name="uq_suppressed_topic_owner_pattern"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    pattern: str = Field(nullable=False, max_length=200)
    reason: str | None = Field(default=None, max_length=500)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
