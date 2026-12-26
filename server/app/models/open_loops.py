"""Open loops: follow-ups LifeLog tracks across streams.

Six kinds (megaloop steal/google.md §2): waiting_on_them and owe_reply are
deterministic thread-state queries; owe_deliverable, owed_to_me and
inferred_gap come from extraction and therefore enter only as proposals;
confirmed_watch tracks a structured commitment (flight/delivery/reservation)
until it completes or cancels.

A loop is a claim, not a fact: it carries quoted evidence, computed
confidence, a ratification state, and a surface history so every nudge can
answer "why now, based on what, and what closes this".
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, Index, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class OpenLoop(SQLModel, table=True):
    __tablename__ = "open_loops"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "dedupe_key", name="uq_open_loop_owner_dedupe"),
        CheckConstraint(
            "kind IN ('waiting_on_them','owe_reply','owe_deliverable',"
            "'owed_to_me','confirmed_watch','inferred_gap')",
            name="ck_open_loop_kind",
        ),
        CheckConstraint(
            "state IN ('proposed','ratified','snoozed','closed','dropped','suppressed')",
            name="ck_open_loop_state",
        ),
        CheckConstraint(
            "origin IN ('deterministic','extraction','structured','user')",
            name="ck_open_loop_origin",
        ),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1", name="ck_open_loop_confidence"
        ),
        CheckConstraint(
            "closure_state IN ('none','proposed','confirmed')",
            name="ck_open_loop_closure_state",
        ),
        CheckConstraint(
            "draft_state IN ('none','staged','approved','discarded')",
            name="ck_open_loop_draft_state",
        ),
        Index("ix_open_loops_owner_state_due", "owner_user_id", "state", "due_at"),
        Index(
            "ix_open_loops_owner_counterparty_state",
            "owner_user_id",
            "counterparty_key",
            "state",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(
        foreign_key="users.id", nullable=False, index=True, ondelete="CASCADE"
    )
    # Subject partition tag (AY): subject_id = proxy partition,
    # NULL+kind=self = owner-self, NULL+kind=unknown = quarantined
    # (derived before tagging / mixed lineage; fails closed behind
    # walls, never assumed self).
    subject_id: uuid.UUID | None = Field(
        default=None, foreign_key="subjects.id", index=True)
    subject_kind: str = Field(default="unknown", nullable=False, index=True)
    kind: str = Field(nullable=False, index=True)
    # proposed | ratified | snoozed | closed | dropped | suppressed
    state: str = Field(default="proposed", nullable=False, index=True)
    # deterministic | extraction | structured | user
    origin: str = Field(nullable=False)
    # Stable identity for one loop: re-detection updates the row instead of
    # duplicating it, and a dropped row is the suppression tombstone that
    # stops the same loop being re-proposed (PRINCIPLES P7).
    dedupe_key: str = Field(nullable=False, index=True)
    counterparty_key: str = Field(nullable=False, index=True)
    counterparty_label: str | None = None
    title: str = Field(nullable=False)
    # Quoted evidence spans: [{stream, thread_key, direction, occurred_at,
    # quote, source_ref}]. No evidence, no loop (P3).
    evidence: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )
    # Deterministic topic tokens used for cross-stream closure matching.
    topic_tokens: list[str] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )
    confidence: float = Field(default=0.5, nullable=False)
    opened_at: datetime = Field(nullable=False, index=True)
    due_at: datetime | None = Field(default=None, index=True)
    # Counterparty's usual reply latency (hours) when history supports one;
    # age thresholds are relative to it, not fixed days.
    cadence_baseline_hours: float | None = None
    why_now: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    # Closure: deterministic evidence auto-closes thread-state/watch loops;
    # extracted-kind closure only proposes (grey-out) until ratified.
    closure_state: str = Field(default="none", nullable=False)
    closure_evidence: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    closed_at: datetime | None = None
    # done | handled_elsewhere | not_a_loop | wrong_time | auto_closed |
    # watch_completed | watch_cancelled
    resolution_label: str | None = None
    snoozed_until: datetime | None = None
    snooze_count: int = Field(default=0, nullable=False)
    # [{surface, at}] — dedupe across surfaces; a loop shown in the brief
    # does not also push the same day.
    surface_history: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )
    # Follow-up draft: staged for the user, never sent by LifeLog.
    draft_text: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    draft_state: str = Field(default="none", nullable=False)
    draft_staged_at: datetime | None = None
    data: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False)
    )
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)
