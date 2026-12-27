"""Unified SQLAlchemy 2.0 ORM models matching postgres/init/02_schema.sql."""

from datetime import date, datetime
import enum
from typing import Any, Dict, List, Optional
import uuid as uuid_pkg

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    Computed,
    Date,
    DateTime,
    Double,
    Enum,
    Float,
    ForeignKey,
    MetaData,
    Text,
    UUID,
    text,
)
from sqlalchemy.dialects.postgresql import CITEXT, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.sql import func

PGVECTOR_AVAILABLE = True


class Base(DeclarativeBase):
    """Shared DeclarativeBase for all LifeLog SQLAlchemy 2.0 models."""

    metadata = MetaData()


class SuggestionStatus(str, enum.Enum):
    """Status of an AI-generated project suggestion."""

    pending = "pending"
    accepted = "accepted"
    rejected = "rejected"

    # Uppercase aliases for backwards compatibility with processing_service callers
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class EventKind(str, enum.Enum):
    """Enumeration for the different kinds of events that can be logged."""

    DIGITAL_ACTIVITY = "digital_activity"
    HEALTH_METRIC = "health_metric"
    LOCATION_VISIT = "location_visit"
    MEDIA_NOTE = "media_note"
    PHOTO = "photo"


class User(Base):
    """Represents a user of the LifeLog application (optional multi-tenant table)."""

    __tablename__ = "users"

    id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
    )
    username: Mapped[str] = mapped_column(CITEXT, unique=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(Text, nullable=False)


class Project(Base):
    """Represents a project that timeline entries can be associated with."""

    __tablename__ = "projects"

    id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
    )
    name: Mapped[str] = mapped_column(CITEXT, unique=True, nullable=False)
    embedding: Mapped[Optional[List[float]]] = mapped_column(Vector(128), nullable=True)
    manual_creation: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # Relationships
    timeline_entries: Mapped[List["TimelineEntry"]] = relationship(
        "TimelineEntry", back_populates="project"
    )
    aliases: Mapped[List["ProjectAlias"]] = relationship(
        "ProjectAlias", back_populates="project", cascade="all, delete-orphan"
    )


class ProjectAlias(Base):
    """Represents an alias for a project name for easier reference."""

    __tablename__ = "project_aliases"

    alias: Mapped[str] = mapped_column(CITEXT, primary_key=True)
    project_id: Mapped[Optional[uuid_pkg.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )

    # Relationships
    project: Mapped[Optional["Project"]] = relationship("Project", back_populates="aliases")


class ProjectSuggestion(Base):
    """Represents a suggested project that needs user review."""

    __tablename__ = "project_suggestions"

    id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
    )
    suggested_name: Mapped[str] = mapped_column(CITEXT, nullable=False)
    embedding: Mapped[Optional[List[float]]] = mapped_column(Vector(128), nullable=True)
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False)
    rationale: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    status: Mapped[SuggestionStatus] = mapped_column(
        Enum(
            SuggestionStatus,
            name="suggestion_status",
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
        default=SuggestionStatus.pending,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class TimelineSourceEvent(Base):
    """Association table linking timeline entries to their raw source events."""

    __tablename__ = "timeline_source_events"

    entry_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("timeline_entries.id", ondelete="CASCADE"),
        primary_key=True,
    )
    event_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )


timeline_source_events_table = TimelineSourceEvent.__table__


class Event(Base):
    """Represents a single raw event captured from a data source."""

    __tablename__ = "events"

    id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
    )
    user_id: Mapped[Optional[uuid_pkg.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    event_type: Mapped[EventKind] = mapped_column(
        Enum(
            EventKind,
            name="eventkind",
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    payload_hash: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    details: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    local_day: Mapped[date] = mapped_column(
        Date,
        Computed("(start_time AT TIME ZONE 'America/Vancouver')::date", persisted=True),
    )

    # Relationships
    digital_activity: Mapped[Optional["DigitalActivityData"]] = relationship(
        "DigitalActivityData",
        back_populates="event",
        uselist=False,
        cascade="all, delete-orphan",
    )
    photo_data: Mapped[Optional["PhotoData"]] = relationship(
        "PhotoData",
        back_populates="event",
        uselist=False,
        cascade="all, delete-orphan",
    )
    location_data: Mapped[Optional["LocationData"]] = relationship(
        "LocationData",
        back_populates="event",
        uselist=False,
        cascade="all, delete-orphan",
    )
    event_state: Mapped[Optional["EventState"]] = relationship(
        "EventState",
        back_populates="event",
        uselist=False,
        cascade="all, delete-orphan",
    )
    timeline_entries: Mapped[List["TimelineEntry"]] = relationship(
        "TimelineEntry",
        secondary=timeline_source_events_table,
        back_populates="source_events",
    )


class TimelineEntry(Base):
    """Represents an entry in the user's timeline generated from raw events."""

    __tablename__ = "timeline_entries"

    id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid_pkg.uuid4
    )
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    project_id: Mapped[Optional[uuid_pkg.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
    )
    local_day: Mapped[date] = mapped_column(
        Date,
        Computed("(start_time AT TIME ZONE 'America/Vancouver')::date", persisted=True),
    )

    # Relationships
    project: Mapped[Optional["Project"]] = relationship(
        "Project", back_populates="timeline_entries"
    )
    source_events: Mapped[List["Event"]] = relationship(
        "Event",
        secondary=timeline_source_events_table,
        back_populates="timeline_entries",
    )


# Backwards-compatible alias used by processing_service and tools
TimelineEntryOrm = TimelineEntry


class DigitalActivityData(Base):
    """Stores detailed information about digital activity events."""

    __tablename__ = "digital_activity_data"

    event_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )
    hostname: Mapped[str] = mapped_column(Text, nullable=False)
    app: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    title: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Relationships
    event: Mapped["Event"] = relationship("Event", back_populates="digital_activity")


class EventState(Base):
    """Tracks the processing state of an event."""

    __tablename__ = "event_state"

    event_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )

    # Relationships
    event: Mapped["Event"] = relationship("Event", back_populates="event_state")


class PhotoData(Base):
    """Stores metadata and embedding information related to a photo event."""

    __tablename__ = "photo_data"

    event_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Optional[List[float]]] = mapped_column(Vector(512), nullable=True)
    caption: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    photo_metadata: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        "metadata", JSONB, nullable=True
    )

    # Relationships
    event: Mapped["Event"] = relationship("Event", back_populates="photo_data")


class LocationData(Base):
    """Stores data related to a location visit event."""

    __tablename__ = "location_data"

    event_id: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )
    latitude: Mapped[float] = mapped_column(Double, nullable=False)
    longitude: Mapped[float] = mapped_column(Double, nullable=False)
    accuracy_m: Mapped[Optional[float]] = mapped_column(Double, nullable=True)
    place_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    source: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    # Relationships
    event: Mapped["Event"] = relationship("Event", back_populates="location_data")


class Meta(Base):
    """A key-value store for application-level metadata."""

    __tablename__ = "meta"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
