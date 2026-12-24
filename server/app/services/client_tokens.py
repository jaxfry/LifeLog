"""Scoped, revocable client tokens — the anti-lock-in mechanism.

A client (Solace, an agent, a future device) gets only the Life Areas and
data classes granted here. Revoking a token makes it a stranger again,
including for briefs compiled after revocation.
"""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.agent_first import AgentAuditEntry, ClientToken
from app.models.context import LifeArea

DATA_CLASSES = ("commitments", "events", "facts")


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def audit(
    session: AsyncSession, *, user_id: uuid.UUID, actor: str, action: str, detail: dict | None = None
) -> None:
    session.add(
        AgentAuditEntry(user_id=user_id, actor=actor, action=action, detail=detail or {})
    )


async def create_client_token(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    name: str,
    area_slugs: list[str],
    data_classes: list[str],
    expires_at: datetime | None = None,
) -> tuple[ClientToken, str]:
    unknown = set(data_classes) - set(DATA_CLASSES)
    if unknown:
        raise ValueError(f"unknown data classes: {sorted(unknown)}")
    # Only grant areas the user actually owns.
    owned = (
        await session.execute(
            select(LifeArea.slug).where(
                LifeArea.user_id == user_id, LifeArea.slug.in_(area_slugs or [""])
            )
        )
    ).scalars().all()
    granted = [slug for slug in area_slugs if slug in set(owned)]
    raw = "llc_" + secrets.token_urlsafe(32)
    token = ClientToken(
        user_id=user_id,
        name=name,
        token_hash=_hash(raw),
        area_slugs=granted,
        data_classes=list(data_classes),
        expires_at=expires_at,
    )
    session.add(token)
    await audit(
        session, user_id=user_id, actor="user", action="client_token.create",
        detail={"name": name, "area_slugs": granted, "data_classes": list(data_classes)},
    )
    await session.flush()
    return token, raw


async def authenticate_client_token(
    session: AsyncSession, raw: str | None, *, now: datetime | None = None
) -> ClientToken | None:
    if not raw:
        return None
    token = (
        await session.execute(
            select(ClientToken).where(ClientToken.token_hash == _hash(raw))
        )
    ).scalars().first()
    if token is None or not token.is_active:
        return None
    if token.expires_at is not None and token.expires_at <= (now or _utcnow()):
        return None
    token.last_used_at = now or _utcnow()
    session.add(token)
    return token


async def revoke_client_token(
    session: AsyncSession, *, user_id: uuid.UUID, token_id: uuid.UUID
) -> ClientToken | None:
    token = await session.get(ClientToken, token_id)
    if token is None or token.user_id != user_id:
        return None
    token.is_active = False
    token.revoked_at = _utcnow()
    session.add(token)
    await audit(
        session, user_id=user_id, actor="user", action="client_token.revoke",
        detail={"name": token.name, "token_id": str(token.id)},
    )
    await session.flush()
    return token


async def granted_area_ids(
    session: AsyncSession, token: ClientToken
) -> list[uuid.UUID]:
    if not token.area_slugs:
        return []
    rows = (
        await session.execute(
            select(LifeArea.id).where(
                LifeArea.user_id == token.user_id,
                LifeArea.slug.in_(token.area_slugs),
                LifeArea.is_active == True,  # noqa: E712
            )
        )
    ).scalars().all()
    return list(rows)
