"""Stable author-facing contracts for LifeLog source adapters."""

from lifelog_sdk.contracts import (
    EntityMapping,
    EventEnvelope,
    LifeAreaDefinition,
    MeasurementMapping,
    PollContext,
    PollPage,
    RelationMapping,
    SourceRecord,
    stable_revision,
)
from lifelog_sdk.school import (
    AcademicWorkObservation,
    CourseSectionObservation,
    MaterialObservation,
    MeetingObservation,
    ResultObservation,
    SchoolObservation,
    SubmissionObservation,
    validate_school_observation,
)

__all__ = [
    "AcademicWorkObservation",
    "CourseSectionObservation",
    "EntityMapping",
    "EventEnvelope",
    "LifeAreaDefinition",
    "MaterialObservation",
    "MeasurementMapping",
    "MeetingObservation",
    "PollContext",
    "PollPage",
    "RelationMapping",
    "ResultObservation",
    "SchoolObservation",
    "SourceRecord",
    "SubmissionObservation",
    "stable_revision",
    "validate_school_observation",
]
