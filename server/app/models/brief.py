"""A short-lived read grant. The original question and answer stay in memory."""

import uuid
from datetime import UTC, datetime

from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class BriefGrant(SQLModel, table=True):
    __tablename__ = "brief_grants"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    area_id: uuid.UUID = Field(foreign_key="life_areas.id", ondelete="CASCADE")
    question_id: uuid.UUID = Field(foreign_key="captures.id", ondelete="CASCADE", index=True)
    token_hash: str = Field(unique=True, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    expires_at: datetime
