import uuid
from datetime import UTC, datetime

from sqlalchemy import String, and_, cast, literal, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import select

from app.core.lifecycle_lock import lock_memory
from app.models.context import ContextLink, LifeArea, MemoryPolicy
from app.services.textnorm import slugify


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
    *, include_selected_areas: bool = False,
) -> ColumnElement[bool]:
    """Filter policies and their descendants before ranking or aggregation.

    ``include_selected_areas`` is whole-life scope: the owner's own
    explicit search and a ``scope_all_areas`` grant both mean *all* Life
    Areas, so selected-area records are included while private and
    excluded records stay hidden everywhere. Area-scoped callers must
    never pass it; they stay restricted to their listed areas.
    """
    from app.models.intelligence import MemoryDependency

    if area is None and include_selected_areas:
        restricted = MemoryPolicy.visibility == "private"
    else:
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


def scope_coverage(area_ids: list[uuid.UUID] | None) -> dict:
    """Explicit scope signal for agent-facing results.

    Whole life (``area_ids=None`` from an owner surface or a
    ``scope_all_areas`` grant) covers global records plus records scoped
    to any selected Life Area; private/excluded never surface. An
    area-scoped grant covers only its listed areas (plus global records
    linked into them). Results carry this so a missing scoped obligation
    is never a silent ambiguity about what the scope meant.
    """
    if area_ids is not None and not area_ids:
        return {
            "scope": "global_only",
            "area_ids": [],
            "includes_global": True,
            "includes_selected_areas": False,
            "excludes": ["private", "excluded", "selected_areas"],
        }
    if area_ids is None:
        return {
            "scope": "whole_life",
            "area_ids": None,
            "includes_global": True,
            "includes_selected_areas": True,
            "excludes": ["private", "excluded"],
        }
    return {
        "scope": "life_areas",
        "area_ids": [str(area_id) for area_id in area_ids],
        "includes_global": "linked_to_listed_areas_only",
        "includes_selected_areas": "listed_areas_only",
        "excludes": ["private", "excluded", "other_life_areas"],
    }


async def has_restrictions(
    session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None,
    *, include_selected_areas: bool = False,
) -> bool:
    """Whether any policy could block in this scope (disclosure CTE gate).

    Whole life with ``include_selected_areas``: selected-area policies do
    not restrict, only private/excluded do — matching disclosure_clause.
    """
    if area is None and include_selected_areas:
        restriction = MemoryPolicy.visibility == "private"
    else:
        restriction = MemoryPolicy.visibility != "global" if area is None else or_(
            MemoryPolicy.visibility == "private",
            and_(MemoryPolicy.visibility == "selected_areas",
                 ~cast(MemoryPolicy.allowed_area_ids, String).contains(f'"{area}"')),
        )
    return await session.scalar(select(MemoryPolicy.id).where(
        MemoryPolicy.user_id == owner, or_(restriction, MemoryPolicy.sensitivity == "excluded"),
    ).limit(1)) is not None


def normalize_slug(value: str) -> str:
    slug = slugify(value)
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


# ---------------------------------------------------------------------------
# Target ownership (finding 6): a ContextLink/MemoryPolicy target is a
# (type, id) pair with no FK, so nothing stopped pointing one owner's
# area/policy at another owner's record. Read paths owner-filter, but
# the write itself is a loaded footgun (scope propagation, rescope).
# ``resolve_target_owner`` maps every linkable kind to its row's owner;
# kinds with no owner column resolve through their parent row.
_TARGET_MODELS: dict[str, tuple[str, str]] | None = None


def _target_models() -> dict[str, tuple[str, str]]:
    global _TARGET_MODELS
    if _TARGET_MODELS is None:
        _TARGET_MODELS = {
            "capture": ("app.models.captures", "Capture"),
            "event": ("app.models.ingest", "Event"),
            "raw_log": ("app.models.ingest", "RawLog"),
            "file_attachment": ("app.models.files", "FileAttachment"),
            "commitment": ("app.models.files", "Commitment"),
            "notification": ("app.models.files", "Notification"),
            "plan_block": ("app.models.files", "PlanBlock"),
            "evidence_document": ("app.models.evidence", "EvidenceDocument"),
            "memory_claim": ("app.models.claims", "MemoryClaim"),
            "entity": ("app.models.kernel", "Entity"),
            "relation": ("app.models.kernel", "Relation"),
            "measurement": ("app.models.kernel", "Measurement"),
            "source_connection": ("app.models.sources", "SourceConnection"),
            "life_area": ("app.models.context", "LifeArea"),
            "review_item": ("app.models.context", "ReviewItem"),
            "memory_reading": ("app.models.intelligence", "MemoryReading"),
            "memory_summary": ("app.models.intelligence", "MemorySummary"),
            "dirty_scope": ("app.models.intelligence", "DirtyScope"),
            "daily_summary": ("app.models.processing", "DailySummary"),
            "timeline": ("app.models.processing", "TimelineEntry"),
            "timeline_entry": ("app.models.processing", "TimelineEntry"),
            "session": ("app.models.processing", "Session"),
            "conversation": ("app.models.assistant_context", "Conversation"),
            "user_context": ("app.models.assistant_context", "UserContext"),
            "open_loop": ("app.models.open_loops", "OpenLoop"),
            "inferred_structure": ("app.models.inference", "InferredStructure"),
            "search_document": ("app.models.retrieval", "SearchDocument"),
            "academic_term": ("app.models.school", "AcademicTerm"),
            "course_section": ("app.models.school", "CourseSection"),
            "class_meeting": ("app.models.school", "ClassMeeting"),
            "course_meeting": ("app.models.school", "CourseMeetingPattern"),
            "academic_work": ("app.models.school", "AcademicWork"),
            "learning_objective": ("app.models.school", "LearningObjective"),
        }
    return _TARGET_MODELS


# Kinds owned through a parent row: kind -> (module, class, parent kind, fk attr)
_TARGET_PARENTS = {
    "evidence_span": ("app.models.evidence", "EvidenceSpan", "evidence_document", "document_id"),
    "content_chunk": ("app.models.files", "ContentChunk", "file_attachment", "file_id"),
    "artifact_chunk": ("app.models.files", "ContentChunk", "file_attachment", "file_id"),
    "conversation_turn": ("app.models.assistant_context", "ConversationTurn", "conversation", "conversation_id"),
}


async def resolve_target_owner(
    session: AsyncSession, target_type: str, target_id: uuid.UUID,
) -> tuple[bool, uuid.UUID | None]:
    """(known_kind, owner) for a link/policy target.

    ``known_kind`` is False for kinds with no ownership mapping;
    ``owner`` is None when the row does not exist or is unowned
    (legacy NULL owner). Callers at the API boundary must require
    known + owner == caller; internal pipeline callers use
    :func:`_assert_not_foreign` so synthetic/pre-created targets of
    unmapped kinds keep working while proven cross-owner writes fail.
    """
    import importlib

    parent = _TARGET_PARENTS.get(target_type)
    if parent is not None:
        module_name, class_name, parent_kind, fk_attr = parent
        model = getattr(importlib.import_module(module_name), class_name)
        row = await session.get(model, target_id)
        if row is None:
            return True, None
        return await resolve_target_owner(session, parent_kind, getattr(row, fk_attr))
    spec = _target_models().get(target_type)
    if spec is None:
        return False, None
    model = getattr(importlib.import_module(spec[0]), spec[1])
    row = await session.get(model, target_id)
    if row is None:
        return True, None
    return True, getattr(row, "owner_user_id", None) or getattr(row, "user_id", None)


async def target_owned_by(
    session: AsyncSession, user_id: uuid.UUID, target_type: str, target_id: uuid.UUID,
) -> bool:
    """Strict API-boundary check: known kind, existing row, this owner."""
    known, owner = await resolve_target_owner(session, target_type, target_id)
    return known and owner == user_id


async def _assert_not_foreign(
    session: AsyncSession, user_id: uuid.UUID, target_type: str, target_id: uuid.UUID,
) -> None:
    known, owner = await resolve_target_owner(session, target_type, target_id)
    if known and owner is not None and owner != user_id:
        raise ValueError(
            f"Refusing cross-owner {target_type} target: it belongs to another user"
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
    area = await session.get(LifeArea, area_id)
    if area is not None:
        await _assert_not_foreign(session, area.user_id, target_type, target_id)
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
    await _assert_not_foreign(session, user_id, target_type, target_id)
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
    include_selected_areas: bool = False,
) -> bool:
    """Visibility in one area, or whole life when ``area_id`` is None.

    Whole life without ``include_selected_areas`` is global records only
    (the reader/processing scope). Whole life *with* it — owner surfaces
    and ``scope_all_areas`` grants — also includes selected-area records.
    Private means preservation only in every scope.
    """
    if not await lineage_permits(
            session, user_id, target_type, target_id, area_id,
            include_selected_areas=include_selected_areas):
        return False
    policy = (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == user_id, MemoryPolicy.target_type == target_type,
        MemoryPolicy.target_id == target_id,
    ))).scalar_one_or_none()
    if policy is not None and (policy.visibility == "private" or policy.sensitivity == "excluded"):
        return False
    if area_id is None:
        if include_selected_areas:
            return policy is None or policy.visibility in {"global", "selected_areas"}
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


async def _lineage_blockers(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    roots: list[tuple[str, uuid.UUID]],
) -> tuple[set, dict, dict, dict]:
    """Upstream closure + blockers: (blocked_all, selected_allowed, policies, node_roots).

    Column-only selects throughout: this runs over every candidate in
    brief/search/chat recall, and full ORM rows (capture text, policy
    reasons, dependency payloads) were its dominant cost, ahead of the
    queries themselves.
    """
    from types import SimpleNamespace

    from app.models.captures import Capture
    from app.models.ingest import Event
    from app.models.intelligence import MemoryDependency

    # Upstream closure: node -> roots that (transitively) derive from it.
    node_roots: dict[tuple[str, uuid.UUID], set[tuple[str, uuid.UUID]]] = {
        root: {root} for root in roots
    }
    frontier: dict[tuple[str, uuid.UUID], set[tuple[str, uuid.UUID]]] = {
        root: {root} for root in roots
    }
    while frontier:
        # Group by kind so each query hits the (owner, target_type,
        # target_id) index; ungrouped target_id IN (...) scans every owner
        # edge per level (megaloop impl-x).
        by_kind: dict[str, list[uuid.UUID]] = {}
        for kind, identifier in frontier:
            by_kind.setdefault(kind, []).append(identifier)
        edges = []
        for kind, identifiers in by_kind.items():
            for start in range(0, len(identifiers), 400):
                chunk = identifiers[start:start + 400]
                edges.extend((await session.execute(select(
                    MemoryDependency.source_type, MemoryDependency.source_id,
                    MemoryDependency.target_type, MemoryDependency.target_id,
                ).where(
                    MemoryDependency.owner_user_id == user_id,
                    MemoryDependency.target_type == kind,
                    MemoryDependency.target_id.in_(chunk),
                ))).all())
        next_frontier: dict[tuple[str, uuid.UUID], set[tuple[str, uuid.UUID]]] = {}
        for source_type, source_id, target_type, target_id in edges:
            target = (target_type, target_id)
            if target not in frontier:
                continue
            source = (source_type, source_id)
            delta = frontier[target] - node_roots.get(source, set())
            if not delta:
                continue
            node_roots.setdefault(source, set()).update(delta)
            next_frontier.setdefault(source, set()).update(delta)
        frontier = next_frontier

    nodes = list(node_roots)
    node_ids = [identifier for _kind, identifier in nodes]
    policies: dict[tuple[str, uuid.UUID], SimpleNamespace] = {}
    for start in range(0, len(node_ids), 400):
        chunk = node_ids[start:start + 400]
        for target_type, target_id, visibility, sensitivity, allowed in (
            await session.execute(select(
                MemoryPolicy.target_type, MemoryPolicy.target_id,
                MemoryPolicy.visibility, MemoryPolicy.sensitivity,
                MemoryPolicy.allowed_area_ids,
            ).where(
                MemoryPolicy.user_id == user_id, MemoryPolicy.target_id.in_(chunk),
            ))
        ).all():
            if (target_type, target_id) in node_roots:
                policies[(target_type, target_id)] = SimpleNamespace(
                    visibility=visibility, sensitivity=sensitivity,
                    allowed_area_ids=allowed,
                )
    captures: dict[uuid.UUID, SimpleNamespace] = {}
    capture_ids = [i for kind, i in nodes if kind == "capture"]
    for start in range(0, len(capture_ids), 400):
        chunk = capture_ids[start:start + 400]
        for capture_id, capture_user, privacy, status in (
            await session.execute(select(
                Capture.id, Capture.user_id, Capture.privacy, Capture.status,
            ).where(Capture.id.in_(chunk)))
        ).all():
            captures[capture_id] = SimpleNamespace(
                user_id=capture_user, privacy=privacy, status=status,
            )
    superseded_events: set[uuid.UUID] = set()
    event_ids = [i for kind, i in nodes if kind == "event"]
    for start in range(0, len(event_ids), 400):
        chunk = event_ids[start:start + 400]
        superseded_events.update((await session.execute(select(Event.id).where(
            Event.id.in_(chunk), Event.is_superseded == True,
        ))).scalars())

    blocked_all: set[tuple[str, uuid.UUID]] = set()
    # root -> intersection of selected_areas allowances upstream (incl. self)
    selected_allowed: dict[tuple[str, uuid.UUID], set[str]] = {}
    for node, affected in node_roots.items():
        kind, identifier = node
        if kind == "capture":
            capture = captures.get(identifier)
            if capture is None or capture.user_id != user_id or not capture_processable(capture):
                blocked_all.update(affected)
                continue
        if kind == "event" and identifier in superseded_events:
            blocked_all.update(affected)
            continue
        policy = policies.get(node)
        if policy is None:
            continue
        if policy.visibility == "private" or policy.sensitivity == "excluded":
            blocked_all.update(affected)
        elif policy.visibility == "selected_areas":
            allowed = {str(area) for area in policy.allowed_area_ids or []}
            for root in affected:
                prior = selected_allowed.get(root)
                selected_allowed[root] = allowed if prior is None else prior & allowed

    return blocked_all, selected_allowed, policies, node_roots


async def visible_targets(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    targets: list[tuple[str, uuid.UUID]],
    area_ids: list[uuid.UUID] | None,
    include_selected_areas: bool = False,
) -> set[tuple[str, uuid.UUID]]:
    """Bulk ``target_visible``: targets visible in whole life or any listed area.

    Same semantics as calling ``target_visible`` per target/area (lineage
    policies, capture processability, superseded events, area links), but
    the upstream closure is walked level by level with batched queries
    instead of a recursive CTE plus policy lookups per item. The brief
    compiles over every open commitment/capture, so per-item visibility
    was its dominant cost. Never caps the traversal: a restriction found
    at any depth still blocks.
    """
    roots = list(dict.fromkeys(targets))
    if not roots:
        return set()
    blockers = await _lineage_blockers(session, user_id=user_id, roots=roots)
    return await _visible_from_blockers(
        session, user_id=user_id, roots=roots, blockers=blockers,
        area_ids=area_ids, include_selected_areas=include_selected_areas,
    )


async def _visible_from_blockers(
    session: AsyncSession, *, user_id: uuid.UUID,
    roots: list[tuple[str, uuid.UUID]], blockers: tuple,
    area_ids: list[uuid.UUID] | None, include_selected_areas: bool = False,
) -> set[tuple[str, uuid.UUID]]:
    blocked_all, selected_allowed, policies, node_roots = blockers
    if area_ids is None:
        if include_selected_areas:
            # Whole life (owner surface or scope_all_areas grant):
            # selected-area records are included; private/excluded
            # lineage (blocked_all) is not.
            return {
                root for root in roots
                if root not in blocked_all
                and (policies.get(root) is None
                     or policies[root].visibility in {"global", "selected_areas"})
            }
        return {
            root for root in roots
            if root not in blocked_all and root not in selected_allowed
            and (policies.get(root) is None or policies[root].visibility == "global")
        }

    active_areas = set((await session.execute(select(LifeArea.id).where(
        LifeArea.id.in_(area_ids), LifeArea.user_id == user_id,
        LifeArea.is_active == True,
    ))).scalars()) if area_ids else set()
    linked: dict[tuple[str, uuid.UUID], set[uuid.UUID]] = {}
    root_ids = [identifier for _kind, identifier in roots]
    for start in range(0, len(root_ids), 400):
        chunk = root_ids[start:start + 400]
        for link_type, link_target, link_area in (await session.execute(select(
            ContextLink.target_type, ContextLink.target_id, ContextLink.life_area_id,
        ).where(
            ContextLink.life_area_id.in_(list(active_areas)),
            ContextLink.target_id.in_(chunk),
        ))).all():
            if (link_type, link_target) in node_roots:
                linked.setdefault((link_type, link_target), set()).add(link_area)

    visible: set[tuple[str, uuid.UUID]] = set()
    for root in roots:
        if root in blocked_all:
            continue
        policy = policies.get(root)
        if policy is not None and (
            policy.visibility == "private" or policy.sensitivity == "excluded"
        ):
            continue
        for area_id in linked.get(root, set()) & active_areas:
            if policy is not None and policy.visibility == "selected_areas" and (
                str(area_id) not in {str(a) for a in policy.allowed_area_ids or []}
            ):
                continue
            allowed = selected_allowed.get(root)
            if allowed is not None and str(area_id) not in allowed:
                continue
            visible.add(root)
            break
    return visible


async def blocked_targets(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    targets: list[tuple[str, uuid.UUID]],
    area_ids: list[uuid.UUID] | None,
    include_selected_areas: bool = False,
) -> set[tuple[str, uuid.UUID]]:
    """Targets affirmatively restricted away from this scope.

    Distinct from merely unlinked: a private/excluded/selected-elsewhere
    lineage blocks, while absence of an area link does not. Callers that
    have independent scope evidence (e.g. an Inbox item tagged with the
    area) use this to ensure the tag never overrides a restriction.
    """
    roots = list(dict.fromkeys(targets))
    if not roots:
        return set()
    blockers = await _lineage_blockers(session, user_id=user_id, roots=roots)
    return _blocked_from_blockers(
        blockers, area_ids=area_ids,
        include_selected_areas=include_selected_areas)


def _blocked_from_blockers(
    blockers: tuple, *, area_ids: list[uuid.UUID] | None,
    include_selected_areas: bool = False,
) -> set[tuple[str, uuid.UUID]]:
    blocked_all, selected_allowed, _policies, _nodes = blockers
    blocked = set(blocked_all)
    for root, allowed in selected_allowed.items():
        if area_ids is None and include_selected_areas:
            continue  # whole life covers every selected area
        if area_ids is None or not ({str(a) for a in area_ids} & allowed):
            blocked.add(root)
    return blocked


async def visible_and_blocked_targets(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    targets: list[tuple[str, uuid.UUID]],
    area_ids: list[uuid.UUID] | None,
    include_selected_areas: bool = False,
) -> tuple[set[tuple[str, uuid.UUID]], set[tuple[str, uuid.UUID]]]:
    """``visible_targets`` + ``blocked_targets`` over one lineage walk.

    The brief needs both verdicts for the same Inbox anchors; walking the
    upstream closure twice was pure duplicate cost.
    """
    roots = list(dict.fromkeys(targets))
    if not roots:
        return set(), set()
    blockers = await _lineage_blockers(session, user_id=user_id, roots=roots)
    visible = await _visible_from_blockers(
        session, user_id=user_id, roots=roots, blockers=blockers, area_ids=area_ids,
        include_selected_areas=include_selected_areas,
    )
    return visible, _blocked_from_blockers(
        blockers, area_ids=area_ids,
        include_selected_areas=include_selected_areas)


async def lineage_permits(
    session: AsyncSession, owner: uuid.UUID, kind: str, identifier: uuid.UUID, area: uuid.UUID | None,
    *, processing: bool = False, include_selected_areas: bool = False,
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
            if not processing and policy.visibility == "selected_areas" and not (
                area is None and include_selected_areas
            ) and (
                area is None or str(area) not in policy.allowed_area_ids
            ):
                return False
    return True


# --- Bulk lineage verdicts (megaloop impl-x perf) ---------------------------
# lineage_permits walks the full upstream closure per target. Known-context
# edges make every reading derive (transitively) from ~all prior readings,
# so per-target walks are O(history) each and a drain of N scope jobs is
# O(N^2). The verdict only depends on whether a *blocking* node is upstream:
# private/excluded policy, selected_areas policy not allowing the area,
# missing/other-owner/unprocessable capture, superseded event. Equivalently,
# a target is blocked iff it is a descendant (incl. itself) of a blocking
# seed. Seed enumeration is restriction-sized (indexed), and the descendant
# walk touches only the restricted subgraph -- with no restrictions it is
# O(1) per job regardless of history. Semantics are identical to
# lineage_permits per target/area; tests pin equivalence incl. cycles,
# missing captures, other-owner captures, superseded events, and
# selected-area intersections. Never cap the walk: a restriction at any
# depth still blocks.

_LINEAGE_SEED_CACHE: dict[uuid.UUID, tuple[int | None, frozenset, dict]] = {}
_LINEAGE_CACHE_DISABLED = False


async def _lineage_epoch(session: AsyncSession, owner: uuid.UUID) -> int | None:
    """Restriction epoch for seed caching (Postgres + migration 056 only).

    Triggers bump the epoch on any mutation that can change the seed set.
    No row means no such mutation since the migration, so seeds are stable.
    Returns None for "no row"; raises if the table is absent (caller then
    disables caching for the process and computes seeds directly).
    """
    from sqlalchemy import text

    return await session.scalar(
        text("SELECT epoch FROM lineage_epochs WHERE owner_user_id = :owner"),
        {"owner": str(owner)},
    )


async def _lineage_seeds(
    session: AsyncSession, owner: uuid.UUID,
) -> tuple[set[tuple[str, uuid.UUID]], dict[tuple[str, uuid.UUID], set[str]]]:
    """(blocked seeds, selected_areas seeds -> allowed area id strings)."""
    from types import SimpleNamespace

    from app.models.captures import Capture
    from app.models.ingest import Event
    from app.models.intelligence import MemoryDependency

    blocked: set[tuple[str, uuid.UUID]] = set()
    selected: dict[tuple[str, uuid.UUID], set[str]] = {}
    for target_type, target_id, visibility, sensitivity, allowed in (
        await session.execute(select(
            MemoryPolicy.target_type, MemoryPolicy.target_id,
            MemoryPolicy.visibility, MemoryPolicy.sensitivity,
            MemoryPolicy.allowed_area_ids,
        ).where(
            MemoryPolicy.user_id == owner,
            or_(MemoryPolicy.visibility.in_(["private", "selected_areas"]),
                MemoryPolicy.sensitivity == "excluded"),
        ))
    ).all():
        if visibility == "private" or sensitivity == "excluded":
            blocked.add((target_type, target_id))
        else:
            selected[(target_type, target_id)] = {str(area) for area in allowed or []}

    dialect = session.bind.dialect.name if session.bind is not None else ""
    if dialect == "postgresql":
        # Exact capture_processable negation in SQL (JSONB truthiness for
        # privacy.excluded matches Python: bool/number/string/array/object).
        from sqlalchemy import text

        bad_captures = (await session.execute(
            select(Capture.id).where(
                Capture.user_id == owner,
                or_(
                    Capture.status == "cancelled",
                    text(
                        "(CASE jsonb_typeof(captures.privacy -> 'excluded') "
                        "WHEN 'boolean' THEN (captures.privacy ->> 'excluded')::boolean "
                        "WHEN 'number' THEN (captures.privacy ->> 'excluded')::numeric <> 0 "
                        "WHEN 'string' THEN captures.privacy ->> 'excluded' <> '' "
                        "WHEN 'array' THEN jsonb_array_length(captures.privacy -> 'excluded') > 0 "
                        "WHEN 'object' THEN captures.privacy -> 'excluded' <> '{}'::jsonb "
                        "ELSE false END)"
                    ),
                    text("captures.privacy ->> 'process' = 'false'"),
                    text("captures.privacy ->> 'visibility' = 'private'"),
                ),
            )
        )).scalars().all()
        blocked.update(("capture", capture_id) for capture_id in bad_captures)
    else:
        # Superset by key presence, exact verdict in Python (test dialect).
        for capture_id, privacy, status in (
            await session.execute(select(Capture.id, Capture.privacy, Capture.status).where(
                Capture.user_id == owner,
                or_(
                    Capture.status == "cancelled",
                    cast(Capture.privacy, String).contains('"excluded"'),
                    cast(Capture.privacy, String).contains('"process"'),
                    cast(Capture.privacy, String).contains('"visibility"'),
                ),
            ))
        ).all():
            if not capture_processable(SimpleNamespace(privacy=privacy, status=status)):
                blocked.add(("capture", capture_id))

    # Capture ancestors with no owned row (erased / other-owner edge): every
    # non-root ancestor is a dependency source, so anti-join sources.
    owned_capture = select(Capture.id).where(
        Capture.id == MemoryDependency.source_id, Capture.user_id == owner,
    ).exists()
    blocked.update(
        ("capture", source_id)
        for source_id in (await session.execute(
            select(MemoryDependency.source_id).distinct().where(
                MemoryDependency.owner_user_id == owner,
                MemoryDependency.source_type == "capture",
                ~owned_capture,
            )
        )).scalars()
    )
    # Superseded event ancestors (any event owner, matching lineage_permits).
    blocked.update(
        ("event", source_id)
        for source_id in (await session.execute(
            select(MemoryDependency.source_id).distinct()
            .join(Event, Event.id == MemoryDependency.source_id)
            .where(
                MemoryDependency.owner_user_id == owner,
                MemoryDependency.source_type == "event",
                Event.is_superseded == True,
            )
        )).scalars()
    )
    return blocked, selected


async def _lineage_seeds_cached(
    session: AsyncSession, owner: uuid.UUID,
) -> tuple[set[tuple[str, uuid.UUID]], dict[tuple[str, uuid.UUID], set[str]]]:
    global _LINEAGE_CACHE_DISABLED
    dialect = session.bind.dialect.name if session.bind is not None else ""
    if _LINEAGE_CACHE_DISABLED or dialect != "postgresql":
        return await _lineage_seeds(session, owner)
    try:
        async with session.begin_nested():
            epoch = await _lineage_epoch(session, owner)
    except Exception:
        _LINEAGE_CACHE_DISABLED = True  # migration 056 not applied; stay exact
        return await _lineage_seeds(session, owner)
    hit = _LINEAGE_SEED_CACHE.get(owner)
    if hit is not None and hit[0] == epoch:
        return set(hit[1]), {node: set(allowed) for node, allowed in hit[2].items()}
    blocked, selected = await _lineage_seeds(session, owner)
    try:
        async with session.begin_nested():
            epoch_after = await _lineage_epoch(session, owner)
    except Exception:
        epoch_after = object()  # never cache on doubt
    if epoch_after == epoch:
        if len(_LINEAGE_SEED_CACHE) > 64:
            _LINEAGE_SEED_CACHE.clear()
        _LINEAGE_SEED_CACHE[owner] = (
            epoch, frozenset(blocked),
            {node: frozenset(allowed) for node, allowed in selected.items()},
        )
    return blocked, selected


async def lineage_permits_many(
    session: AsyncSession,
    owner: uuid.UUID,
    targets: list[tuple[str, uuid.UUID]],
    *,
    areas: list[uuid.UUID | None],
    processing: bool = False,
    include_selected_areas: bool = False,
) -> dict[tuple[str, uuid.UUID], bool]:
    """Bulk ``lineage_permits``: target permits if any listed area permits.

    Same verdicts as calling ``lineage_permits`` per target/area, at
    restriction-subgraph cost instead of per-target upstream-closure cost.
    """
    from app.models.captures import Capture
    from app.models.ingest import Event
    from app.models.intelligence import MemoryDependency

    roots = list(dict.fromkeys(targets))
    if not roots:
        return {}
    if not areas:
        return {root: False for root in roots}  # any() over no areas
    selected_relevant = not processing and not (
        include_selected_areas and None in areas
    )

    blocked_seeds, selected_seeds = await _lineage_seeds_cached(session, owner)
    # Roots are not dependency sources of themselves: check capture/event
    # roots explicitly (missing/other-owner/unprocessable/superseded).
    capture_roots = [identifier for kind, identifier in roots if kind == "capture"]
    if capture_roots:
        found = {
            capture_id: (user_id, privacy, status)
            for capture_id, user_id, privacy, status in (await session.execute(
                select(Capture.id, Capture.user_id, Capture.privacy, Capture.status)
                .where(Capture.id.in_(capture_roots))
            )).all()
        }
        from types import SimpleNamespace

        for capture_id in capture_roots:
            row = found.get(capture_id)
            if row is None or row[0] != owner or not capture_processable(
                SimpleNamespace(privacy=row[1], status=row[2])
            ):
                blocked_seeds.add(("capture", capture_id))
    event_roots = [identifier for kind, identifier in roots if kind == "event"]
    if event_roots:
        blocked_seeds.update(
            ("event", event_id)
            for event_id in (await session.execute(
                select(Event.id).where(
                    Event.id.in_(event_roots), Event.is_superseded == True,
                )
            )).scalars()
        )

    # Propagate seed state to descendants, level by level. Frontier queries
    # group by kind so each hits the (owner, source_type, source_id) index;
    # an ungrouped source_id IN (...) scans every owner edge per level.
    # State per node: [blocked, selected-area intersection over candidate
    # areas]. Merging only strengthens (blocked flips once, intersection
    # shrinks at most len(areas) times), so cycles terminate. Stop early
    # once every root is resolved blocked; never cap the walk otherwise.
    candidate_areas = {str(area) for area in areas if area is not None}
    state: dict[tuple[str, uuid.UUID], list] = {}

    def merge(node: tuple[str, uuid.UUID], blocked: bool,
               intersection: frozenset | None) -> bool:
        current = state.get(node)
        if current is None:
            state[node] = [blocked, intersection]
            return True
        strengthened = False
        if blocked and not current[0]:
            current[0] = True
            strengthened = True
        if intersection is not None:
            merged = intersection if current[1] is None else current[1] & intersection
            if merged != current[1]:
                current[1] = merged
                strengthened = True
        return strengthened

    frontier: set[tuple[str, uuid.UUID]] = set()
    for node in blocked_seeds:
        if merge(node, True, None):
            frontier.add(node)
    if selected_relevant:
        for node, allowed in selected_seeds.items():
            if node in blocked_seeds:
                continue
            if merge(node, False, frozenset(allowed & candidate_areas)):
                frontier.add(node)

    def root_resolved_false(root: tuple[str, uuid.UUID]) -> bool:
        entry = state.get(root)
        return entry is not None and (
            entry[0] or (selected_relevant and entry[1] is not None and not entry[1])
        )

    while frontier and not all(root_resolved_false(root) for root in roots):
        by_kind: dict[str, list[uuid.UUID]] = {}
        for kind, identifier in frontier:
            by_kind.setdefault(kind, []).append(identifier)
        next_frontier: set[tuple[str, uuid.UUID]] = set()
        for kind, identifiers in by_kind.items():
            for start in range(0, len(identifiers), 400):
                chunk = identifiers[start:start + 400]
                for source_id, target_type, target_id in (await session.execute(
                    select(
                        MemoryDependency.source_id,
                        MemoryDependency.target_type,
                        MemoryDependency.target_id,
                    ).where(
                        MemoryDependency.owner_user_id == owner,
                        MemoryDependency.source_type == kind,
                        MemoryDependency.source_id.in_(chunk),
                    )
                )).all():
                    blocked, intersection = state[(kind, source_id)]
                    if merge((target_type, target_id), blocked, intersection):
                        next_frontier.add((target_type, target_id))
        frontier = next_frontier

    verdicts: dict[tuple[str, uuid.UUID], bool] = {}
    for root in roots:
        entry = state.get(root)
        verdicts[root] = entry is None or not (
            entry[0]
            or (selected_relevant and entry[1] is not None and not entry[1])
        )
    return verdicts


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
