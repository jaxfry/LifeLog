"""Context compiler: compile a small, cited brief for a moment.

Relevance is unknowable in advance, so context is tiered:
  1. ambient  — tiny always-on state (counts, next due), cheap/cacheable
  2. brief    — this module: the slice for a moment (wake, evening, ...)
  3. pull     — general agent tools (app.services.agent_tools) mid-conversation

Latency/cost: briefs have a stated token budget (default 800, estimated
chars/4) enforced by trimming lowest-salience items first; compilation reads
indexed projections only (commitments by due_at, recent events, claims).

Lemons guard: facts surface unprompted only above a salience bar, salience
decays with age, and suppressed facts never surface.
"""

import json
import math
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.agent_first import SuppressedFact
from app.models.claims import MemoryClaim
from app.models.context import ContextLink, LifeArea, MemoryPolicy
from app.models.files import Commitment
from app.models.ingest import Event

DEFAULT_TOKEN_BUDGET = 800
SALIENCE_BAR = 0.25
SALIENCE_HALF_LIFE_DAYS = 30.0
MOMENTS = ("wake", "evening", "now")


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def estimate_tokens(payload: dict) -> int:
    return max(1, len(json.dumps(payload, default=str)) // 4)


def salience(*, confidence: float | None, learned_at: datetime, now: datetime) -> float:
    age_days = max(0.0, (now - learned_at).total_seconds() / 86400.0)
    decay = math.exp(-math.log(2) * age_days / SALIENCE_HALF_LIFE_DAYS)
    return (confidence if confidence is not None else 0.7) * decay


async def _visible_ids(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    target_type: str,
    area_ids: list[uuid.UUID] | None,
) -> set[uuid.UUID] | None:
    """None = owner scope (all). Otherwise only linked + policy-visible ids."""
    if area_ids is None:
        return None
    if not area_ids:
        return set()
    links = (
        await session.execute(
            select(ContextLink).where(
                ContextLink.life_area_id.in_(area_ids),
                ContextLink.target_type == target_type,
            )
        )
    ).scalars().all()
    linked_area: dict[uuid.UUID, set[uuid.UUID]] = {}
    for link in links:
        linked_area.setdefault(link.target_id, set()).add(link.life_area_id)
    if not linked_area:
        return set()
    policies = (
        await session.execute(
            select(MemoryPolicy).where(
                MemoryPolicy.user_id == user_id,
                MemoryPolicy.target_type == target_type,
                MemoryPolicy.target_id.in_(list(linked_area)),
            )
        )
    ).scalars().all()
    by_target = {p.target_id: p for p in policies}
    visible: set[uuid.UUID] = set()
    for target_id, areas in linked_area.items():
        policy = by_target.get(target_id)
        if policy is None or policy.visibility == "global":
            visible.add(target_id)
        elif policy.visibility == "selected_areas" and areas & {
            uuid.UUID(a) for a in policy.allowed_area_ids
        }:
            visible.add(target_id)
        # private: never visible to a scoped client
    return visible


def _fact_text(claim: MemoryClaim) -> str:
    value = claim.value or {}
    rendered = value.get("text") or value.get("name") or value.get("value") or ""
    return f"{claim.predicate}: {rendered}".strip(": ").strip() or claim.predicate


async def compile_brief(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    moment: str = "wake",
    now: datetime | None = None,
    area_ids: list[uuid.UUID] | None = None,
    data_classes: list[str] | None = None,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
) -> dict:
    if moment not in MOMENTS:
        raise ValueError(f"moment must be one of {MOMENTS}")
    now = now or _utcnow()
    classes = set(data_classes) if data_classes is not None else {"commitments", "events", "facts"}

    suppressed = [
        s.pattern.casefold()
        for s in (
            await session.execute(
                select(SuppressedFact).where(SuppressedFact.user_id == user_id)
            )
        ).scalars().all()
    ]

    def is_suppressed(text: str) -> bool:
        folded = text.casefold()
        return any(pattern in folded for pattern in suppressed)

    areas: list[LifeArea] = []
    if area_ids:
        areas = list(
            (
                await session.execute(
                    select(LifeArea).where(
                        LifeArea.user_id == user_id, LifeArea.id.in_(area_ids)
                    )
                )
            ).scalars().all()
        )

    due_soon: list[dict] = []
    if "commitments" in classes:
        visible = await _visible_ids(
            session, user_id=user_id, target_type="commitment", area_ids=area_ids
        )
        horizon = now + timedelta(days=7 if moment == "wake" else 2)
        rows = (
            await session.execute(
                select(Commitment)
                .where(
                    Commitment.owner_user_id == user_id,
                    Commitment.status.in_(["planned", "in_progress", "suggested"]),
                    Commitment.superseded_by.is_(None),
                )
                .order_by(col(Commitment.due_at).asc())
                .limit(50)
            )
        ).scalars().all()
        for c in rows:
            if visible is not None and c.id not in visible:
                continue
            if c.due_at is not None and c.due_at > horizon:
                continue
            if is_suppressed(c.title):
                continue
            due_soon.append(
                {
                    "title": c.title,
                    "due_at": c.due_at.isoformat() if c.due_at else None,
                    "status": c.status,
                    "overdue": bool(c.due_at and c.due_at < now),
                    "citation": f"[C:{c.id}]",
                    "source_capture_id": (c.data or {}).get("source_capture_id"),
                }
            )
        due_soon = due_soon[:10]

    recent: list[dict] = []
    if "events" in classes:
        visible = await _visible_ids(
            session, user_id=user_id, target_type="event", area_ids=area_ids
        )
        rows = (
            await session.execute(
                select(Event)
                .where(
                    Event.owner_user_id == user_id,
                    Event.is_superseded == False,  # noqa: E712
                    Event.start_time >= now - timedelta(days=2),
                )
                .order_by(col(Event.start_time).desc())
                .limit(50)
            )
        ).scalars().all()
        for e in rows:
            if visible is not None and e.id not in visible:
                continue
            label = str((e.data or {}).get("title") or (e.data or {}).get("app") or e.event_type)
            if is_suppressed(label):
                continue
            recent.append(
                {
                    "event_type": e.event_type,
                    "label": label,
                    "start_time": e.start_time.isoformat(),
                    "citation": f"[E:{e.id}]",
                }
            )
            if len(recent) >= 8:
                break

    facts: list[dict] = []
    if "facts" in classes:
        visible = await _visible_ids(
            session, user_id=user_id, target_type="claim", area_ids=area_ids
        )
        rows = (
            await session.execute(
                select(MemoryClaim)
                .where(
                    MemoryClaim.owner_user_id == user_id,
                    MemoryClaim.reconciliation_status.in_(["accepted", "corroborating"]),
                    MemoryClaim.polarity == "positive",
                )
                .order_by(col(MemoryClaim.learned_at).desc())
                .limit(100)
            )
        ).scalars().all()
        scored = []
        for claim in rows:
            if visible is not None and claim.id not in visible:
                continue
            text = _fact_text(claim)
            if is_suppressed(text):
                continue
            score = salience(
                confidence=claim.quality_score or claim.extraction_confidence,
                learned_at=claim.learned_at,
                now=now,
            )
            if score < SALIENCE_BAR:
                continue
            scored.append((score, claim, text))
        scored.sort(key=lambda item: item[0], reverse=True)
        facts = [
            {"text": text, "salience": round(score, 3), "citation": f"[F:{claim.id}]"}
            for score, claim, text in scored[:8]
        ]

    brief: dict = {
        "moment": moment,
        "generated_at": now.isoformat(),
        "token_budget": token_budget,
        "ambient": {
            "areas": [a.slug for a in areas],
            "due_count": len(due_soon),
            "next_due": due_soon[0] if due_soon else None,
        },
        "due_soon": due_soon,
        "recent": recent,
        "facts": facts,
    }
    # Enforce budget: trim lowest-value sections first (facts are salience-sorted).
    while estimate_tokens(brief) > token_budget and (brief["facts"] or brief["recent"]):
        if brief["facts"]:
            brief["facts"].pop()
        elif brief["recent"]:
            brief["recent"].pop()
    while estimate_tokens(brief) > token_budget and len(brief["due_soon"]) > 1:
        brief["due_soon"].pop()
    brief["estimated_tokens"] = estimate_tokens(brief)
    return brief
