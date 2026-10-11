import uuid
from datetime import UTC, date, datetime, time
from typing import Any

from sqlalchemy import CheckConstraint, Column, Index, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AcademicTerm(SQLModel, table=True):
    __tablename__ = "academic_terms"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "slug", name="uq_academic_term_owner_slug"),
        CheckConstraint("ends_on >= starts_on", name="ck_academic_term_range"),
        Index("ix_academic_terms_owner_active", "owner_user_id", "is_active"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    life_area_id: uuid.UUID = Field(foreign_key="life_areas.id", nullable=False, index=True)
    slug: str = Field(nullable=False, index=True)
    name: str = Field(nullable=False)
    timezone: str = Field(nullable=False)
    starts_on: date = Field(nullable=False)
    ends_on: date = Field(nullable=False)
    is_active: bool = Field(default=True, nullable=False, index=True)
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class CourseSection(SQLModel, table=True):
    __tablename__ = "course_sections"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "term_id", "slug", name="uq_course_section_term_slug"),
        Index("ix_course_sections_owner_active", "owner_user_id", "is_active"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    term_id: uuid.UUID = Field(foreign_key="academic_terms.id", nullable=False, index=True)
    course_entity_id: uuid.UUID = Field(foreign_key="entities.id", nullable=False, index=True)
    slug: str = Field(nullable=False, index=True)
    display_name: str = Field(nullable=False, index=True)
    code: str | None = Field(default=None, index=True)
    section: str | None = None
    color: str | None = None
    room: str | None = None
    is_active: bool = Field(default=True, nullable=False, index=True)
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class CourseMeetingPattern(SQLModel, table=True):
    __tablename__ = "course_meeting_patterns"
    __table_args__ = (
        CheckConstraint("weekday >= 0 AND weekday <= 6", name="ck_course_meeting_weekday"),
        CheckConstraint("ends_at > starts_at", name="ck_course_meeting_time"),
        CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name="ck_course_meeting_effective_range",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    course_section_id: uuid.UUID = Field(foreign_key="course_sections.id", nullable=False, index=True)
    weekday: int = Field(nullable=False, index=True)
    starts_at: time = Field(nullable=False)
    ends_at: time = Field(nullable=False)
    effective_from: date = Field(nullable=False)
    effective_until: date | None = None
    room: str | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)


class ClassMeeting(SQLModel, table=True):
    __tablename__ = "class_meetings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('scheduled','recording','processing','ready','cancelled','missed')",
            name="ck_class_meeting_status",
        ),
        CheckConstraint(
            "actual_end_at IS NULL OR actual_start_at IS NULL OR actual_end_at >= actual_start_at",
            name="ck_class_meeting_actual_range",
        ),
        CheckConstraint(
            "scheduled_end_at IS NULL OR scheduled_end_at > scheduled_start_at",
            name="ck_class_meeting_scheduled_range",
        ),
        CheckConstraint(
            "context_confidence IS NULL OR (context_confidence >= 0 AND context_confidence <= 1)",
            name="ck_class_meeting_context_confidence",
        ),
        Index("ix_class_meetings_owner_scheduled", "owner_user_id", "scheduled_start_at"),
        UniqueConstraint("source_event_id", name="uq_class_meeting_source_event"),
        UniqueConstraint(
            "meeting_pattern_id",
            "scheduled_start_at",
            name="uq_class_meeting_pattern_start",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    course_section_id: uuid.UUID = Field(foreign_key="course_sections.id", nullable=False, index=True)
    session_id: uuid.UUID | None = Field(default=None, foreign_key="sessions.id", index=True)
    capture_id: uuid.UUID | None = Field(default=None, foreign_key="captures.id", index=True)
    meeting_pattern_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="course_meeting_patterns.id",
        index=True,
    )
    source_event_id: uuid.UUID | None = Field(default=None, foreign_key="events.id", index=True)
    scheduled_start_at: datetime = Field(nullable=False, index=True)
    scheduled_end_at: datetime | None = None
    actual_start_at: datetime | None = None
    actual_end_at: datetime | None = None
    status: str = Field(default="scheduled", nullable=False, index=True)
    context_confidence: float | None = None
    summary_id: uuid.UUID | None = Field(default=None, foreign_key="memory_summaries.id")
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class AcademicSourceLink(SQLModel, table=True):
    """Stable source identity and field provenance for one canonical School object."""

    __tablename__ = "academic_source_links"
    __table_args__ = (
        UniqueConstraint(
            "source_record_id",
            "object_type",
            name="uq_academic_source_link_record_object",
        ),
        Index(
            "ix_academic_source_link_object",
            "owner_user_id",
            "object_type",
            "object_id",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    connection_id: uuid.UUID = Field(foreign_key="source_connections.id", nullable=False, index=True)
    source_record_id: uuid.UUID = Field(foreign_key="source_records.id", nullable=False, index=True)
    object_type: str = Field(nullable=False, index=True)
    object_id: uuid.UUID = Field(nullable=False, index=True)
    external_key: str = Field(nullable=False)
    external_revision: str | None = None
    field_provenance: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    last_observed_at: datetime | None = None
    is_deleted: bool = Field(default=False, nullable=False, index=True)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class AcademicWork(SQLModel, table=True):
    __tablename__ = "academic_work"
    __table_args__ = (
        UniqueConstraint("commitment_id", name="uq_academic_work_commitment"),
        CheckConstraint(
            "kind IN ('assignment','test','quiz','project','reading','practice','other')",
            name="ck_academic_work_kind",
        ),
        CheckConstraint(
            "estimate_min_minutes IS NULL OR estimate_min_minutes >= 0",
            name="ck_academic_work_estimate_min",
        ),
        CheckConstraint(
            "estimate_max_minutes IS NULL OR "
            "(estimate_min_minutes IS NOT NULL AND estimate_max_minutes >= estimate_min_minutes)",
            name="ck_academic_work_estimate_range",
        ),
        CheckConstraint(
            "weighting_percent IS NULL OR (weighting_percent >= 0 AND weighting_percent <= 100)",
            name="ck_academic_work_weighting",
        ),
        Index("ix_academic_work_owner_section", "owner_user_id", "course_section_id"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    commitment_id: uuid.UUID = Field(foreign_key="commitments.id", nullable=False, index=True)
    course_section_id: uuid.UUID = Field(foreign_key="course_sections.id", nullable=False, index=True)
    kind: str = Field(default="assignment", nullable=False, index=True)
    submission_method: str | None = None
    weighting_percent: float | None = None
    estimate_min_minutes: int | None = None
    estimate_max_minutes: int | None = None
    estimate_source: str | None = None
    difficulty: str | None = None
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class AcademicSubmission(SQLModel, table=True):
    __tablename__ = "academic_submissions"
    __table_args__ = (
        CheckConstraint(
            "state IN ('unknown','draft','submitted','returned','reclaimed','graded','missing')",
            name="ck_academic_submission_state",
        ),
        UniqueConstraint(
            "owner_user_id", "academic_work_id", "attempt_key", name="uq_academic_submission_attempt"
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    academic_work_id: uuid.UUID = Field(foreign_key="academic_work.id", nullable=False, index=True)
    attempt_key: str = Field(default="default", nullable=False)
    state: str = Field(default="unknown", nullable=False, index=True)
    source_record_id: uuid.UUID | None = Field(default=None, foreign_key="source_records.id", index=True)
    evidence_span_id: uuid.UUID | None = Field(default=None, foreign_key="evidence_spans.id", index=True)
    submitted_at: datetime | None = None
    returned_at: datetime | None = None
    graded_at: datetime | None = None
    is_inferred: bool = Field(default=False, nullable=False)
    attachments: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class AcademicSubmissionState(SQLModel, table=True):
    __tablename__ = "academic_submission_states"
    __table_args__ = (
        CheckConstraint(
            "state IN ('unknown','draft','submitted','returned','reclaimed','graded','missing')",
            name="ck_academic_submission_history_state",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    submission_id: uuid.UUID = Field(foreign_key="academic_submissions.id", nullable=False, index=True)
    state: str = Field(nullable=False, index=True)
    source_record_id: uuid.UUID | None = Field(default=None, foreign_key="source_records.id", index=True)
    evidence_span_id: uuid.UUID | None = Field(default=None, foreign_key="evidence_spans.id", index=True)
    observed_at: datetime = Field(nullable=False, index=True)
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)


class LearningObjective(SQLModel, table=True):
    __tablename__ = "learning_objectives"
    __table_args__ = (Index("ix_learning_objectives_owner_section", "owner_user_id", "course_section_id"),)

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    course_section_id: uuid.UUID = Field(foreign_key="course_sections.id", nullable=False, index=True)
    topic_entity_id: uuid.UUID | None = Field(default=None, foreign_key="entities.id", index=True)
    description: str = Field(sa_column=Column(Text, nullable=False))
    introduced_at: datetime | None = None
    assessed_at: datetime | None = None
    evidence_span_id: uuid.UUID | None = Field(default=None, foreign_key="evidence_spans.id", index=True)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class MasteryObservation(SQLModel, table=True):
    __tablename__ = "mastery_observations"
    __table_args__ = (
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_mastery_confidence"),
        CheckConstraint(
            "value IS NOT NULL OR value_text IS NOT NULL",
            name="ck_mastery_value_present",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    learning_objective_id: uuid.UUID = Field(foreign_key="learning_objectives.id", nullable=False, index=True)
    method: str = Field(nullable=False, index=True)
    value: float | None = None
    value_text: str | None = None
    confidence: float = Field(default=1.0, nullable=False)
    evidence_span_id: uuid.UUID | None = Field(default=None, foreign_key="evidence_spans.id", index=True)
    observed_at: datetime = Field(nullable=False, index=True)
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
