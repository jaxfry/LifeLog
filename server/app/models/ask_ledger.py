"""Ask ledger (AMENDMENTS-1 §1): one budget across every surface.

One row per ask surfaced, written before the ask becomes visible. The
budget check is a deterministic query over this table; answering a card
does not refill the rolling windows. The ledger is the audit answer to
"why did it ask me that?" and is owner-inspectable via the inference API.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


ASK_CLASSES = ("structure", "merge_split", "dormant_reask", "commitment", "scope")
ASK_SURFACES = ("inbox", "brief", "voice_wake", "voice_session", "push", "digest", "map")
ASK_VERDICTS = (
    "ratified", "corrected", "rejected", "deferred", "ignored",
    "expired", "suppressed",
)
BUDGET_PHASES = ("cold", "forming", "steady")


class AskLedgerEntry(SQLModel, table=True):
    __tablename__ = "ask_ledger_entries"
    __table_args__ = (
        CheckConstraint(
            "ask_class IN ('structure','merge_split','dormant_reask',"
            "'commitment','scope')",
            name="ck_ask_ledger_class",
        ),
        CheckConstraint(
            "surface IN ('inbox','brief','voice_wake','voice_session',"
            "'push','digest','map')",
            name="ck_ask_ledger_surface",
        ),
        CheckConstraint(
            "budget_phase IN ('cold','forming','steady')",
            name="ck_ask_ledger_phase",
        ),
        CheckConstraint(
            "verdict IS NULL OR verdict IN ('ratified','corrected','rejected',"
            "'deferred','ignored','expired','suppressed')",
            name="ck_ask_ledger_verdict",
        ),
        Index("ix_ask_ledger_owner_surfaced", "owner_user_id", "surfaced_at"),
        Index("ix_ask_ledger_owner_subject", "owner_user_id", "subject_type",
              "subject_id"),
        Index("ix_ask_ledger_owner_outstanding", "owner_user_id", "verdict"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    ask_class: str = Field(nullable=False, index=True)
    subject_type: str = Field(nullable=False)
    subject_id: uuid.UUID = Field(nullable=False, index=True)
    surface: str = Field(nullable=False)
    batch_id: uuid.UUID | None = Field(default=None, index=True)
    budget_phase: str = Field(nullable=False)
    value_score: float = Field(default=0.0, nullable=False)
    # Decision-time calibration snapshot (REAUDIT-c3 §6 Step 0): the
    # existence/label confidence, kind, detector, components, ceilings,
    # kind distribution, value inputs and band words AS SHOWN when this
    # ask surfaced. The live structure's scores mutate every inference
    # run; joining a verdict to today's confidence for yesterday's ask
    # would make calibration fiction. Content-free (no label text).
    snapshot: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    surfaced_at: datetime = Field(default_factory=_utcnow, nullable=False, index=True)
    verdict: str | None = Field(default=None, index=True)
    verdict_at: datetime | None = None
    deliberation_ms: int | None = None
    surface_privacy_tier: int = Field(default=1, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
