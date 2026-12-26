"""Scoped, revocable bearer grants for external AI agents and MCP clients."""

import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.security import hash_api_key
from app.models.auth import User
from app.models.client_grants import ClientAccessGrant
from app.models.context import LifeArea

VALID_CAPABILITIES: tuple[str, ...] = ("read", "capture", "propose")
# Hard lifetime cap: no never-expire grants, nothing beyond 90 days.
# A leaked grant token is a bearer credential to (part of) a life; the
# owner re-issues deliberately instead of a token living for years.
MAX_GRANT_LIFETIME_DAYS = 90
VALID_CLIENT_TYPES: tuple[str, ...] = ("mcp", "assistant", "device", "custom")
TOKEN_PREFIX = "llg_"


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def issue_grant(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    name: str,
    client_type: str = "mcp",
    scope_all_areas: bool = False,
    area_ids: list[uuid.UUID] | None = None,
    capabilities: list[str] | None = None,
    expires_in_days: int = 30,
) -> tuple[ClientAccessGrant, str]:
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 120:
        raise ValueError("Grant name must be between 1 and 120 characters.")
    if client_type not in VALID_CLIENT_TYPES:
        raise ValueError(f"client_type must be one of {VALID_CLIENT_TYPES}.")
    caps = list(dict.fromkeys(capabilities or ["read"]))
    if not caps or any(cap not in VALID_CAPABILITIES for cap in caps):
        raise ValueError(f"capabilities must be a non-empty subset of {VALID_CAPABILITIES}.")
    if not isinstance(expires_in_days, int) or isinstance(expires_in_days, bool) \
            or not (1 <= expires_in_days <= MAX_GRANT_LIFETIME_DAYS):
        raise ValueError(
            f"expires_in_days must be between 1 and {MAX_GRANT_LIFETIME_DAYS}; "
            "grants always expire.")

    normalized_area_ids: list[str] = []
    if not scope_all_areas:
        requested = list(dict.fromkeys(area_ids or []))
        if not requested:
            raise ValueError("Select at least one Life Area, or enable Whole Life access.")
        owned_areas = list(
            (
                await session.execute(
                    select(LifeArea.id).where(
                        LifeArea.user_id == owner_user_id,
                        LifeArea.is_active == True,
                        LifeArea.id.in_(requested),
                    )
                )
            ).scalars()
        )
        if len(owned_areas) != len(requested):
            raise ValueError("One or more selected Life Areas were not found or are inactive.")
        normalized_area_ids = [str(identifier) for identifier in requested]

    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    now = _utcnow()
    grant = ClientAccessGrant(
        owner_user_id=owner_user_id,
        name=clean_name,
        client_type=client_type,
        token_prefix=token[:12],
        token_hash=hash_api_key(token),
        scope_all_areas=scope_all_areas,
        area_ids=normalized_area_ids,
        capabilities=caps,
        is_active=True,
        expires_at=now + timedelta(days=expires_in_days),
        created_at=now,
    )
    session.add(grant)
    await session.commit()
    await session.refresh(grant)
    return grant, token


def grant_effective_expiry(grant: ClientAccessGrant) -> datetime:
    """When this grant stops working, legacy rows included.

    Grants issued before the lifetime cap (never-expire or multi-year)
    sunset at ``created_at + MAX_GRANT_LIFETIME_DAYS`` rather than
    living on under the old terms.
    """
    cap = grant.created_at + timedelta(days=MAX_GRANT_LIFETIME_DAYS)
    if grant.expires_at is None:
        return cap
    return min(grant.expires_at, cap)


def grant_is_expired(grant: ClientAccessGrant, *, now: datetime | None = None) -> bool:
    return grant_effective_expiry(grant) <= (now or _utcnow())


async def authenticate_grant(session: AsyncSession, token: str | None) -> ClientAccessGrant | None:
    if not token or not token.startswith(TOKEN_PREFIX):
        return None
    now = _utcnow()
    grant = await session.scalar(
        select(ClientAccessGrant)
        .join(User, User.id == ClientAccessGrant.owner_user_id)
        .where(
            ClientAccessGrant.token_hash == hash_api_key(token),
            ClientAccessGrant.is_active == True,
            ClientAccessGrant.revoked_at.is_(None),
            User.is_active == True,
        )
    )
    if grant is None:
        return None
    if grant_is_expired(grant, now=now):
        return None
    return grant


async def list_grants(session: AsyncSession, owner_user_id: uuid.UUID) -> list[ClientAccessGrant]:
    return list(
        (
            await session.execute(
                select(ClientAccessGrant)
                .where(ClientAccessGrant.owner_user_id == owner_user_id)
                .order_by(col(ClientAccessGrant.is_active).desc(), col(ClientAccessGrant.created_at).desc())
            )
        ).scalars()
    )


async def revoke_grant(
    session: AsyncSession, owner_user_id: uuid.UUID, grant_id: uuid.UUID
) -> ClientAccessGrant | None:
    grant = await session.scalar(
        select(ClientAccessGrant).where(
            ClientAccessGrant.id == grant_id,
            ClientAccessGrant.owner_user_id == owner_user_id,
        )
    )
    if grant is None:
        return None
    if grant.is_active or grant.revoked_at is None:
        grant.is_active = False
        grant.revoked_at = _utcnow()
        session.add(grant)
        # Staged proposals from this grant are invalidated, labelled with
        # provenance: the owner must not accept a revoked agent's work
        # blind, and it must never execute after revocation.
        from app.models.context import ReviewItem

        pending = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == owner_user_id,
            ReviewItem.kind == "proposed_action",
            ReviewItem.status == "pending",
        ))).scalars())
        for item in pending:
            payload = item.payload or {}
            if str(payload.get("grant_id") or "") != str(grant.id):
                continue
            item.status = "dismissed"
            item.decided_at = grant.revoked_at
            item.updated_at = grant.revoked_at
            item.payload = {**payload, "revoked_grant": {
                "grant_id": str(grant.id), "grant_name": grant.name,
                "revoked_at": grant.revoked_at.isoformat(),
            }}
            item.summary = (
                f"Suggested by {grant.name}, whose access was revoked. "
                "This proposal was invalidated and will not run.")
            session.add(item)
        await session.commit()
        await session.refresh(grant)
    return grant


async def record_grant_usage(session: AsyncSession, grant: ClientAccessGrant) -> None:
    grant.last_used_at = _utcnow()
    grant.use_count = int(grant.use_count or 0) + 1
    session.add(grant)
    await session.commit()


async def resolve_grant_areas(
    session: AsyncSession,
    grant: ClientAccessGrant,
    requested_area_id: uuid.UUID | None = None,
) -> tuple[list[uuid.UUID] | None, str | None]:
    """Return authorized area scope for a grant.

    - ``(None, None)`` means Whole Life (still enforcing private/excluded policies underneath).
    - ``([id1, ...], None)`` means restrict strictly to those active Life Area IDs.
    - ``(None, error_msg)`` means access denied.
    """
    if grant.scope_all_areas:
        if requested_area_id is None:
            return None, None
        area = await session.scalar(
            select(LifeArea.id).where(
                LifeArea.id == requested_area_id,
                LifeArea.user_id == grant.owner_user_id,
                LifeArea.is_active == True,
            )
        )
        if area is None:
            return None, "Requested Life Area was not found or is inactive."
        return [area], None

    configured = [uuid.UUID(str(value)) for value in (grant.area_ids or [])]
    if not configured:
        return None, "This grant has no authorized Life Areas."
    active_allowed = list(
        (
            await session.execute(
                select(LifeArea.id).where(
                    LifeArea.user_id == grant.owner_user_id,
                    LifeArea.is_active == True,
                    LifeArea.id.in_(configured),
                )
            )
        ).scalars()
    )
    if not active_allowed:
        return None, "No active authorized Life Areas remain for this grant."
    if requested_area_id is not None:
        if requested_area_id not in set(active_allowed):
            return None, "Requested Life Area is outside this token's grant."
        return [requested_area_id], None
    return active_allowed, None
