import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Optional

from sqlalchemy import CheckConstraint, Column, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from app.models.processing import Session


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class RawLog(SQLModel, table=True):
    __tablename__ = "raw_logs"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID | None = Field(default=None, foreign_key="users.id", index=True)
    ingest_key: str = Field(
        default_factory=lambda: uuid.uuid4().hex,
        unique=True,
        index=True,
        nullable=False,
    )
    device_id: str = Field(index=True, nullable=False)
    extension_id: str = Field(index=True, nullable=False)
    source_connection_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="source_connections.id",
        index=True,
    )
    source_record_id: uuid.UUID | None = Field(default=None, foreign_key="source_records.id", index=True)
    external_key: str | None = Field(default=None, index=True)
    external_revision: str | None = None
    source_updated_at: datetime | None = None
    update_policy: str = Field(default="append", nullable=False)
    payload: dict[str, Any] = Field(default=None, sa_column=Column(JSONB))
    client_timestamp: datetime | None = None
    client_timezone: str | None = None
    logical_date: str | None = Field(default=None, index=True)
    payload_hash: str = Field(index=True, nullable=False)
    semantic_key: str | None = Field(default=None, index=True)
    received_at: datetime = Field(default_factory=_utcnow, nullable=False)
    processing_status: str = Field(default="pending")


class Event(SQLModel, table=True):
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_owner_time_id", "owner_user_id", "start_time", "id"),
        CheckConstraint(
            "actor_kind IN ('owner','other','unknown')",
            name="ck_events_actor_kind",
        ),
        CheckConstraint(
            "subject_kind IN ('self','other','unknown')",
            name="ck_events_subject_kind",
        ),
        CheckConstraint(
            "attribution_confidence IS NULL OR "
            "(attribution_confidence >= 0 AND attribution_confidence <= 1)",
            name="ck_events_attribution_confidence",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID | None = Field(default=None, foreign_key="users.id", index=True)
    source_log_id: uuid.UUID = Field(
        foreign_key="raw_logs.id", nullable=False, index=True
    )
    session_id: uuid.UUID | None = Field(
        default=None, foreign_key="sessions.id", index=True
    )
    event_type: str = Field(index=True, nullable=False)
    start_time: datetime = Field(nullable=False)
    end_time: datetime | None = None
    data: dict[str, Any] = Field(default=None, sa_column=Column(JSONB))
    processing_version: int = Field(default=1)
    is_superseded: bool = Field(default=False)
    confidence: float | None = None
    memory_extraction_version: int | None = Field(default=None, index=True)
    superseded_by: uuid.UUID | None = Field(default=None, foreign_key="events.id")
    logical_date: str | None = Field(default=None, index=True)
    # Actor/subject attribution: source events default to unknown actor
    # (a shared scale/watch/speaker is not evidence it was the owner)
    # until a source or the owner attributes them.
    actor_kind: str = Field(default="unknown", nullable=False, index=True)
    actor_label: str | None = None
    subject_kind: str = Field(default="unknown", nullable=False, index=True)
    subject_label: str | None = None
    attribution_confidence: float | None = None
    attribution_source: str = Field(default="default", nullable=False)
    subject_id: uuid.UUID | None = Field(
        default=None, foreign_key="subjects.id", index=True)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)

    session: Optional["Session"] = Relationship(back_populates="events")
