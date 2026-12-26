"""Inferred life structure: proposals, evidence, soft membership, constraints.

Design: megaloop inference-design.md. The user never defines structure;
detectors propose it with evidence + confidence, the user ratifies or
corrects in one tap, and corrections are durable ``UserConstraint`` rows
that every future inference run must obey. Nothing here is a fixed life
taxonomy: ``kind`` is an open-vocabulary label guess on a cluster.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


STRUCTURE_STATES = (
    "candidate", "proposed", "ratified", "rejected",
    "dormant", "ended", "merged", "split", "withdrawn",
)


class InferredStructure(SQLModel, table=True):
    """A recurring slice of a life, inferred from pattern evidence.

    Exists before ratification; projects into Entity/Relation/LifeArea on
    ratify. ``existence_confidence`` (is there a real recurring structure?)
    and ``label_confidence`` (is it a job? is it called X?) are separate
    numbers and must never be conflated.
    """

    __tablename__ = "inferred_structures"
    __table_args__ = (
        UniqueConstraint(
            "owner_user_id", "derivation_key", name="uq_inferred_structure_derivation"
        ),
        CheckConstraint(
            "state IN ('candidate','proposed','ratified','rejected','dormant',"
            "'ended','merged','split','withdrawn')",
            name="ck_inferred_structures_state",
        ),
        CheckConstraint(
            "existence_confidence >= 0 AND existence_confidence <= 1",
            name="ck_inferred_structures_existence",
        ),
        CheckConstraint(
            "label_confidence >= 0 AND label_confidence <= 1",
            name="ck_inferred_structures_label_conf",
        ),
        CheckConstraint(
            "valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from",
            name="ck_inferred_structures_valid_range",
        ),
        Index("ix_inferred_structures_owner_state", "owner_user_id", "state"),
        Index("ix_inferred_structures_owner_kind", "owner_user_id", "kind"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    # Open vocabulary, soft-validated: employment|education|client|project|
    # routine|place|person|person_circle|course|household|recurring_context|...
    kind: str = Field(nullable=False, index=True)
    label: str = Field(nullable=False)
    label_source: str = Field(default="mechanical", nullable=False)  # mechanical|llm|user
    state: str = Field(default="candidate", nullable=False, index=True)
    existence_confidence: float = Field(default=0.0, nullable=False)
    label_confidence: float = Field(default=0.0, nullable=False)
    # Per-signal-group log-odds contributions; rendered on the proposal card.
    confidence_components: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    # {dow_histogram, hour_histogram, median_start/end, place_key, top_apps,
    #  top_domains, top_tokens, top_people, cadence_days, session_count,
    #  distinct_days, first/last_seen, kind_distribution, seed_features, ...}
    pattern: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    entity_id: uuid.UUID | None = Field(default=None, foreign_key="entities.id", index=True)
    life_area_id: uuid.UUID | None = Field(
        default=None, foreign_key="life_areas.id", index=True
    )
    claim_id: uuid.UUID | None = Field(
        default=None, foreign_key="memory_claims.id", index=True
    )
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    last_evidence_at: datetime | None = None
    evidence_day_count: int = Field(default=0, nullable=False)
    source_kinds: list[str] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )
    derivation_key: str = Field(nullable=False, index=True)
    detector: str = Field(nullable=False)
    detector_version: int = Field(default=1, nullable=False)
    superseded_by: uuid.UUID | None = Field(
        default=None, foreign_key="inferred_structures.id"
    )
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class StructureEvidence(SQLModel, table=True):
    """Why we believe it: one row per supporting/contradicting observation."""

    __tablename__ = "structure_evidence"
    __table_args__ = (
        UniqueConstraint(
            "structure_id", "target_type", "target_id", "role", "signal_group",
            name="uq_structure_evidence_target",
        ),
        CheckConstraint(
            "role IN ('support','contradict','label')",
            name="ck_structure_evidence_role",
        ),
        Index("ix_structure_evidence_structure", "structure_id", "role"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    structure_id: uuid.UUID = Field(
        foreign_key="inferred_structures.id", nullable=False, index=True
    )
    target_type: str = Field(nullable=False)  # event|session|claim|span|source_record
    target_id: uuid.UUID = Field(nullable=False, index=True)
    role: str = Field(default="support", nullable=False)
    signal_group: str = Field(nullable=False)
    # Log-odds contribution actually counted (post per-source-per-day cap).
    weight: float = Field(default=0.0, nullable=False)
    detail: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    occurred_at: datetime = Field(nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)


class MembershipAssignment(SQLModel, table=True):
    """Soft assignment of an interval to a structure.

    The ONLY input to deterministic time calculations. ``band`` is derived
    from ``p`` plus user pins and stored for query speed.
    """

    __tablename__ = "membership_assignments"
    __table_args__ = (
        UniqueConstraint(
            "owner_user_id", "target_type", "target_id", "structure_id",
            "method_version",
            name="uq_membership_assignment_target",
        ),
        CheckConstraint("p >= 0 AND p <= 1", name="ck_membership_assignments_p"),
        CheckConstraint(
            "band IN ('certain','ambiguous','excluded')",
            name="ck_membership_assignments_band",
        ),
        Index(
            "ix_membership_assignments_structure_time",
            "owner_user_id", "structure_id", "start_time",
        ),
        Index(
            "ix_membership_assignments_target",
            "owner_user_id", "target_type", "target_id",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    structure_id: uuid.UUID = Field(
        foreign_key="inferred_structures.id", nullable=False, index=True
    )
    target_type: str = Field(nullable=False)  # session|event
    target_id: uuid.UUID = Field(nullable=False, index=True)
    start_time: datetime = Field(nullable=False, index=True)
    end_time: datetime = Field(nullable=False)
    p: float = Field(nullable=False)
    band: str = Field(nullable=False, index=True)
    origin: str = Field(default="inferred", nullable=False)
    # inferred|user_pin|user_exclude|rule_from_correction
    method: str = Field(default="inference", nullable=False)
    method_version: int = Field(default=1, nullable=False)
    components: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    derivation_key: str = Field(nullable=False, index=True)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class UserConstraint(SQLModel, table=True):
    """A correction that sticks. Checked before every proposal/membership write."""

    __tablename__ = "user_constraints"
    __table_args__ = (
        Index("ix_user_constraints_owner_type", "owner_user_id", "constraint_type", "active"),
        Index("ix_user_constraints_structure", "structure_id", "active"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    # not_a_structure|not_this_kind|rename|merge|split|pin_membership|
    # exclude_membership|ended_on|started_on|never_propose_pattern|
    # feature_override|defer
    constraint_type: str = Field(nullable=False, index=True)
    structure_id: uuid.UUID | None = Field(
        default=None, foreign_key="inferred_structures.id", index=True
    )
    target_type: str | None = None
    target_id: uuid.UUID | None = Field(default=None, index=True)
    payload: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    # Pattern fingerprint (hash of seed features) so a reclustered same-thing
    # is still suppressed after rejection/merge/split.
    fingerprint: str = Field(default="", nullable=False, index=True)
    source_review_item_id: uuid.UUID | None = Field(
        default=None, foreign_key="review_items.id"
    )
    active: bool = Field(default=True, nullable=False, index=True)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
