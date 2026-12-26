"""Persistent continuity is separate from source evidence and accepted facts."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import String, cast, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.core.utils.intervals import naive_utc
from app.models.assistant_context import Conversation, ConversationTurn, UserContext
from app.models.auth import User
from app.models.captures import Capture
from app.models.context import MemoryPolicy
from app.services.context import get_owned_area, link_target, set_policy
from app.services.retrieval import upsert_search_document


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def current_user_context(
    session: AsyncSession, owner_user_id: uuid.UUID, *, area_id: uuid.UUID | None = None,
    area_ids: list[uuid.UUID] | None = None,
    include_history: bool = False, limit: int = 50,
    kind: str | None = None, key: str | None = None,
    enforce_policy: bool = False,
    include_unassigned_global: bool | None = None,
) -> list[UserContext]:
    """Current declarations, optionally scoped to Life Areas.

    Scope contract (``scope_coverage``): an area-scoped disclosure
    includes global declarations *linked to the listed areas only*.
    Unassigned global declarations (background/goals/instructions/
    preferences with ``area_id IS NULL``) are whole-life material and
    must not leak to every area grant. So when ``enforce_policy`` is
    on (grant/tool disclosure) and areas are given, unassigned globals
    are excluded unless the caller explicitly opts in — the internal
    reader does, because standing instructions govern interpretation
    and are not disclosed to a grant. Owner surfaces
    (``enforce_policy=False``) keep seeing everything.
    """
    if include_unassigned_global is None:
        include_unassigned_global = not enforce_policy
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    effective_areas: list[uuid.UUID] | None = None
    if area_ids is not None:
        effective_areas = list(dict.fromkeys(area_ids))
    elif area_id is not None:
        effective_areas = [area_id]
    statement = select(UserContext).join(Capture, Capture.id == UserContext.source_capture_id).where(
        UserContext.owner_user_id == owner_user_id, Capture.user_id == owner_user_id,
        or_(Capture.privacy["excluded"].as_boolean().is_(None),
            Capture.privacy["excluded"].as_boolean() == False),
    )
    if not include_history:
        statement = statement.where(UserContext.is_current == True)
    if enforce_policy:
        statement = statement.where(UserContext.visibility == "global")
    if kind is not None:
        statement = statement.where(UserContext.kind == kind)
    if key is not None:
        statement = statement.where(UserContext.key == key)
    if effective_areas is not None:
        for aid in effective_areas:
            if await get_owned_area(session, aid, owner_user_id) is None:
                raise ValueError("Unknown Life Area")
        area_match = UserContext.area_id.in_(effective_areas)
        if include_unassigned_global:
            area_match = or_(area_match, UserContext.area_id.is_(None))
        statement = statement.where(
            UserContext.visibility == "global",
            area_match,
        )
        area_clauses = [
            cast(MemoryPolicy.allowed_area_ids, String).contains(f'"{aid}"')
            for aid in effective_areas
        ]
        statement = statement.outerjoin(MemoryPolicy, (
            (MemoryPolicy.user_id == owner_user_id) & (MemoryPolicy.target_type == "capture")
            & (MemoryPolicy.target_id == Capture.id)
        )).where(or_(MemoryPolicy.id.is_(None), MemoryPolicy.visibility == "global", (
            (MemoryPolicy.visibility == "selected_areas") & or_(*area_clauses)
        ) if area_clauses else False))
    records = list((await session.execute(statement.order_by(
        UserContext.observed_at.desc(), UserContext.created_at.desc(), UserContext.id
    ).limit(limit))).scalars())
    if not enforce_policy:
        return records
    from app.services.context import lineage_permits

    if effective_areas is None:
        return [record for record in records if await lineage_permits(
            session, owner_user_id, "capture", record.source_capture_id, None,
        )]
    permitted: list[UserContext] = []
    for record in records:
        for aid in effective_areas:
            if await lineage_permits(session, owner_user_id, "capture", record.source_capture_id, aid):
                permitted.append(record)
                break
    return permitted


VALID_CONTEXT_KINDS = ("background", "goal", "instruction", "preference", "decision")

_KIND_HEADINGS = {
    "background": "My life right now",
    "goal": "Goals",
    "instruction": "How LifeLog should help",
    "preference": "Preferences",
    "decision": "Decisions",
}


def _human_context_label(key: str) -> str:
    cleaned = key.replace("_", " ").replace("-", " ").strip()
    if not cleaned:
        return key
    return cleaned[0].upper() + cleaned[1:]


async def render_life_markdown(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    area_id: uuid.UUID | None = None,
    area_ids: list[uuid.UUID] | None = None,
    enforce_policy: bool = False,
    apply_suppressions: bool = False,
    include_unassigned_global: bool | None = None,
) -> str:
    """Render active owner-declared context as clean, portable Markdown."""
    from app.models.context import LifeArea

    records = await current_user_context(
        session,
        owner_user_id,
        area_id=area_id,
        area_ids=area_ids,
        limit=100,
        enforce_policy=enforce_policy,
        include_unassigned_global=include_unassigned_global,
    )
    if apply_suppressions:
        from app.services.brief_quality import load_suppression_patterns, matches_suppression

        patterns = await load_suppression_patterns(session, owner_user_id)
        records = [r for r in records if not (
            matches_suppression(r.content, patterns) or matches_suppression(r.key, patterns))]
    areas = {
        row.id: row.name
        for row in (
            await session.execute(select(LifeArea).where(LifeArea.user_id == owner_user_id))
        ).scalars()
    }
    lines = [
        "# About Me",
        "",
        "Personal context, goals, preferences, and instructions written by you.",
        "",
    ]
    if not records:
        lines.append("_Nothing added yet._")
        return "\n".join(lines) + "\n"

    grouped: dict[str, list[UserContext]] = {kind: [] for kind in VALID_CONTEXT_KINDS}
    for record in records:
        grouped.setdefault(record.kind, []).append(record)

    for kind in VALID_CONTEXT_KINDS:
        items = grouped.get(kind) or []
        if not items:
            continue
        lines.append(f"## {_KIND_HEADINGS.get(kind, kind.title())}")
        lines.append("")
        for item in items:
            scope = f" _({areas[item.area_id]})_" if item.area_id and item.area_id in areas else ""
            privacy = " _(private)_" if item.visibility == "private" else ""
            lines.append(f"- **{_human_context_label(item.key)}**{scope}{privacy}: {item.content}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


async def declare_user_context(
    session: AsyncSession, *, owner_user_id: uuid.UUID, kind: str, key: str, content: str,
    area_id: uuid.UUID | None = None, visibility: str = "global", source_capture_id: uuid.UUID | None = None,
    expected_revision: int | None = None,
    observed_at: datetime | None = None,
) -> UserContext:
    """Append an explicit user declaration, preserving previous revisions and its original."""
    if kind not in VALID_CONTEXT_KINDS or visibility not in {"global", "private"}:
        raise ValueError("Invalid context kind or visibility")
    if not key.strip() or len(key) > 100 or not content.strip() or len(content) > 8000:
        raise ValueError("Context needs a key (1-100 characters) and content (1-8000 characters)")
    if area_id is not None and await get_owned_area(session, area_id, owner_user_id) is None:
        raise ValueError("Unknown Life Area")
    await session.execute(select(User.id).where(User.id == owner_user_id).with_for_update(key_share=True))
    previous = list((await session.execute(select(UserContext).where(
        UserContext.owner_user_id == owner_user_id, UserContext.kind == kind,
        UserContext.key == key.strip(), UserContext.area_id == area_id, UserContext.is_current == True,
    ))).scalars())
    current_revision = max((item.revision for item in previous), default=0)
    if expected_revision is not None and expected_revision != current_revision:
        raise ValueError("Context changed since it was read; inspect its current revision")
    effective_at = naive_utc(observed_at) if observed_at else _now()
    if previous and previous[0].content == content.strip() and previous[0].visibility == visibility and (
        effective_at <= previous[0].observed_at or source_capture_id is None
    ):
        return previous[0]
    revision = (await session.scalar(select(func.max(UserContext.revision)).where(
        UserContext.owner_user_id == owner_user_id, UserContext.kind == kind, UserContext.key == key.strip(),
    ))) or 0
    if source_capture_id is not None:
        capture = await session.get(Capture, source_capture_id)
        if capture is None or capture.user_id != owner_user_id:
            raise ValueError("Source capture is unavailable")
        if (capture.privacy or {}).get("excluded"):
            raise ValueError("Excluded captures cannot support active context")
    else:
        capture = Capture(user_id=owner_user_id, kind="note", text_content=content.strip(), status="ready",
                          captured_at=_now(), intent=f"Declared {kind}",
                          context_hints={"context_kind": kind, "context_key": key.strip()})
        session.add(capture)
        await session.flush()
        if area_id is not None:
            await link_target(session, area_id, "capture", capture.id, source="user_declaration")
        await set_policy(session, owner_user_id, "capture", capture.id, visibility=visibility)
        await upsert_search_document(session, source_type="capture", source_id=capture.id,
                                     title=f"Declared {kind}: {key.strip()}", content=content.strip(),
                                     occurred_at=capture.captured_at, metadata={"owner_user_id": str(owner_user_id)})
    withdrawn_at = await session.scalar(select(func.max(UserContext.withdrawn_at)).where(
        UserContext.owner_user_id == owner_user_id, UserContext.kind == kind,
        UserContext.key == key.strip(), UserContext.area_id == area_id,
    ))
    activate = (not previous or effective_at >= previous[0].observed_at) and (
        withdrawn_at is None or effective_at > withdrawn_at
    )
    for item in previous if activate else []:
        item.is_current = False
        session.add(item)
    record = UserContext(owner_user_id=owner_user_id, area_id=area_id, kind=kind, key=key.strip(),
                         content=content.strip(), visibility=visibility, revision=revision + 1,
                         source_capture_id=capture.id, is_current=activate, observed_at=effective_at)
    session.add(record)
    await session.flush()
    from app.services.reading_memory import link_reading_claims_to_user_context

    await link_reading_claims_to_user_context(session, record)
    return record


async def owned_conversation(
    session: AsyncSession, conversation_id: uuid.UUID, owner_user_id: uuid.UUID,
) -> Conversation | None:
    record = await session.get(Conversation, conversation_id)
    return record if record is not None and record.owner_user_id == owner_user_id else None


async def conversation_history(
    session: AsyncSession, conversation: Conversation, *, limit: int = 20,
    include_retracted: bool = False,
) -> list[ConversationTurn]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    statement = select(ConversationTurn).where(
        ConversationTurn.conversation_id == conversation.id, ConversationTurn.status == "completed",
    )
    if not include_retracted:
        statement = statement.where(ConversationTurn.retracted_at.is_(None))
    rows = list((await session.execute(statement.order_by(
        ConversationTurn.created_at.desc(), ConversationTurn.id.desc()
    ).limit(limit))).scalars())
    return list(reversed(rows))


async def begin_turn(
    session: AsyncSession, *, owner_user_id: uuid.UUID, area_id: uuid.UUID | None,
    conversation_id: uuid.UUID | None, request_id: str, message: str,
    timezone: str = "UTC", memory_mode: str = "contribute", anchor_id: uuid.UUID | None = None,
    anchor_type: str = "memory_claim",
) -> tuple[Conversation, ConversationTurn, dict | None]:
    if area_id is not None and await get_owned_area(session, area_id, owner_user_id) is None:
        raise ValueError("Unknown Life Area")
    await session.execute(select(User.id).where(User.id == owner_user_id).with_for_update(key_share=True))
    if conversation_id is None:
        # A lost first response also loses its conversation id. The request id
        # still identifies that first turn within the same owner and scope.
        conversation_id = (await session.execute(select(Conversation.id).join(
            ConversationTurn, ConversationTurn.conversation_id == Conversation.id,
        ).where(Conversation.owner_user_id == owner_user_id, Conversation.area_id == area_id,
                ConversationTurn.request_id == request_id, ConversationTurn.role == "user")
        )).scalars().first()
    if conversation_id is None:
        if memory_mode not in {"contribute", "private"}:
            raise ValueError("Conversation memory mode must be contribute or private")
        conversation = Conversation(
            owner_user_id=owner_user_id,
            area_id=area_id,
            timezone=timezone or "UTC",
            memory_mode=memory_mode,
        )
        session.add(conversation)
        await session.flush()
    else:
        conversation = await owned_conversation(session, conversation_id, owner_user_id)
        if conversation is None or conversation.area_id != area_id:
            raise ValueError("Conversation is unavailable in this scope")
        await session.execute(select(Conversation.id).where(Conversation.id == conversation.id).with_for_update())
    existing = (await session.execute(select(ConversationTurn).where(
        ConversationTurn.conversation_id == conversation.id, ConversationTurn.request_id == request_id,
        ConversationTurn.role == "user",
    ))).scalars().first()
    attempt = {"attempt_token": uuid.uuid4().hex, "started_at": _now().isoformat(),
               "anchor_id": str(anchor_id) if anchor_id else None, "anchor_type": anchor_type if anchor_id else None}
    if existing:
        if existing.content != message or any(
            existing.result.get(key) != attempt[key] for key in ("anchor_id", "anchor_type")
        ):
            raise ValueError("request_id already belongs to another message")
        if existing.status == "pending":
            started = (existing.result or {}).get("started_at")
            try:
                started_at = datetime.fromisoformat(started) if started else existing.created_at
            except (ValueError, TypeError):
                started_at = existing.created_at
            if _now() - naive_utc(started_at) <= timedelta(seconds=settings.ASSISTANT_RUN_TIMEOUT_SECONDS + 60):
                raise ValueError("This request is already running")
        response = (await session.execute(select(ConversationTurn).where(
            ConversationTurn.conversation_id == conversation.id, ConversationTurn.request_id == request_id,
            ConversationTurn.role == "assistant", ConversationTurn.status == "completed",
        ))).scalars().first()
        if response:
            if response.retracted_at is not None:
                raise ValueError("This answer was withdrawn because its evidence changed")
            if anchor_id:
                from app.services.context import target_visible

                for citation in response.result.get("citations", []):
                    kind, identifier = citation.get("source_type"), citation.get("source_id")
                    if kind and identifier and not await target_visible(
                        session, user_id=owner_user_id, target_type=kind,
                        target_id=uuid.UUID(str(identifier)), area_id=area_id,
                    ):
                        raise ValueError("This answer is no longer available in this scope")
            return conversation, existing, response.result
        existing.status = "pending"
        existing.result = attempt
        session.add(existing)
        return conversation, existing, None
    turn = ConversationTurn(conversation_id=conversation.id, request_id=request_id,
                            role="user", content=message, status="pending",
                            result=attempt)
    session.add(turn)
    await session.flush()
    return conversation, turn, None


async def finish_turn(
    session: AsyncSession, conversation: Conversation, turn: ConversationTurn, result: dict,
    *, attempt_token: str | None = None,
) -> None:
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, conversation.owner_user_id)
    expected_token = attempt_token or turn.result.get("attempt_token")
    turn = (await session.execute(select(ConversationTurn).where(ConversationTurn.id == turn.id)
                                  .with_for_update().execution_options(populate_existing=True))).scalars().one()
    if turn.status != "pending" or turn.result.get("attempt_token") != expected_token:
        raise ValueError("This attempt was replaced; retrieve the current conversation")
    turn.status = "completed"
    conversation.updated_at = _now()
    session.add(turn)
    session.add(conversation)
    response_turn = ConversationTurn(conversation_id=conversation.id, request_id=turn.request_id,
                                    role="assistant", content=result["response"], result=result)
    session.add(response_turn)
    await session.flush()
    from app.services.memory_dependencies import depend

    await depend(session, conversation.owner_user_id, "conversation_turn", turn.id,
                 "conversation_turn", response_turn.id)
    for previous in await conversation_history(session, conversation):
        if previous.id != response_turn.id:
            await depend(session, conversation.owner_user_id, "conversation_turn", previous.id,
                         "conversation_turn", response_turn.id)
    for citation in result.get("citations", []):
        source_type, source_id = citation.get("source_type"), citation.get("source_id")
        if source_type and source_id:
            await depend(session, conversation.owner_user_id, source_type, uuid.UUID(str(source_id)),
                         "conversation_turn", response_turn.id)
        elif "tool" in citation or "fact_tool" in citation:
            # Aggregates may not enumerate every input. Withdraw the generated
            # reply conservatively when any owner evidence changes.
            await depend(session, conversation.owner_user_id, "owner_memory", conversation.owner_user_id,
                         "conversation_turn", response_turn.id)
    if conversation.memory_mode == "contribute" and turn.role == "user":
        from app.services.conversation_memory import ensure_conversation_reading_job

        await ensure_conversation_reading_job(session, conversation, turn)


async def delete_conversation(session: AsyncSession, conversation: Conversation) -> None:
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, conversation.owner_user_id)
    from app.services.conversation_memory import delete_conversation_memory

    await delete_conversation_memory(session, conversation)
    rows = list((await session.execute(select(ConversationTurn).where(
        ConversationTurn.conversation_id == conversation.id,
    ))).scalars())
    for row in rows:
        await session.delete(row)
    await session.flush()
    await session.delete(conversation)


async def retire_user_context(session: AsyncSession, record: UserContext) -> None:
    """Stop using a declaration without deleting the historical original."""
    record.is_current = False
    record.withdrawn_at = _now()
    session.add(record)
    await reset_context_projection(session, record)
    await session.flush()


async def reset_context_projection(session: AsyncSession, record: UserContext) -> None:
    """Invalidate only the planning value derived from this exact declaration."""
    from app.models.planning import PlanningProfile

    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == record.owner_user_id,
    ))).scalars().first()
    if profile and profile.data.get("block_preference_context_id") == str(record.id):
        profile.preferred_block_minutes = profile.data.get("block_preference_baseline", [5, 15, 25])
        profile.data = {key: value for key, value in profile.data.items()
                        if key not in {"block_preference_context_id", "block_preference_baseline"}}
        profile.updated_at = _now()
        session.add(profile)
