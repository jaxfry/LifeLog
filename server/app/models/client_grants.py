"""Scoped, revocable bearer grants for external AI agents and MCP clients."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Column
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ClientAccessGrant(SQLModel, table=True):
    """Owner-issued capability grant for an external MCP or API client.

    Plaintext tokens are never persisted; only the SHA-256 hash and a short
    non-secret display prefix are stored. Revoking a grant immediately blocks
    all subsequent requests without touching the owner's memories.
    """

    __tablename__ = "client_access_grants"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", ondelete="CASCADE", index=True)
    name: str = Field(max_length=120, nullable=False)
    client_type: str = Field(default="mcp", max_length=40, nullable=False)
    token_prefix: str = Field(max_length=24, nullable=False)
    token_hash: str = Field(unique=True, index=True, nullable=False)
    scope_all_areas: bool = Field(default=False, nullable=False)
    area_ids: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    capabilities: list[str] = Field(default_factory=lambda: ["read"], sa_column=Column(JSONB, nullable=False))
    # Finer grant algebra (megaloop F): areas x streams x window x purpose
    # x mode x expiry, enforced server-side per request. Empty stream_types
    # = all streams (legacy grants); mode defaults to "act" only so legacy
    # rows keep their capability-derived behaviour -- new grants derive
    # mode from capabilities at issue time (see services/client_grants).
    stream_types: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    window_start: datetime | None = Field(default=None, nullable=True)
    window_end: datetime | None = Field(default=None, nullable=True)
    purpose: str | None = Field(default=None, max_length=200, nullable=True)
    mode: str = Field(default="act", max_length=20, nullable=False)
    tier: str = Field(default="foreground", max_length=20, nullable=False)
    max_response_chars: int | None = Field(default=None, nullable=True)
    # Subject walls (megaloop Y): empty subject_ids + not all-subjects =
    # owner self partition ONLY (legacy grants must not gain proxy
    # partitions retroactively). All-subjects is explicit + step-up.
    subject_ids: list[str] = Field(default_factory=list, sa_column=Column(JSONB, nullable=False))
    scope_all_subjects: bool = Field(default=False, nullable=False)
    is_active: bool = Field(default=True, nullable=False)
    expires_at: datetime | None = Field(default=None, nullable=True)
    revoked_at: datetime | None = Field(default=None, nullable=True)
    last_used_at: datetime | None = Field(default=None, nullable=True)
    use_count: int = Field(default=0, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
