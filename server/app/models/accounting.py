import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class AIUsage(SQLModel, table=True):
    __tablename__ = "ai_usage"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID | None = Field(default=None, foreign_key="users.id", index=True)
    timeline_entry_id: uuid.UUID | None = Field(
        default=None, foreign_key="timeline_entries.id"
    )
    operation: str | None = Field(default=None, index=True)
    # Cost-control dimensions (megaloop cost/latency s8.2 #3). Nullable so
    # legacy rows stay readable; record_usage fills them for new rows and
    # NULL surface counts as background in cap sums (conservative).
    purpose: str | None = Field(default=None, index=True)
    tier: str | None = Field(default=None)
    surface: str | None = Field(default=None, index=True)
    source_file_id: uuid.UUID | None = Field(default=None, foreign_key="file_attachments.id", index=True)
    source_event_id: uuid.UUID | None = Field(default=None, foreign_key="events.id", index=True)
    data: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB))
    provider: str = Field(nullable=False)
    model: str = Field(nullable=False)
    input_tokens: int = Field(default=0)
    output_tokens: int = Field(default=0)
    cost: float = Field(default=0.0)
    # Shadow cost: what this call would cost at cheap-tier rates if free or
    # unknown-cost access ended (s8.2 #1). Caps enforce on max(cost, shadow).
    shadow_cost: float = Field(default=0.0)
    # Integer micro-USD mirrors for exact enforcement/display (s8.2 #7).
    cost_micro_usd: int = Field(default=0)
    shadow_cost_micro_usd: int = Field(default=0)
    latency_ms: int = Field(default=0)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)

    @property
    def effective_cost(self) -> float:
        return max(self.cost or 0.0, self.shadow_cost or 0.0)


class AIBudgetReservation(SQLModel, table=True):
    """Pre-flight budget reservation (s8.2 #2).

    A row in ``reserved`` state counts against nested caps until it is
    settled to actual spend, released (failure before inference), or expires.
    This closes the check-then-spend race where N concurrent jobs all pass
    the budget check and all spend.
    """

    __tablename__ = "ai_budget_reservations"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", index=True)
    purpose: str = Field(index=True, nullable=False)
    surface: str = Field(default="background", index=True, nullable=False)
    estimated_micro_usd: int = Field(default=0, nullable=False)
    settled_micro_usd: int | None = Field(default=None)
    status: str = Field(default="reserved", index=True, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    expires_at: datetime = Field(nullable=False)
    settled_at: datetime | None = Field(default=None)
