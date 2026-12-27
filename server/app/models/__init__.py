# School is an optional domain (composition.py): registering its tables
# must not make the core import school. I registered them for
# create_all/drill completeness; keep that only when school is enabled.
from app.core.config import school_module_composed as _school_composed
from app.models.accounting import AIBudgetReservation, AIUsage
from app.models.ask_ledger import AskLedgerEntry
from app.models.assistant_context import Conversation, ConversationTurn, UserContext
from app.models.attention import AttentionPolicy, QuestionEvidence, QuestionLinkDecision
from app.models.auth import Device, RecoveryCode, User
from app.models.brief import BriefGrant, SuppressedTopic
from app.models.captures import Capture, CaptureArtifact, CaptureTombstone, ProcessingJob, UploadSession, WorkflowOutbox
from app.models.claims import (
    ClaimEvidence,
    EntityMention,
    EntityResolutionDecision,
    FactEvidence,
    MemoryClaim,
)
from app.models.client_grants import ClientAccessGrant
from app.models.config import Extension, Prompt, SystemConfig
from app.models.context import ContextLink, LifeArea, LineageEpoch, MemoryPolicy, ReviewDecision, ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import (
    Commitment,
    CommitmentProgress,
    ContentChunk,
    FileAttachment,
    MemoryProposal,
    Notification,
    PlanBlock,
)
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
    UserConstraint,
)
from app.models.inference_rules import InferenceRule
from app.models.ingest import Event, RawLog
from app.models.intelligence import (
    DerivationAttempt,
    DerivationRun,
    DirtyScope,
    MemoryDependency,
    MemoryReading,
    MemorySummary,
)
from app.models.kernel import Entity, EntityAlias, EntityMerge, Measurement, Relation
from app.models.open_loops import OpenLoop
from app.models.ownership import AgentAuditEvent, ForgetTombstone
from app.models.pairing import PairingSession
from app.models.planning import (
    AvailabilityWindow,
    PlannerRun,
    PlanningProfile,
    WorkBreakdownItem,
    WorkSession,
)
from app.models.processing import DailySummary, Session, TimelineEntry
from app.models.retrieval import EmbeddingRecord, ProcessingFailure, SearchDocument

if _school_composed():
    from app.models.school import (
        AcademicSourceLink,
        AcademicSubmission,
        AcademicSubmissionState,
        AcademicTerm,
        AcademicWork,
        ClassMeeting,
        CourseMeetingPattern,
        CourseSection,
        LearningObjective,
        MasteryObservation,
    )
from app.models.sources import SourceCheckpoint, SourceConnection, SourceRecord, SourceSecret
from app.models.subjects import Subject

__all__ = [
    "AIBudgetReservation",
    "AIUsage",
    "AgentAuditEvent",
    "AskLedgerEntry",
    "AttentionPolicy",
    "AvailabilityWindow",
    "BriefGrant",
    "Capture",
    "CaptureArtifact",
    "CaptureTombstone",
    "ClaimEvidence",
    "ClientAccessGrant",
    "Commitment",
    "CommitmentProgress",
    "ContentChunk",
    "ContextLink",
    "Conversation",
    "ConversationTurn",
    "DailySummary",
    "DerivationAttempt",
    "DerivationRun",
    "Device",
    "DirtyScope",
    "EmbeddingRecord",
    "Entity",
    "EntityAlias",
    "EntityMention",
    "EntityMerge",
    "EntityResolutionDecision",
    "Event",
    "EvidenceDocument",
    "EvidenceSpan",
    "Extension",
    "FactEvidence",
    "FileAttachment",
    "ForgetTombstone",
    "InferenceRule",
    "InferredStructure",
    "LifeArea",
    "LineageEpoch",
    "Measurement",
    "MembershipAssignment",
    "MemoryClaim",
    "MemoryDependency",
    "MemoryPolicy",
    "MemoryProposal",
    "MemoryReading",
    "MemorySummary",
    "Notification",
    "OpenLoop",
    "PairingSession",
    "PlanBlock",
    "PlannerRun",
    "PlanningProfile",
    "ProcessingFailure",
    "ProcessingJob",
    "Prompt",
    "QuestionEvidence",
    "QuestionLinkDecision",
    "RawLog",
    "RecoveryCode",
    "Relation",
    "ReviewDecision",
    "ReviewItem",
    "SearchDocument",
    "Session",
    "SourceCheckpoint",
    "SourceConnection",
    "SourceRecord",
    "SourceSecret",
    "StructureEvidence",
    "Subject",
    "SuppressedTopic",
    "SystemConfig",
    "TimelineEntry",
    "UploadSession",
    "User",
    "UserConstraint",
    "UserContext",
    "WorkBreakdownItem",
    "WorkSession",
    "WorkflowOutbox",
]

if _school_composed():
    __all__ += [
        "AcademicSourceLink",
        "AcademicSubmission",
        "AcademicSubmissionState",
        "AcademicTerm",
        "AcademicWork",
        "ClassMeeting",
        "CourseMeetingPattern",
        "CourseSection",
        "LearningObjective",
        "MasteryObservation",
    ]
