import re
import uuid
from datetime import UTC, datetime

from sqlalchemy import String, and_, cast, literal, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import select

from app.core.lifecycle_lock import lock_memory
from app.models.context import ContextLink, LifeArea, MemoryPolicy


def capture_processable(capture: object) -> bool:
    privacy = getattr(capture, "privacy", {}) or {}
    return not (getattr(capture, "status", None) == "cancelled" or privacy.get("excluded")
                or privacy.get("process") is False or privacy.get("visibility") == "private")


async def file_processable(session: AsyncSession, file_id: uuid.UUID) -> bool:
    from app.models.captures import Capture, CaptureArtifact
    from app.models.files import FileAttachment

    attachment = await session.get(FileAttachment, file_id)
    if attachment is None:
        return False
    await lock_memory(session, attachment.owner_user_id)
    captures = (await session.execute(select(Capture).join(CaptureArtifact).where(
        CaptureArtifact.file_id == file_id,
    ).execution_options(populate_existing=True))).scalars().all()
    return all(capture_processable(capture) for capture in captures) and (
        attachment.owner_user_id is None or await lineage_permits(
            session, attachment.owner_user_id, "file_attachment", file_id, None, processing=True,
        )
    )


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def disclosure_clause(
    owner: uuid.UUID, target_type: object, target_id: object, area: uuid.UUID | None,
) -> ColumnElement[bool]:
    """Filter policies and their descendants before ranking or aggregation."""
    from app.models.intelligence import MemoryDependency

    restricted = MemoryPolicy.visibility != "global" if area is None else or_(
        MemoryPolicy.visibility == "private",
        and_(MemoryPolicy.visibility == "selected_areas",
             ~cast(MemoryPolicy.allowed_area_ids, String).contains(f'"{area}"')),
    )
    blocked = select(MemoryPolicy.target_type.label("kind"), MemoryPolicy.target_id.label("identifier")).where(
        MemoryPolicy.user_id == owner, or_(restricted, MemoryPolicy.sensitivity == "excluded"),
    ).cte(recursive=True)
    blocked = blocked.union(select(MemoryDependency.target_type, MemoryDependency.target_id).join(
        blocked, and_(MemoryDependency.source_type == blocked.c.kind,
                      MemoryDependency.source_id == blocked.c.identifier),
    ).where(MemoryDependency.owner_user_id == owner))
    return ~target_id.in_(select(blocked.c.identifier).where(blocked.c.kind == target_type))


async def has_restrictions(session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None) -> bool:
    restriction = MemoryPolicy.visibility != "global" if area is None else or_(
        MemoryPolicy.visibility == "private", and_(MemoryPolicy.visibility == "selected_areas",
            ~cast(MemoryPolicy.allowed_area_ids, String).contains(f'"{area}"')),
    )
    return await session.scalar(select(MemoryPolicy.id).where(
        MemoryPolicy.user_id == owner, or_(restriction, MemoryPolicy.sensitivity == "excluded"),
    ).limit(1)) is not None


def normalize_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    if not slug or len(slug) > 80:
        raise ValueError("Life Area slug must contain letters or numbers and be at most 80 characters")
    return slug


async def get_owned_area(
    session: AsyncSession,
    area_id: uuid.UUID,
    user_id: uuid.UUID,
) -> LifeArea | None:
    area = await session.get(LifeArea, area_id)
    return area if area is not None and area.user_id == user_id else None


async def scoped_target_ids(
    session: AsyncSession,
    *,
    area_id: uuid.UUID | None,
    user_id: uuid.UUID,
    target_type: str,
) -> set[uuid.UUID]:
    """Current target ids linked to an owned area; empty set when unscoped."""
    if area_id is None:
        return set()
    rows = await session.execute(scoped_targets_query(area_id=area_id, user_id=user_id, target_type=target_type))
    return set(rows.scalars())


def scoped_targets_query(*, area_id: uuid.UUID, user_id: uuid.UUID, target_type: str) -> Select:
    """Keep lifetime scope/policy filtering in SQL instead of expanding every UUID into bind parameters."""
    restricted = select(MemoryPolicy.target_id).where(
        MemoryPolicy.user_id == user_id, MemoryPolicy.target_type == target_type,
        or_(MemoryPolicy.visibility == "private", MemoryPolicy.sensitivity == "excluded",
            and_(MemoryPolicy.visibility == "selected_areas",
                 ~cast(MemoryPolicy.allowed_area_ids, String).contains(f'"{area_id}"'))),
    )
    owned = select(LifeArea.id).where(LifeArea.id == area_id, LifeArea.user_id == user_id,
                                     LifeArea.is_active == True)
    return select(ContextLink.target_id).where(
        ContextLink.life_area_id == area_id, ContextLink.life_area_id.in_(owned),
        ContextLink.target_type == target_type,
        ContextLink.target_id.notin_(restricted),
    )


async def link_target(
    session: AsyncSession,
    area_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    *,
    role: str = "relevant",
    source: str = "user",
    confidence: float = 1.0,
    data: dict | None = None,
) -> ContextLink:
    existing = (
        await session.execute(
            select(ContextLink).where(
                ContextLink.life_area_id == area_id,
                ContextLink.target_type == target_type,
                ContextLink.target_id == target_id,
            )
        )
    ).scalars().first()
    link = existing or ContextLink(
        life_area_id=area_id,
        target_type=target_type,
        target_id=target_id,
    )
    link.role = role
    link.source = source
    link.confidence = confidence
    link.data = {**(link.data or {}), **(data or {})}
    session.add(link)
    await session.flush()
    return link


async def copy_context(
    session: AsyncSession,
    *,
    from_type: str,
    from_id: uuid.UUID,
    to_type: str,
    to_id: uuid.UUID,
    source: str = "propagated",
) -> int:
    from app.services.memory_dependencies import depend, source_owner

    await depend(session, await source_owner(session, from_type, from_id), from_type, from_id, to_type, to_id)
    links = (
        await session.execute(
            select(ContextLink).where(
                ContextLink.target_type == from_type,
                ContextLink.target_id == from_id,
            )
        )
    ).scalars().all()
    for link in links:
        await link_target(
            session,
            link.life_area_id,
            to_type,
            to_id,
            role=link.role,
            source=source,
            confidence=link.confidence,
            data={"propagated_from": f"{from_type}:{from_id}"},
        )
    return len(links)


async def set_policy(
    session: AsyncSession,
    user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    *,
    visibility: str,
    allowed_area_ids: list[uuid.UUID] | list[str] | None = None,
    sensitivity: str | None = None,
    reason: str | None = None,
) -> MemoryPolicy:
    await lock_memory(session, user_id)
    policy = (
        await session.execute(
            select(MemoryPolicy).where(
                MemoryPolicy.user_id == user_id,
                MemoryPolicy.target_type == target_type,
                MemoryPolicy.target_id == target_id,
            )
        )
    ).scalars().first()
    policy = policy or MemoryPolicy(user_id=user_id, target_type=target_type, target_id=target_id)
    policy.visibility = visibility
    policy.allowed_area_ids = [str(area_id) for area_id in (allowed_area_ids or [])]
    policy.sensitivity = sensitivity
    policy.reason = reason
    policy.updated_at = _now()
    session.add(policy)
    await session.flush()
    return policy


async def copy_policy(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    from_type: str,
    from_id: uuid.UUID,
    to_type: str,
    to_id: uuid.UUID,
) -> MemoryPolicy | None:
    from app.services.memory_dependencies import depend

    await depend(session, user_id, from_type, from_id, to_type, to_id)
    policy = (
        await session.execute(
            select(MemoryPolicy).where(
                MemoryPolicy.user_id == user_id,
                MemoryPolicy.target_type == from_type,
                MemoryPolicy.target_id == from_id,
            )
        )
    ).scalars().first()
    if policy is None:
        return None
    return await set_policy(
        session,
        user_id,
        to_type,
        to_id,
        visibility=policy.visibility,
        allowed_area_ids=policy.allowed_area_ids,
        sensitivity=policy.sensitivity,
        reason=policy.reason,
    )


async def copy_policies(
    session: AsyncSession,
    *,
    from_type: str,
    from_id: uuid.UUID,
    to_type: str,
    to_id: uuid.UUID,
) -> int:
    """Copy every owner's policy when a pipeline stage derives another memory."""
    policies = (
        await session.execute(
            select(MemoryPolicy).where(
                MemoryPolicy.target_type == from_type,
                MemoryPolicy.target_id == from_id,
            )
        )
    ).scalars().all()
    for policy in policies:
        from app.services.memory_dependencies import depend

        await depend(session, policy.user_id, from_type, from_id, to_type, to_id)
        await set_policy(
            session,
            policy.user_id,
            to_type,
            to_id,
            visibility=policy.visibility,
            allowed_area_ids=policy.allowed_area_ids,
            sensitivity=policy.sensitivity,
            reason=policy.reason,
        )
    return len(policies)


async def target_visible(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    area_id: uuid.UUID | None,
) -> bool:
    """Whole-life recall includes global records only; private means preservation only."""
    if not await lineage_permits(session, user_id, target_type, target_id, area_id):
        return False
    policy = (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == user_id, MemoryPolicy.target_type == target_type,
        MemoryPolicy.target_id == target_id,
    ))).scalar_one_or_none()
    if policy is not None and (policy.visibility == "private" or policy.sensitivity == "excluded"):
        return False
    if area_id is None:
        return policy is None or policy.visibility == "global"
    area = await get_owned_area(session, area_id, user_id)
    if area is None or not area.is_active:
        return False
    linked = (
        await session.execute(
            select(ContextLink.id).where(
                ContextLink.life_area_id == area_id,
                ContextLink.target_type == target_type,
                ContextLink.target_id == target_id,
            )
        )
    ).scalars().first()
    if linked is None:
        return False
    policy = (
        await session.execute(
            select(MemoryPolicy).where(
                MemoryPolicy.user_id == user_id,
                MemoryPolicy.target_type == target_type,
                MemoryPolicy.target_id == target_id,
            )
        )
    ).scalars().first()
    if policy is None or policy.visibility == "global":
        return True
    if policy.visibility == "private":
        return False
    return str(area_id) in policy.allowed_area_ids


async def lineage_permits(
    session: AsyncSession, owner: uuid.UUID, kind: str, identifier: uuid.UUID, area: uuid.UUID | None,
    *, processing: bool = False,
) -> bool:
    """Recheck current source policies, rather than trusting copied policy snapshots."""
    from sqlalchemy.orm import load_only

    from app.models.captures import Capture
    from app.models.ingest import Event
    from app.models.intelligence import MemoryDependency

    # Walk every upstream edge once in the database. UNION deduplicates shared
    # ancestors and cycles. Never cap a traversal that can uncover a restriction.
    upstream = select(
        literal(kind, type_=String()).label("kind"),
        literal(identifier, type_=MemoryDependency.source_id.type).label("identifier"),
    ).cte(recursive=True)
    upstream = upstream.union(select(MemoryDependency.source_type, MemoryDependency.source_id).join(
        upstream, and_(MemoryDependency.target_type == upstream.c.kind,
                       MemoryDependency.target_id == upstream.c.identifier),
    ).where(MemoryDependency.owner_user_id == owner))
    rows = await session.execute(
        select(upstream.c.kind, MemoryPolicy, Capture, Event.is_superseded).select_from(upstream)
        .outerjoin(MemoryPolicy, and_(MemoryPolicy.user_id == owner, MemoryPolicy.target_type == upstream.c.kind,
                                      MemoryPolicy.target_id == upstream.c.identifier))
        .outerjoin(Capture, and_(upstream.c.kind == "capture", Capture.id == upstream.c.identifier))
        .outerjoin(Event, and_(upstream.c.kind == "event", Event.id == upstream.c.identifier))
        .where(or_(MemoryPolicy.id.is_not(None), upstream.c.kind == "capture", Event.is_superseded == True))
        .options(load_only(Capture.user_id, Capture.privacy, Capture.status))
    )
    for target_type, policy, capture, superseded in rows:
        if target_type == "capture" and (
            capture is None or capture.user_id != owner or not capture_processable(capture)
        ):
            return False
        if superseded:
            return False
        if policy is not None:
            if policy.visibility == "private" or policy.sensitivity == "excluded":
                return False
            if not processing and policy.visibility == "selected_areas" and (
                area is None or str(area) not in policy.allowed_area_ids
            ):
                return False
    return True


async def recognize_areas(
    session: AsyncSession,
    user_id: uuid.UUID,
    text: str,
) -> list[tuple[LifeArea, float]]:
    normalized = text.casefold()
    areas = (
        await session.execute(
            select(LifeArea).where(LifeArea.user_id == user_id, LifeArea.is_active == True)
        )
    ).scalars().all()
    matches = []
    for area in areas:
        hints = [area.name, area.slug, *(area.definition.get("recognition_hints") or [])]
        if any(str(hint).casefold() in normalized for hint in hints if str(hint).strip()):
            matches.append((area, 0.9))
    return matches
