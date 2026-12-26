"""Inferred automation rules with a dry-run-before-enable lifecycle.

A rule is *proposed* from evidence (never hand-defined as live behaviour),
starts ``disabled``, may be moved by the owner to ``dry_run`` where it only
records would-fire hits, and becomes ``enabled`` only through owner
ratification after at least one dry-run evaluation. Even enabled, a rule's
effect is staging a confirmable Inbox proposal -- never a silent mutation.
Ratification is owner-only and is deliberately not an MCP tool.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Column, Index, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class InferenceRule(SQLModel, table=True):
    __tablename__ = "inference_rules"
    __table_args__ = (
        CheckConstraint(
            "state IN ('disabled','dry_run','enabled','rejected')",
            name="ck_inference_rules_state",
        ),
        Index("ix_inference_rules_owner_state", "owner_user_id", "state"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    name: str = Field(max_length=160, nullable=False)
    # Why the system believes this rule exists; shown on the ratify card.
    evidence: str = Field(sa_column=Column(Text, nullable=False))
    # {"stream": "captures", "contains": "borrowed", "area_id": null}
    condition: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    # {"action_type": "create_commitment", "summary_template": "..."}
    effect: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))
    state: str = Field(default="disabled", max_length=20, nullable=False)
    dry_run_evaluations: int = Field(default=0, nullable=False)
    dry_run_hits: int = Field(default=0, nullable=False)
    # Capped would-fire log the owner reviews before ratifying.
    dry_run_log: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )
    last_evaluated_at: datetime | None = Field(default=None, nullable=True)
    ratified_at: datetime | None = Field(default=None, nullable=True)
    expires_at: datetime | None = Field(default=None, nullable=True)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)
