"""Subject partitions: whose life a record is about, distinct from the owner.

The account owner is the operator; a *subject* is the person a partition of
records is about (the owner themself, a baby, a parent, a client). Content
rows carry a nullable ``subject_id`` FK to this table:

- ``subject_id IS NULL`` = the owner's own (self) partition. Every legacy
  row predates subjects and was captured under the single-subject
  assumption, so NULL must keep meaning "self" -- never "everyone".
- ``subject_id = <proxy subject>`` = that subject's walled partition. It is
  visible only to grants/briefs explicitly scoped to that subject (or an
  explicit all-subjects grant), and only while consent stands.

Consent is recorded, not assumed: a non-self subject starts ``pending``
(no content may be assigned, no grant/brief issued) until consent is
recorded with a basis (``subject_direct`` / ``guardian`` / ``legal_proxy``
/ ``contract``). ``revoked`` and ``ended`` seal the partition: grants die,
new assignment stops, owner export (handover) and erase remain possible.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Subject(SQLModel, table=True):
    __tablename__ = "subjects"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "slug", name="uq_subject_owner_slug"),
        CheckConstraint(
            "kind IN ('self','household','proxy','client')",
            name="ck_subjects_kind",
        ),
        CheckConstraint(
            "consent_status IN ('pending','granted','revoked','ended')",
            name="ck_subjects_consent_status",
        ),
        CheckConstraint(
            "consent_basis IS NULL OR consent_basis IN "
            "('self','subject_direct','guardian','legal_proxy','contract')",
            name="ck_subjects_consent_basis",
        ),
        # At most one self partition per owner (partial unique index;
        # SQLite and Postgres both honour the WHERE clause).
        Index(
            "uq_subject_owner_self", "owner_user_id", unique=True,
            sqlite_where=text("kind = 'self'"),
            postgresql_where=text("kind = 'self'"),
        ),
        Index("ix_subjects_owner_consent", "owner_user_id", "consent_status"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_user_id: uuid.UUID = Field(
        foreign_key="users.id", ondelete="CASCADE", nullable=False, index=True)
    slug: str = Field(nullable=False, max_length=80, index=True)
    display_name: str = Field(nullable=False, max_length=200)
    kind: str = Field(default="proxy", nullable=False, index=True)
    consent_status: str = Field(default="pending", nullable=False, index=True)
    consent_basis: str | None = Field(default=None, max_length=40)
    # Free-text provenance of the consent record ("signed form 2026-12-01",
    # "verbal, witnessed"). Owner-visible only; never in grant responses.
    consent_note: str | None = Field(default=None, max_length=1000)
    consent_recorded_at: datetime | None = Field(default=None)
    ended_at: datetime | None = Field(default=None)
    end_reason: str | None = Field(default=None, max_length=500)
    created_at: datetime = Field(default_factory=_utcnow, nullable=False)
    updated_at: datetime = Field(default_factory=_utcnow, nullable=False)
