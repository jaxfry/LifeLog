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

# "ratify" (§6.4): a voice client may answer spoken proposals. Grantable
# separately; a clock grant is read+ratify, never capture by default.
VALID_CAPABILITIES: tuple[str, ...] = ("read", "capture", "propose", "ratify")
# Hard lifetime cap: no never-expire grants, nothing beyond 90 days.
# A leaked grant token is a bearer credential to (part of) a life; the
# owner re-issues deliberately instead of a token living for years.
MAX_GRANT_LIFETIME_DAYS = 90
VALID_CLIENT_TYPES: tuple[str, ...] = ("mcp", "assistant", "device", "custom")
# Finer grant algebra: areas x streams x window x purpose x mode x expiry.
VALID_STREAMS: tuple[str, ...] = (
    "brief", "captures", "commitments", "evidence", "timeline", "user_context",
    # Spoken-proposal stream (impl-c): a stream-restricted grant must name
    # it explicitly to reach the ratification transport.
    "proposals",
)
VALID_MODES: tuple[str, ...] = ("read", "propose", "act")
VALID_TIERS: tuple[str, ...] = ("foreground", "background")
# Mode is a ceiling over MCP capabilities, checked per request server-side:
# read = observe only; propose = + stage confirmable actions;
# act = + capture new notes. No MCP mode/tool ever ratifies, forgets,
# exports, revokes, or widens a grant -- those verbs are not model-callable.
# "ratify" (impl-c) is orthogonal to mode: an explicit, foreground-only,
# owner-issued capability usable only on the spoken-proposal transport
# (low-stakes reversible kinds, area-scoped), never via MCP. It is still
# subject to liveness, tier, stream, purpose, window, and area checks.
MODE_CAPABILITIES: dict[str, frozenset[str]] = {
    "read": frozenset({"read"}),
    "propose": frozenset({"read", "propose"}),
    "act": frozenset({"read", "propose", "capture"}),
}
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
    stream_types: list[str] | None = None,
    window_start: datetime | None = None,
    window_end: datetime | None = None,
    purpose: str | None = None,
    mode: str | None = None,
    tier: str = "foreground",
    max_response_chars: int | None = None,
    subject_ids: list[uuid.UUID] | None = None,
    scope_all_subjects: bool = False,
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
    streams = list(dict.fromkeys(stream_types or []))
    if any(stream not in VALID_STREAMS for stream in streams):
        raise ValueError(f"stream_types must be a subset of {VALID_STREAMS}.")
    if window_start is not None and window_end is not None and window_start >= window_end:
        raise ValueError("window_start must be before window_end.")
    clean_purpose = purpose.strip()[:200] if purpose and purpose.strip() else None
    if tier not in VALID_TIERS:
        raise ValueError(f"tier must be one of {VALID_TIERS}.")
    if max_response_chars is not None and not (400 <= max_response_chars <= 200_000):
        raise ValueError("max_response_chars must be between 400 and 200000, or null.")
    # Background tier is read-only in code (dots steal): it can never be
    # issued write capabilities, whatever the caller asks for.
    if tier == "background" and set(caps) != {"read"}:
        raise ValueError("Background-tier grants are read-only; capabilities must be ['read'].")
    if mode is None:
        mode = "act" if "capture" in caps else "propose" if "propose" in caps else "read"
    if mode not in VALID_MODES:
        raise ValueError(f"mode must be one of {VALID_MODES}.")
    # Mode ceilings MCP capabilities only; ratify is orthogonal (above)
    # but background tier already forbids it (caps must be exactly read).
    if not (set(caps) - {"ratify"}) <= MODE_CAPABILITIES[mode]:
        raise ValueError(f"capabilities {caps} exceed mode {mode!r} ceiling.")
    if tier == "background" and mode != "read":
        raise ValueError("Background-tier grants must use mode 'read'.")

    # Subject scope is a wall of its own: a grant scoped to one person
    # (or to all subjects) needs no Life Area. Requiring one was the
    # create-a-Life-Area trap — the owner had to invent taxonomy to
    # share a single partition (REAUDIT-c7 item 3).
    subject_scoped = bool(subject_ids) or scope_all_subjects
    normalized_area_ids: list[str] = []
    if not scope_all_areas:
        requested = list(dict.fromkeys(area_ids or []))
        if not requested and not subject_scoped:
            raise ValueError(
                "Choose a scope: just you, one person, part of your "
                "life, or everyone and everything.")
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

    from app.services.subjects import validate_subject_ids_for_grant

    normalized_subject_ids = await validate_subject_ids_for_grant(
        session, owner_user_id=owner_user_id, subject_ids=subject_ids,
        scope_all_subjects=scope_all_subjects)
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
        stream_types=streams,
        window_start=window_start,
        window_end=window_end,
        purpose=clean_purpose,
        mode=mode,
        tier=tier,
        max_response_chars=max_response_chars,
        subject_ids=normalized_subject_ids,
        scope_all_subjects=scope_all_subjects,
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
        if grant.subject_ids or grant.scope_all_subjects:
            # Person-scoped grant: no area lens, the subject wall is
            # the scope (enforced by resolve_grant_subjects callers).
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


def grant_is_live(grant: ClientAccessGrant, *, now: datetime | None = None) -> bool:
    """Live = active, unrevoked, unexpired. Checked on *every* request,
    not only at token-auth time, so revocation/expiry bite mid-session."""
    moment = now or _utcnow()
    return bool(
        grant.is_active
        and grant.revoked_at is None
        and not grant_is_expired(grant, now=moment)
    )


def authorize_grant_request(
    grant: ClientAccessGrant,
    *,
    capability: str,
    stream: str | None = None,
    purpose: str | None = None,
    now: datetime | None = None,
) -> str | None:
    """Per-request grant-broker check. Returns an error string or None.

    Enforces, server-side and in one place: liveness (revoke/expiry),
    capability, mode ceiling, background read-only tier, stream scope,
    and declared purpose. Area scope stays in resolve_grant_areas and
    the data window in clamp_to_grant_window; all are applied by the
    MCP layer before any tool body runs.
    """
    if not grant_is_live(grant, now=now):
        return "Grant is revoked or expired."
    if capability not in (grant.capabilities or []):
        return f"Grant does not include the {capability!r} capability."
    mode = grant.mode or "act"
    if capability != "ratify" and capability not in MODE_CAPABILITIES.get(mode, frozenset()):
        return f"Grant mode {mode!r} does not allow {capability!r}."
    if (grant.tier or "foreground") == "background" and capability != "read":
        return "Background-tier grants are read-only."
    streams = list(grant.stream_types or [])
    if stream is not None and streams and stream not in streams:
        return f"Stream {stream!r} is outside this grant's stream scope {streams}."
    if grant.purpose:
        declared = (purpose or "").strip()
        if declared != grant.purpose:
            return (
                "This grant is purpose-bound; declare purpose="
                f"{grant.purpose!r} exactly to use it."
            )
    return None


def clamp_to_grant_window(
    grant: ClientAccessGrant,
    start: datetime | None,
    end: datetime | None,
) -> tuple[datetime | None, datetime | None, str | None]:
    """Intersect a requested [start, end] with the grant data window.

    Returns (start, end, error). A request wholly outside the window is
    denied rather than silently widened or emptied."""
    lo, hi = grant.window_start, grant.window_end
    if lo is None and hi is None:
        return start, end, None
    new_start = max([d for d in (start, lo) if d is not None], default=None)
    new_end = min([d for d in (end, hi) if d is not None], default=None)
    if new_start is not None and new_end is not None and new_start >= new_end:
        return None, None, "Requested time window is outside this grant's data window."
    return new_start, new_end, None


def moment_in_grant_window(grant: ClientAccessGrant, moment: datetime | None) -> bool:
    if moment is None:
        return True
    if grant.window_start is not None and moment < grant.window_start:
        return False
    return not (grant.window_end is not None and moment >= grant.window_end)
