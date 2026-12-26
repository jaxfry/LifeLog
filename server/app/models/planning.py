import uuid
from datetime import UTC, datetime, time
from typing import Any

from sqlalchemy import CheckConstraint, Column, Index, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class PlanningProfile(SQLModel, table=True):
    __tablename__ = "planning_profiles"
    __table_args__ = (
        UniqueConstraint("owner_user_id", name="uq_planning_profile_owner"),
        CheckConstraint("buffer_days >= 0", name="ck_planning_profile_buffer_days"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    timezone: str = Field(nullable=False)
    daily_capacity_minutes: dict[str, int] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    preferred_block_minutes: list[int] = Field(
        default_factory=lambda: [5, 15, 25],
        sa_column=Column(JSONB, nullable=False),
    )
    buffer_days: int = Field(default=1, nullable=False)
    quiet_hours: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)
    # Optimistic-lock token (c4): notification_sync registry is a JSON
    # read-modify-write in data; concurrent phone acks lost registry
    # entries the same way notification events were lost.
    version: int = Field(default=0, exclude=True, nullable=False)


PlanningProfile.__mapper__.version_id_col = PlanningProfile.__table__.c.version


class AvailabilityWindow(SQLModel, table=True):
    __tablename__ = "availability_windows"
    __table_args__ = (
        CheckConstraint("weekday >= 0 AND weekday <= 6", name="ck_availability_weekday"),
        CheckConstraint("ends_at > starts_at", name="ck_availability_time"),
        CheckConstraint(
            "kind IN ('available','blocked','preferred')",
            name="ck_availability_kind",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    weekday: int = Field(nullable=False, index=True)
    starts_at: time = Field(nullable=False)
    ends_at: time = Field(nullable=False)
    kind: str = Field(default="available", nullable=False, index=True)
    label: str | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)


class WorkBreakdownItem(SQLModel, table=True):
    __tablename__ = "work_breakdown_items"
    __table_args__ = (
        CheckConstraint(
            "status IN ('suggested','ready','in_progress','completed','skipped','cancelled')",
            name="ck_work_breakdown_status",
        ),
        CheckConstraint("estimated_minutes >= 0", name="ck_work_breakdown_estimate"),
        Index("ix_work_breakdown_commitment_order", "commitment_id", "position"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    commitment_id: uuid.UUID = Field(foreign_key="commitments.id", nullable=False, index=True)
    parent_id: uuid.UUID | None = Field(default=None, foreign_key="work_breakdown_items.id", index=True)
    title: str = Field(nullable=False)
    position: int = Field(default=0, nullable=False)
    estimated_minutes: int = Field(default=15, nullable=False)
    status: str = Field(default="ready", nullable=False, index=True)
    origin: str = Field(default="user", nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class PlannerRun(SQLModel, table=True):
    """An immutable planning calculation and the inputs that produced it."""

    __tablename__ = "planner_runs"
    __table_args__ = (
        CheckConstraint("window_end_at > window_start_at", name="ck_planner_run_window"),
        CheckConstraint(
            "status IN ('running','completed','failed','superseded')",
            name="ck_planner_run_status",
        ),
        UniqueConstraint(
            "owner_user_id",
            "input_fingerprint",
            "planner_version",
            name="uq_planner_run_input_version",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    window_start_at: datetime = Field(nullable=False, index=True)
    window_end_at: datetime = Field(nullable=False, index=True)
    timezone: str = Field(nullable=False)
    input_fingerprint: str = Field(nullable=False, index=True)
    planner_version: int = Field(default=1, nullable=False)
    status: str = Field(default="running", nullable=False, index=True)
    inputs: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    output: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    completed_at: datetime | None = None


class WorkSession(SQLModel, table=True):
    __tablename__ = "work_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running','completed','blocked','abandoned')",
            name="ck_work_session_status",
        ),
        CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at",
            name="ck_work_session_range",
        ),
        CheckConstraint(
            "planned_minutes IS NULL OR planned_minutes >= 0",
            name="ck_work_session_planned_minutes",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    commitment_id: uuid.UUID = Field(foreign_key="commitments.id", nullable=False, index=True)
    breakdown_item_id: uuid.UUID | None = Field(default=None, foreign_key="work_breakdown_items.id", index=True)
    started_at: datetime = Field(nullable=False, index=True)
    ended_at: datetime | None = None
    planned_minutes: int | None = None
    status: str = Field(default="running", nullable=False, index=True)
    note: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)
