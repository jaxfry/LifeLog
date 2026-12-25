"""Shared attention policy: when passive memory discoveries may interrupt."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, Index, UniqueConstraint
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
        CheckConstraint(
            "proactive_daily_cap >= 0 AND proactive_daily_cap <= 50",
            name="ck_attention_policy_proactive_cap",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    level: str = Field(default="interrupt_for_consequences", nullable=False, index=True)
    digest_hour: int = Field(default=18, nullable=False)
    # Hard bound on proactive (passive-discovery) notifications per owner-local
    # day. Explicit commitment reminders are never governed by this cap.
    proactive_daily_cap: int = Field(default=1, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class QuestionLinkDecision(SQLModel, table=True):
    """An explicit choice about two originals. No copy of either text."""

    __tablename__ = "question_link_decisions"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "token", name="uq_question_link_owner_token"),
        Index("ix_question_link_owner_choice", "owner_user_id", "choice", "updated_at"),
        CheckConstraint("choice IN ('keep','dismiss')", name="ck_question_link_choice"),
        CheckConstraint(
            "(CASE WHEN note_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN span_id IS NULL THEN 0 ELSE 1 END + "
            "CASE WHEN event_id IS NULL THEN 0 ELSE 1 END) = 1",
            name="ck_question_link_one_source",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, ondelete="CASCADE")
    question_id: uuid.UUID = Field(foreign_key="captures.id", index=True, nullable=False, ondelete="CASCADE")
    note_id: uuid.UUID | None = Field(default=None, foreign_key="captures.id", index=True, ondelete="CASCADE")
    span_id: uuid.UUID | None = Field(default=None, foreign_key="evidence_spans.id", index=True, ondelete="CASCADE")
    event_id: uuid.UUID | None = Field(default=None, foreign_key="events.id", index=True, ondelete="CASCADE")
    token: str = Field(nullable=False)
    choice: str = Field(nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class QuestionEvidence(SQLModel, table=True):
    """One reader-proposed connection or open question. Text stays in the originals."""

    __tablename__ = "question_evidence"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "identity", name="uq_question_evidence_identity"),
        Index("ix_question_evidence_owner_created", "owner_user_id", "created_at"),
        CheckConstraint("question_start >= 0 AND question_end > question_start", name="ck_question_range"),
        CheckConstraint(
            "(answer_span_id IS NULL AND answer_start IS NULL AND answer_end IS NULL) OR "
            "(answer_span_id IS NOT NULL AND answer_start IS NOT NULL AND answer_end IS NOT NULL "
            "AND answer_start >= 0 AND answer_end > answer_start)", name="ck_answer_range",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, ondelete="CASCADE")
    area_id: uuid.UUID | None = Field(default=None, foreign_key="life_areas.id", ondelete="CASCADE")
    run_id: uuid.UUID = Field(foreign_key="derivation_runs.id", index=True, nullable=False, ondelete="CASCADE")
    question_id: uuid.UUID = Field(foreign_key="captures.id", index=True, nullable=False, ondelete="CASCADE")
    question_span_id: uuid.UUID = Field(foreign_key="evidence_spans.id", index=True, nullable=False, ondelete="CASCADE")
    question_start: int
    question_end: int
    answer_span_id: uuid.UUID | None = Field(
        default=None, foreign_key="evidence_spans.id", index=True, ondelete="CASCADE",
    )
    answer_capture_id: uuid.UUID | None = Field(default=None, foreign_key="captures.id", index=True, ondelete="CASCADE")
    answer_start: int | None = None
    answer_end: int | None = None
    identity: str
    token: str = Field(index=True)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
