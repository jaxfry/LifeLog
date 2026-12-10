"""Readable projections over shared memory; no additional memory store or model calls."""

import uuid

from sqlalchemy import String, and_, cast, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.captures import Capture
from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment
from app.services.context import disclosure_clause, scoped_targets_query, target_visible
from app.services.situational_memory import inspect_situation


def thread_key(claim: MemoryClaim) -> str:
    # Similar names are not identity. Unresolved observations stay separate until
    # Core's continuity service establishes a shared subject.
    return f"entity:{claim.subject_entity_id}" if claim.subject_entity_id else f"claim:{claim.id}"


def claim_preview(claim: MemoryClaim) -> dict:
    data = claim.data or {}
    subject = data.get("subject") or {}
    statement = data.get("statement")
    if not isinstance(statement, str):
        statement = str((claim.value or {}).get("title") or claim.predicate.replace("_", " "))
    return {
        "claim_id": str(claim.id), "thread_id": thread_key(claim),
        "title": subject.get("name") or statement[:120],
        "subject_type": subject.get("type"), "context": subject.get("context"),
        "statement": statement, "quote": data.get("quote"),
        "kind": data.get("observation_kind") or claim.kind,
        "observed_at": data.get("observed_at") or (
            claim.valid_from.isoformat() if claim.valid_from else claim.learned_at.isoformat()
        ),
        "learned_at": claim.learned_at.isoformat(),
        "modality": claim.modality, "attribution": data.get("attribution"),
        "status": claim.reconciliation_status,
        "identity_established": claim.subject_entity_id is not None,
        "information_gap": data.get("information_gap"),
        "commitment_id": str(claim.canonical_target_id) if claim.canonical_target_type == "commitment" else None,
    }


def _claims(owner: uuid.UUID, area: uuid.UUID | None) -> Select:
    statement = select(MemoryClaim).where(
        MemoryClaim.owner_user_id == owner, MemoryClaim.invalidated_at.is_(None),
        MemoryClaim.reconciliation_status.notin_(["rejected", "superseded"]),
        MemoryClaim.data["statement"].as_string().is_not(None),
        disclosure_clause(owner, "memory_claim", MemoryClaim.id, area),
    )
    if area:
        statement = statement.where(MemoryClaim.id.in_(scoped_targets_query(
            area_id=area, user_id=owner, target_type="memory_claim",
        )))
    return statement


async def list_threads(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID | None = None,
    query: str = "", offset: int = 0,
) -> dict:
    statement = _claims(owner, area)
    if query.strip():
        # Literal search, including old subjects. Opening this screen doesn't
        # spend inference/embedding budget or depend on provider availability.
        statement = statement.where(cast(MemoryClaim.data, String).icontains(query.strip(), autoescape=True))
    rows = list((await session.execute(statement.order_by(
        MemoryClaim.learned_at.desc(), MemoryClaim.id,
    ).offset(offset).limit(101))).scalars())
    more = len(rows) > 100
    grouped = {}
    for claim in rows[:100]:
        if not await target_visible(session, user_id=owner, target_type="memory_claim",
                                    target_id=claim.id, area_id=area):
            continue
        item = claim_preview(claim)
        identifier = item["thread_id"]
        if identifier not in grouped:
            grouped[identifier] = {**item, "observation_count": 0}
        grouped[identifier]["observation_count"] += 1
    return {"items": list(grouped.values()), "next_offset": offset + 100 if more else None,
            "coverage": "Recent observations; search or load more to reach older subjects."}


async def read_thread(
    session: AsyncSession, *, owner: uuid.UUID, identifier: str, area: uuid.UUID | None = None,
) -> dict | None:
    try:
        kind, value = identifier.split(":", 1)
        target = uuid.UUID(value)
    except (ValueError, AttributeError):
        return None
    if kind not in {"entity", "claim"}:
        return None
    # An unresolved reference can acquire an identity after its URL was saved.
    if kind == "claim":
        claim = await session.get(MemoryClaim, target)
        if (claim is None or claim.owner_user_id != owner or claim.invalidated_at is not None
                or claim.reconciliation_status in {"rejected", "superseded"}
                or not await target_visible(session, user_id=owner, target_type="memory_claim",
                                            target_id=claim.id, area_id=area)):
            return None
        if claim.subject_entity_id:
            kind, target = "entity", claim.subject_entity_id
    result = await inspect_situation(
        session, user_id=owner, area_id=area, query="", allow_semantic=False,
        entity_id=target if kind == "entity" else None, claim_id=target if kind == "claim" else None,
    )
    observations = result["observations"]
    if not observations:
        return None
    observations.sort(key=lambda item: (item["observed_at"] or item["valid_from"] or item["learned_at"]), reverse=True)
    latest = observations[0]
    subject = latest.get("subject") or {}
    work_ids = {uuid.UUID(item["canonical_target_id"]) for item in observations
                if item.get("canonical_target_type") == "commitment" and item.get("canonical_target_id")}
    work = []
    if work_ids:
        records = (await session.execute(select(Commitment).where(
            Commitment.owner_user_id == owner, Commitment.id.in_(work_ids),
        ))).scalars().all()
        for record in records:
            if await target_visible(session, user_id=owner, target_type="commitment",
                                    target_id=record.id, area_id=area):
                work.append({"id": str(record.id), "title": record.title, "status": record.status,
                             "due_at": record.due_at, "date_precision": record.data.get("date_precision")})
    understanding = []
    if kind == "entity":
        from app.models.intelligence import MemorySummary

        summaries = (await session.execute(select(MemorySummary).where(
            MemorySummary.owner_user_id == owner, MemorySummary.scope_type == "entity",
            MemorySummary.scope_id == target, MemorySummary.is_superseded == False,
            MemorySummary.invalidated_at.is_(None),
        ).order_by(MemorySummary.learned_at.desc()).limit(5))).scalars().all()
        for summary in summaries:
            if await target_visible(session, user_id=owner, target_type="memory_summary",
                                    target_id=summary.id, area_id=area):
                understanding = [item for item in summary.observations if item.get("text") and item.get("support")]
                break
    return {**result, "understanding": understanding, "thread_id": f"{kind}:{target}", "title": subject.get("name") or latest["statement"],
            "context": subject.get("context"), "subject_type": subject.get("type"),
            "identity_established": kind == "entity", "work": work}


async def capture_understanding(
    session: AsyncSession, *, owner: uuid.UUID, capture_id: uuid.UUID, area: uuid.UUID | None = None,
) -> dict | None:
    capture = await session.get(Capture, capture_id)
    if capture is None or capture.user_id != owner:
        return None
    if not await target_visible(session, user_id=owner, target_type="capture", target_id=capture_id, area_id=area):
        return {"items": [], "available": False, "has_more": False}
    statement = _claims(owner, area).join(ClaimEvidence, ClaimEvidence.claim_id == MemoryClaim.id).join(
        EvidenceSpan, EvidenceSpan.id == ClaimEvidence.span_id,
    ).join(EvidenceDocument, EvidenceDocument.id == EvidenceSpan.document_id).where(
        EvidenceDocument.capture_id == capture_id, EvidenceDocument.owner_user_id == owner,
        EvidenceDocument.is_superseded == False,
    ).distinct().order_by(MemoryClaim.learned_at.desc(), MemoryClaim.id).limit(101)
    rows = list((await session.execute(statement)).scalars())
    items = [claim_preview(claim) for claim in rows[:100] if await target_visible(
        session, user_id=owner, target_type="memory_claim", target_id=claim.id, area_id=area,
    )]
    return {"items": items, "available": True, "has_more": len(rows) > 100}


async def conversation_summaries(session: AsyncSession, *, owner: uuid.UUID, offset: int = 0) -> dict:
    first_message = select(ConversationTurn.content).where(
        ConversationTurn.conversation_id == Conversation.id, ConversationTurn.role == "user",
        ConversationTurn.retracted_at.is_(None),
    ).order_by(ConversationTurn.created_at, ConversationTurn.id).limit(1).correlate(Conversation).scalar_subquery()
    count = select(func.count(ConversationTurn.id)).where(
        ConversationTurn.conversation_id == Conversation.id, ConversationTurn.status == "completed",
        ConversationTurn.retracted_at.is_(None),
    ).correlate(Conversation).scalar_subquery()
    rows = (await session.execute(select(Conversation, first_message.label("title"), count.label("turn_count")).where(
        Conversation.owner_user_id == owner,
    ).order_by(Conversation.updated_at.desc(), Conversation.id).offset(offset).limit(31))).all()
    return {"items": [{**record.model_dump(mode="json"), "title": (title or "Conversation")[:120],
                       "turn_count": turn_count} for record, title, turn_count in rows[:30]],
            "next_offset": offset + 30 if len(rows) > 30 else None}


async def conversation_page(
    session: AsyncSession, *, owner: uuid.UUID, identifier: uuid.UUID, before: uuid.UUID | None = None,
) -> dict | None:
    conversation = await session.get(Conversation, identifier)
    if conversation is None or conversation.owner_user_id != owner:
        return None
    statement = select(ConversationTurn).where(
        ConversationTurn.conversation_id == identifier, ConversationTurn.status == "completed",
        ConversationTurn.retracted_at.is_(None),
    )
    if before:
        anchor = await session.get(ConversationTurn, before)
        if anchor is None or anchor.conversation_id != identifier:
            raise ValueError("Unknown conversation position")
        statement = statement.where(or_(ConversationTurn.created_at < anchor.created_at, and_(
            ConversationTurn.created_at == anchor.created_at, ConversationTurn.id < anchor.id,
        )))
    rows = list((await session.execute(statement.order_by(
        ConversationTurn.created_at.desc(), ConversationTurn.id.desc(),
    ).limit(51))).scalars())
    return {"conversation": conversation, "turns": list(reversed(rows[:50])),
            "next_before": str(rows[49].id) if len(rows) > 50 else None}
