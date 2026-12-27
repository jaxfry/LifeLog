"""Readable projections over shared memory; no additional memory store or model calls."""

import uuid
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import String, and_, cast, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.captures import Capture
from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.context import ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, Notification
from app.services.commitments import can_keep_as_memory
from app.services.context import (
    disclosure_clause,
    has_restrictions,
    scoped_targets_query,
    target_visible,
    visible_targets,
)
from app.services.situational_memory import inspect_situation, observation_time

OriginalKind = Literal["capture", "timeline", "event", "artifact_chunk", "evidence_span"]


async def selected_original(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID | None, kind: OriginalKind, identifier: uuid.UUID,
    visibility_prechecked: bool = False,
) -> dict | None:
    """Re-read one exact selection. Neither the UI nor the model supplies its text."""
    from app.models.ingest import Event
    from app.models.retrieval import SearchDocument

    if kind == "evidence_span":
        from app.services.question_recall import selected_file_passage

        return await selected_file_passage(session, owner, area, identifier)
    if not visibility_prechecked and not await target_visible(
        session, user_id=owner, area_id=area, target_type=kind, target_id=identifier,
    ):
        return None
    source = {"source_type": kind, "source_id": str(identifier)}
    if kind == "capture":
        record = await session.get(Capture, identifier)
        if not record or record.user_id != owner:
            return None
        content = record.text_content
        if not content:
            rows = (await session.execute(select(EvidenceSpan).join(
                EvidenceDocument, EvidenceDocument.id == EvidenceSpan.document_id,
            ).where(
                EvidenceDocument.capture_id == identifier, EvidenceDocument.owner_user_id == owner,
                EvidenceDocument.is_superseded == False, EvidenceDocument.source_file_id.is_not(None),
            ).order_by(EvidenceDocument.created_at, EvidenceSpan.sequence).limit(8))).scalars()
            for span in rows:
                if await target_visible(session, user_id=owner, area_id=area,
                                        target_type="evidence_span", target_id=span.id):
                    content = span.text
                    break
        if not content:
            return None
        return {**source, "title": record.intent or record.kind.title(), "content": content[:1500],
                "occurred_at": record.captured_at.isoformat()}
    document = await session.scalar(select(SearchDocument).where(
        SearchDocument.source_type == kind, SearchDocument.source_id == identifier,
        SearchDocument.owner_user_id == owner, SearchDocument.is_superseded == False,
    ).order_by(SearchDocument.version.desc()).limit(1))
    if document:
        return {**source, "title": (document.title or kind)[:160], "content": document.content[:1500],
                "occurred_at": document.occurred_at.isoformat() if document.occurred_at else None}
    if kind == "event":
        event = await session.get(Event, identifier)
        if event and not event.is_superseded and event.owner_user_id == owner:
            fields = ["title", "name", "subject", "text", "app", "window_title"]
            content = " · ".join(event.data[key] for key in fields if isinstance(event.data.get(key), str))
            return {**source, "title": event.event_type, "content": (content or event.event_type)[:1500],
                    "occurred_at": event.start_time.isoformat()}
    return None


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


async def _claims(
    session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None,
    *, brief: bool = False,
) -> Select:
    statement = select(MemoryClaim).where(
        MemoryClaim.owner_user_id == owner, MemoryClaim.invalidated_at.is_(None),
        MemoryClaim.reconciliation_status.notin_(["rejected", "superseded"]),
        MemoryClaim.data["statement"].as_string().is_not(None),
        # AMENDMENTS-1 §2/§4.3: unratified structure claims and
        # sensitive-tier structure claims never enter brief/grant recall.
        # (Structure claims normally carry no statement at all; this is
        # defence in depth for pre-amendment rows.)
        ~(
            (MemoryClaim.extractor == "inference")
            & (MemoryClaim.reconciliation_status != "accepted")
        ),
    )
    if brief:
        # Sensitive-tier structure is never briefed/granted (§4.3);
        # owner recall-on-ask (brief=False) may still answer it.
        statement = statement.where(
            MemoryClaim.data["sensitive_category"].as_string().is_(None)
        )
    # The disclosure CTE is a tautology when the owner has no restricted
    # policy in this scope; skip materializing it on every recall query.
    if await has_restrictions(session, owner, area):
        statement = statement.where(
            disclosure_clause(owner, "memory_claim", MemoryClaim.id, area))
    if area:
        statement = statement.where(MemoryClaim.id.in_(scoped_targets_query(
            area_id=area, user_id=owner, target_type="memory_claim",
        )))
    return statement


async def _visible_ids(
    session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None,
    kind: str, ids: list[uuid.UUID],
) -> set[uuid.UUID]:
    """Bulk ``target_visible`` for one kind (one lineage walk, not one per row)."""
    visible = await visible_targets(
        session, user_id=owner, targets=[(kind, i) for i in ids],
        area_ids=[area] if area is not None else None,
    )
    return {identifier for _kind, identifier in visible}


async def list_threads(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID | None = None,
    query: str = "", offset: int = 0, highlights: bool = False,
) -> dict:
    statement = await _claims(session, owner, area, brief=highlights)
    if query.strip():
        # Literal search, including old subjects. Opening this screen doesn't
        # spend inference/embedding budget or depend on provider availability.
        statement = statement.where(cast(MemoryClaim.data, String).icontains(query.strip(), autoescape=True))
    if highlights:
        return await _return_points(session, statement, owner, area)
    rows = list((await session.execute(statement.order_by(
        observation_time().desc(), MemoryClaim.id,
    ).offset(offset).limit(101))).scalars())
    more = len(rows) > 100
    grouped = {}
    visible = await _visible_ids(session, owner, area, "memory_claim",
                                 [claim.id for claim in rows[:100]])
    for claim in rows[:100]:
        if claim.id not in visible:
            continue
        item = claim_preview(claim)
        identifier = item["thread_id"]
        if identifier not in grouped:
            grouped[identifier] = {**item, "observation_count": 0}
        grouped[identifier]["observation_count"] += 1
    return {"items": list(grouped.values()), "next_offset": offset + 100 if more else None,
            "coverage": "Recent observations; search or load more to reach older subjects."}


def _reported_states(claim: MemoryClaim) -> dict[str, str]:
    if claim.modality not in {"asserted", "reported"} or claim.reconciliation_status == "conflicting":
        return {}
    return {state["property"]: state["value"] for state in claim.data.get("states", [])
            if state.get("temporal_scope") == "at_observation" and state.get("property") and state.get("value")}


async def _return_points(
    session: AsyncSession, statement: Select, owner: uuid.UUID, area: uuid.UUID | None,
) -> dict:
    """Surface changes across time without creating identities or new facts."""
    observed = observation_time()
    subject = MemoryClaim.data["subject"]
    # Bound repetition *before* taking a page. Only established subjects get
    # history. Name and context suppress duplicate previews, never link records.
    rank = func.row_number().over(partition_by=(
        MemoryClaim.subject_entity_id,
        func.lower(func.coalesce(subject["name"].as_string(), MemoryClaim.data["statement"].as_string())),
        func.lower(subject["context"].as_string()),
    ), order_by=(observed.desc(), MemoryClaim.id))
    ranked = statement.where(
        observed <= datetime.now(UTC).replace(tzinfo=None).isoformat(),
    ).with_only_columns(MemoryClaim.id, rank.label("position")).subquery()
    candidates = (await session.execute(select(MemoryClaim).join(
        ranked, ranked.c.id == MemoryClaim.id,
    ).where(ranked.c.position == 1).order_by(observed.desc(), MemoryClaim.id).limit(36))).scalars()
    cards = {}
    states = {}
    selected = set()
    candidates = list(candidates)
    visible = await _visible_ids(session, owner, area, "memory_claim",
                                 [claim.id for claim in candidates])
    for claim in candidates:
        identifier = thread_key(claim)
        if identifier in cards or claim.id not in visible:
            continue
        cards[identifier] = claim_preview(claim)
        if claim.data.get("worth_revisiting") is True:
            selected.add(identifier)
        states[identifier] = _reported_states(claim)
        if len(cards) == 12:
            break
    entities = [uuid.UUID(key.split(":")[1]) for key in cards if key.startswith("entity:")]
    if entities:
        rank = func.row_number().over(partition_by=MemoryClaim.subject_entity_id,
                                      order_by=(observed.desc(), MemoryClaim.id))
        history = (await _claims(session, owner, area)).where(
            MemoryClaim.subject_entity_id.in_(entities),
            observed <= datetime.now(UTC).replace(tzinfo=None).isoformat(),
        ).with_only_columns(MemoryClaim.id, rank.label("position")).subquery()
        prior = list((await session.execute(select(MemoryClaim).join(
            history, history.c.id == MemoryClaim.id,
        ).where(history.c.position <= 8).order_by(history.c.position))).scalars())
        prior_visible = await _visible_ids(session, owner, area, "memory_claim",
                                           [claim.id for claim in prior])
        for claim in prior:
            item = cards[thread_key(claim)]
            if "previous" in item or item["claim_id"] == str(claim.id):
                continue
            earlier = claim_preview(claim)
            if earlier["observed_at"] >= item["observed_at"] or earlier["statement"] == item["statement"]:
                continue
            if claim.id in prior_visible:
                item["previous"] = earlier
                previous = _reported_states(claim)
                for name, value in states[item["thread_id"]].items():
                    if name in previous and previous[name] != value:
                        item["change"] = {"property": name, "before": previous[name], "after": value}
                        break
    # Preserve chronology within each group and keep the latest report for each
    # subject, even when a previous report was selected for return.
    items = list(cards.values())
    if selected:
        items.sort(key=lambda item: item["thread_id"] not in selected)
    elif returning := next((item for item in items if item.get("previous")), None):
        items.remove(returning)
        items.insert(0, returning)
    return {"items": items[:4], "next_offset": None, "coverage": "Selected recent observations"}


async def _related_observations(
    session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None, observations: list[dict],
) -> list[dict]:
    """Co-mentioned in a visible original, without assuming the same identity."""
    spans = [uuid.UUID(source["span_id"]) for item in observations for source in item["evidence"]]
    if not spans:
        return []
    known = {uuid.UUID(item["claim_id"]) for item in observations}
    statement = (await _claims(session, owner, area)).join(
        ClaimEvidence, ClaimEvidence.claim_id == MemoryClaim.id).where(
        ClaimEvidence.span_id.in_(spans), MemoryClaim.id.notin_(known),
    ).distinct().order_by(MemoryClaim.learned_at.desc(), MemoryClaim.id).limit(24)
    related = {}
    rows = list((await session.execute(statement)).scalars())
    visible = await _visible_ids(session, owner, area, "memory_claim",
                                 [claim.id for claim in rows])
    for claim in rows:
        if claim.id in visible:
            related.setdefault(thread_key(claim), claim_preview(claim))
        if len(related) >= 6:
            break
    return list(related.values())


async def _attached_updates(
    session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None, observations: list[dict],
) -> list[dict]:
    """A user explicitly added these originals here. Keep that link even before any model runs."""
    visible = [item["claim_id"] for item in observations]
    represented = {source["capture_id"] for item in observations for source in item["evidence"]}
    statement = select(Capture).where(
        Capture.user_id == owner, Capture.source_connection_id.is_(None),
        Capture.context_hints["subject_claim_id"].as_string().in_(visible),
    )
    if await has_restrictions(session, owner, area):
        statement = statement.where(disclosure_clause(owner, "capture", Capture.id, area))
    rows = list((await session.execute(
        statement.order_by(Capture.captured_at.desc(), Capture.id).limit(25))).scalars())
    visible_captures = await _visible_ids(session, owner, area, "capture",
                                          [capture.id for capture in rows])
    updates = []
    for capture in rows:
        if str(capture.id) in represented or capture.id not in visible_captures:
            continue
        updates.append({"id": str(capture.id), "kind": capture.kind, "captured_at": capture.captured_at.isoformat(),
                        "text": (capture.text_content or "")[:1000]})
    return updates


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
        # EV: held work never renders by title in a thread view.
        from app.services.shared_device import surface_held_commitment_ids

        held_ids = await surface_held_commitment_ids(
            session, owner, list(records))
        for record in records:
            if record.id in held_ids:
                continue
            if await target_visible(session, user_id=owner, target_type="commitment",
                                    target_id=record.id, area_id=area):
                work.append({"id": str(record.id), "title": record.title, "status": record.status,
                             "due_at": record.due_at, "due_date": record.data.get("due_date"),
                             "date_precision": record.data.get("date_precision"),
                             "date_status": record.data.get("date_status"),
                             "date_flags": record.data.get("date_flags", []),
                             "date_candidates": record.data.get("date_candidates", [])})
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
    related = await _related_observations(session, owner, area, observations)
    updates = await _attached_updates(session, owner, area, observations)
    return {**result, "updates": updates, "related": related, "understanding": understanding,
            "thread_id": f"{kind}:{target}", "title": subject.get("name") or latest["statement"],
            "context": subject.get("context"), "subject_type": subject.get("type"),
            "identity_established": kind == "entity", "work": work}


async def separate_observation(
    session: AsyncSession, *, owner: uuid.UUID, claim_id: uuid.UUID, area: uuid.UUID | None,
) -> bool:
    from app.core.lifecycle_lock import lock_memory
    from app.services.subject_continuity import reject_subject_continuity

    await lock_memory(session, owner)
    claims = await _claims(session, owner, area)
    claim = await session.scalar(claims.where(MemoryClaim.id == claim_id).with_for_update())
    if not claim or not await target_visible(
        session, user_id=owner, target_type="memory_claim", target_id=claim_id, area_id=area,
    ):
        return False
    if claim.data.get("continuity_status") == "rejected" and not claim.subject_entity_id:
        return True
    return await reject_subject_continuity(session, owner_user_id=owner, claim_id=claim_id)


async def capture_understanding(
    session: AsyncSession, *, owner: uuid.UUID, capture_id: uuid.UUID, area: uuid.UUID | None = None,
) -> dict | None:
    capture = await session.get(Capture, capture_id)
    if capture is None or capture.user_id != owner:
        return None
    if not await target_visible(session, user_id=owner, target_type="capture", target_id=capture_id, area_id=area):
        return {"items": [], "available": False, "has_more": False}
    statement = (await _claims(session, owner, area)).join(
        ClaimEvidence, ClaimEvidence.claim_id == MemoryClaim.id).join(
        EvidenceSpan, EvidenceSpan.id == ClaimEvidence.span_id,
    ).join(EvidenceDocument, EvidenceDocument.id == EvidenceSpan.document_id).where(
        EvidenceDocument.capture_id == capture_id, EvidenceDocument.owner_user_id == owner,
        EvidenceDocument.is_superseded == False,
    ).distinct().order_by(MemoryClaim.learned_at.desc(), MemoryClaim.id).limit(101)
    rows = list((await session.execute(statement)).scalars())
    visible = await _visible_ids(session, owner, area, "memory_claim",
                                 [claim.id for claim in rows[:100]])
    items = [claim_preview(claim) for claim in rows[:100] if claim.id in visible]
    classification = capture.classification or {}
    intake = classification.get("intake") or []
    ids = {item["commitment_id"] for item in [*items, *intake] if item.get("commitment_id")}
    ids.update((classification.get("actions") or {}).get("commitment_ids", []))
    work = []
    if ids:
        records = list((await session.execute(select(Commitment).where(
            Commitment.owner_user_id == owner, Commitment.id.in_([uuid.UUID(key) for key in ids]),
        ).order_by(Commitment.id))).scalars())
        from app.services.reminder_reliability import REMINDER_KINDS, commitment_reminder_summary

        notices: dict[uuid.UUID, list[Notification]] = {}
        for notice in (await session.execute(select(Notification).where(
            Notification.owner_user_id == owner,
            Notification.commitment_id.in_([record.id for record in records]),
            Notification.kind.in_(REMINDER_KINDS),
        ))).scalars():
            notices.setdefault(notice.commitment_id, []).append(notice)
        # EV: held work never renders by title on a capture view.
        from app.services.shared_device import surface_held_commitment_ids

        held_ids = await surface_held_commitment_ids(session, owner, records)
        seen = set()
        for record in records:
            if record.id in held_ids or record.id in seen \
                    or not await target_visible(
                session, user_id=owner, target_type="commitment", target_id=record.id, area_id=area,
            ):
                continue
            seen.add(record.id)
            summary = commitment_reminder_summary(notices.get(record.id, []))
            work.append({"id": str(record.id), "title": record.title, "status": record.status,
                         "due_at": record.due_at, "due_date": record.data.get("due_date"),
                         "reminder_at": summary["scheduled_for"] if summary["state"] not in {
                             "none", "cancelled", "dismissed"} else None,
                         "reminder_state": summary["state"],
                         "reminder_message": summary["message"],
                         "kept_as_memory": bool(record.data.get("kept_as_memory")),
                         "can_keep_as_memory": can_keep_as_memory(record)})
    reviews = (await session.execute(select(ReviewItem.id).where(
        ReviewItem.user_id == owner, ReviewItem.capture_id == capture_id, ReviewItem.status == "pending",
    ))).scalars().all()
    return {"items": items, "available": True, "has_more": len(rows) > 100, "work": work,
            "reviews": [str(identifier) for identifier in reviews],
            "completion_unmatched": (classification.get("actions") or {}).get("completion_unmatched", False)
            or any(item.get("status") == "completion_unmatched" for item in intake)}


async def conversation_summaries(
    session: AsyncSession, *, owner: uuid.UUID, offset: int = 0, home: bool = False,
) -> dict:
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
        *([Conversation.memory_mode == "contribute", Conversation.area_id.is_(None),
           Conversation.memory_mode_changed_at.is_(None)] if home else []),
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
