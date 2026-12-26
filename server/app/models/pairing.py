"""QR pairing sessions (megaloop K, onboarding spec section 5).

A pairing session is a single-use, short-lived invitation created on an
existing signed-in surface. Only hashes of the pairing code, the 6-digit
fallback, and the claim token are stored; the QR payload carries no
credential and no long-lived token. The device API key is minted at
redemption time and shown exactly once, to the new device only.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, Index
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


PAIRING_STATES = ("pending", "claimed", "approved", "redeemed", "expired", "revoked")


class PairingSession(SQLModel, table=True):
    __tablename__ = "pairing_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','claimed','approved','redeemed','expired','revoked')",
            name="ck_pairing_sessions_status",
        ),
        Index("ix_pairing_sessions_owner_status", "owner_user_id", "status"),
        Index("ix_pairing_sessions_code_hash", "code_hash"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(foreign_key="users.id", nullable=False, index=True)
    # sha256 hex of the 128-bit pairing code and of the 6-digit fallback.
    code_hash: str = Field(nullable=False)
    short_code_hash: str = Field(nullable=False)
    # sha256 hex of the claim token handed to the new device at claim time.
    claim_token_hash: str | None = Field(default=None, index=True)
    status: str = Field(default="pending", nullable=False, index=True)
    origin: str = Field(nullable=False)
    # Proposed scope, in plain language, shown before approval (spec 5.4).
    device_kind: str = Field(default="phone", nullable=False)
    scope_copy: str = Field(nullable=False)
    # Filled in by the claiming device.
    device_name: str | None = None
    device_public_key: str | None = None
    # Short authentication string both surfaces display for comparison.
    sas: str | None = None
    attempts: int = Field(default=0, nullable=False)
    device_id: str | None = Field(default=None, foreign_key="devices.id")
    expires_at: datetime = Field(nullable=False)
    claimed_at: datetime | None = None
    approved_at: datetime | None = None
    redeemed_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)
