import uuid
from datetime import UTC, datetime

from sqlalchemy import Index, text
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
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)


class RefreshToken(SQLModel, table=True):
    __tablename__ = "refresh_tokens"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    user_id: uuid.UUID = Field(foreign_key="users.id", index=True, nullable=False)
    token_hash: str = Field(index=True, nullable=False)
    expires_at: datetime = Field(nullable=False)
    revoked: bool = Field(default=False)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
