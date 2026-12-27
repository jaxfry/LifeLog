import uuid
from datetime import UTC, datetime

from sqlalchemy import Column, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class User(SQLModel, table=True):
    __tablename__ = "users"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4, primary_key=True
    )
    username: str = Field(index=True, unique=True, nullable=False)
    hashed_password: str = Field(nullable=False)
    is_active: bool = Field(default=True)
    is_superuser: bool = Field(default=False)
    # Session revocation epoch (c8): access tokens carry this as ``tv``;
    # logout-all / password change / refresh-reuse bump it, killing every
    # outstanding access token immediately instead of at JWT expiry.
    token_version: int = Field(default=0, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class Device(SQLModel, table=True):
    __tablename__ = "devices"
    __table_args__ = (
        # At most one primary alert device per owner (c4): the partial
        # unique index makes concurrent primary elections fail loudly
        # instead of leaving two phones both believing they are primary.
        Index(
            "uq_devices_one_primary_alert_per_user", "user_id", unique=True,
            sqlite_where=text("is_primary_alert_device AND is_active"),
            postgresql_where=text("is_primary_alert_device AND is_active"),
        ),
    )

    id: str = Field(primary_key=True)
    user_id: uuid.UUID | None = Field(default=None, foreign_key="users.id", index=True)
    name: str | None = None
    device_type: str | None = None
    api_key_hash: str = Field(nullable=False)
    last_cursor: datetime | None = None
    is_active: bool = Field(default=True)
    # Alert routing (c4): only the primary registered phone receives
    # schedule alerts by default; a secondary phone must explicitly
    # opt in (alerts_opt_in) or be made primary. Two phones both
    # scheduling every alert was 52 duplicate fires in the c3 scale run.
    is_primary_alert_device: bool = Field(default=False, nullable=False)
    alerts_opt_in: bool = Field(default=False, nullable=False)
    # Device->extension binding (c8, finding 11): extension ids this
    # device key may claim on /ingest. Empty = unbound; the first ingest
    # binds that one extension (TOFU) unless the owner pre-binds via
    # register/PATCH. Migration 058 backfills from raw-log history.
    allowed_extension_ids: list[str] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False))
    # APNs push routing (CH2): token registered by the phone install,
    # its APNs environment (sandbox|production) and bundle id (topic).
    # Cleared on APNs 410/Unregistered. Never echoed back to clients.
    push_token: str | None = None
    push_environment: str | None = None
    push_bundle_id: str | None = None
    push_updated_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class RefreshToken(SQLModel, table=True):
    __tablename__ = "refresh_tokens"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    token_hash: str = Field(index=True, nullable=False)
    expires_at: datetime = Field(nullable=False)
    revoked: bool = Field(default=False)
    # Why: "rotated" (normal refresh) vs "revoked" (logout/password).
    # Only reuse of a rotated token is treated as theft; presenting a
    # logged-out token must not nuke the owner's other sessions.
    revoked_reason: str | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)


class RecoveryCode(SQLModel, table=True):
    """One-time account-recovery code (CX).

    LifeLog has no email provider, so there is no email password
    reset and none is faked. Instead signup (and step-up-gated
    regeneration) issues a batch of high-entropy codes shown to the
    owner exactly once; only the SHA-256 hash is stored, so a
    database leak does not hand out usable codes and the server
    cannot re-show them. Presenting username + an unused code sets
    a new password and burns that code (``used_at``); regenerating
    burns every still-unused code from earlier batches. Losing the
    password AND all codes means only the person who runs the
    server can help, out of band -- that boundary is stated in the
    UI, not papered over with a fake reset flow.
    """

    __tablename__ = "recovery_codes"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    code_hash: str = Field(index=True, unique=True, nullable=False)
    used_at: datetime | None = None
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
