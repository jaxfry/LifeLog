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
from lifelog_sdk.oauth import (
    PROVIDERS as OAUTH_PROVIDERS,
)
from lifelog_sdk.oauth import (
    ClientCredentials,
    OAuthProvider,
    TokenSet,
    provider_for_extension,
    resolve_client,
)
from lifelog_sdk.oauth_pollers import calendar_poll, gmail_poll, spotify_poll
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
    "OAUTH_PROVIDERS",
    "AcademicWorkObservation",
    "ClientCredentials",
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
    "OAuthProvider",
    "PollContext",
    "PollPage",
    "Provenance",
    "ProvenanceError",
    "RelationMapping",
    "ResultObservation",
    "SchoolObservation",
    "SourceRecord",
    "SubmissionObservation",
    "TokenSet",
    "authority_for",
    "calendar_poll",
    "gmail_poll",
    "normalize_connector",
    "preaggregate",
    "provider_for_extension",
    "resolve_client",
    "sessionize",
    "spotify_poll",
    "stable_revision",
    "validate_connector_event",
    "validate_provenance",
    "validate_school_observation",
]
