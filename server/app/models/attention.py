"""Shared attention policy: when passive memory discoveries may interrupt."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AttentionPolicy(SQLModel, table=True):
    """One owner-scoped setting for proactive memory discovery surfacing."""

    __tablename__ = "attention_policies"
    __table_args__ = (
        UniqueConstraint("owner_user_id", name="uq_attention_policy_owner"),
        CheckConstraint(
            "level IN ('off','digest','interrupt_for_consequences')",
            name="ck_attention_policy_level",
        ),
        CheckConstraint(
            "digest_hour >= 0 AND digest_hour <= 23",
            name="ck_attention_policy_digest_hour",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    level: str = Field(default="interrupt_for_consequences", nullable=False, index=True)
    digest_hour: int = Field(default=18, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)
