"""Stable author-facing contracts for LifeLog source adapters."""

from lifelog_sdk.connectors import (
    CONNECTOR_EVENT_TYPES,
    CONNECTOR_SPECS,
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorRateLimited,
    normalize_connector,
)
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
from lifelog_sdk.flood import FloodConfig, FloodResult, preaggregate, sessionize
from lifelog_sdk.provenance import (
    Provenance,
    ProvenanceError,
    authority_for,
    validate_connector_event,
    validate_provenance,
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
    "CONNECTOR_EVENT_TYPES",
    "CONNECTOR_SPECS",
    "AcademicWorkObservation",
    "ConnectorAuthError",
    "ConnectorConfigError",
    "ConnectorRateLimited",
    "CourseSectionObservation",
    "EntityMapping",
    "EventEnvelope",
    "FloodConfig",
    "FloodResult",
    "LifeAreaDefinition",
    "MaterialObservation",
    "MeasurementMapping",
    "MeetingObservation",
    "PollContext",
    "PollPage",
    "Provenance",
    "ProvenanceError",
    "RelationMapping",
    "ResultObservation",
    "SchoolObservation",
    "SourceRecord",
    "SubmissionObservation",
    "authority_for",
    "normalize_connector",
    "preaggregate",
    "sessionize",
    "stable_revision",
    "validate_connector_event",
    "validate_provenance",
    "validate_school_observation",
]
