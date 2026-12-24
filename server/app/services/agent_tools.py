"""Agent-first general tools: few, powerful, guardrails at the edges.

Replaces the narrow typed tool zoo as the agent's primary surface. The
agent exercises judgment inside; scoping, evidence citations, audit, and
reversibility are enforced here, not in the reasoning path.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.agent_first import SuppressedFact
from app.models.context import ContextLink, LifeArea
from app.models.files import Commitment, Notification
from app.models.ingest import Event
from app.services.brief import compile_brief
from app.services.client_tokens import audit


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


TOOL_CATALOG = {
    "read_brief": "Compile the context brief for a moment (wake|evening|now).",
    "search_context": "Search commitments and recent events by substring.",
    "write_commitment": "Create a planned commitment (title, due_at ISO, area_slug?).",
    "suppress_fact": "Stop surfacing facts matching a pattern (the lemons guard).",
    "notify": "Schedule an in-app notification (title, body?, scheduled_for ISO?).",
}


async def execute_general_tool(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    actor: str,
    name: str,
    args: dict,
    area_ids: list[uuid.UUID] | None = None,
    data_classes: list[str] | None = None,
) -> dict:
    if name not in TOOL_CATALOG:
        raise ValueError(f"unknown tool {name!r}; available: {sorted(TOOL_CATALOG)}")
    result: dict
    if name == "read_brief":
        result = await compile_brief(
            session, user_id=user_id, moment=args.get("moment", "now"),
            area_ids=area_ids, data_classes=data_classes,
        )
    elif name == "search_context":
        query = str(args.get("query", "")).casefold()
        commitments = (
            await session.execute(
                select(Commitment).where(Commitment.owner_user_id == user_id).limit(100)
            )
        ).scalars().all()
        events = (
            await session.execute(
                select(Event)
                .where(Event.owner_user_id == user_id)
                .order_by(col(Event.start_time).desc())
                .limit(100)
            )
        ).scalars().all()
        result = {
            "commitments": [
                {"title": c.title, "due_at": c.due_at.isoformat() if c.due_at else None,
                 "citation": f"[C:{c.id}]"}
                for c in commitments if query in c.title.casefold()
            ][:10],
            "events": [
                {"event_type": e.event_type, "start_time": e.start_time.isoformat(),
                 "citation": f"[E:{e.id}]"}
                for e in events if query in e.event_type.casefold()
            ][:10],
        }
    elif name == "write_commitment":
        due_raw = args.get("due_at")
        commitment = Commitment(
            owner_user_id=user_id,
            title=str(args["title"]),
            description=args.get("description"),
            status="planned",
            due_at=datetime.fromisoformat(due_raw) if due_raw else None,
            data={"kind": "agent", "actor": actor},
        )
        session.add(commitment)
        await session.flush()
        slug = args.get("area_slug")
        if slug:
            area = (
                await session.execute(
                    select(LifeArea).where(
                        LifeArea.user_id == user_id, LifeArea.slug == slug
                    )
                )
            ).scalars().first()
            if area is not None:
                session.add(ContextLink(
                    life_area_id=area.id, target_type="commitment",
                    target_id=commitment.id, source="agent_tool",
                ))
        result = {"id": str(commitment.id), "title": commitment.title,
                  "citation": f"[C:{commitment.id}]"}
    elif name == "suppress_fact":
        fact = SuppressedFact(
            user_id=user_id, pattern=str(args["pattern"]), reason=args.get("reason")
        )
        session.add(fact)
        await session.flush()
        result = {"id": str(fact.id), "pattern": fact.pattern}
    else:  # notify
        when_raw = args.get("scheduled_for")
        note = Notification(
            owner_user_id=user_id, channel="in_app", title=str(args["title"]),
            body=args.get("body"),
            scheduled_for=datetime.fromisoformat(when_raw) if when_raw else _utcnow(),
            payload={"type": "agent_notify", "actor": actor},
        )
        session.add(note)
        await session.flush()
        result = {"id": str(note.id), "title": note.title}
    await audit(
        session, user_id=user_id, actor=actor, action=f"tool.{name}",
        detail={"args": {k: str(v)[:200] for k, v in args.items()}},
    )
    await session.flush()
    return result
