"""Model-proposed answers, grounded in two separately authorized originals.

Only the background reader interprets meaning. Reads and feedback resolve exact
ranges against current sources. Neither operation runs a model or infers a link.
"""

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.lifecycle_lock import lock_memory
from app.models.attention import QuestionEvidence, QuestionLinkDecision
from app.models.captures import Capture, CaptureArtifact
from app.models.context import ContextLink
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import FileAttachment
from app.models.ingest import Event, RawLog
from app.models.intelligence import DerivationRun, MemoryReading
from app.services.attention import AttentionLevel, get_attention_settings
from app.services.context import file_processable, lineage_permits, target_visible

Kind = Literal["note", "file", "calendar", "event"]
Choice = Literal["keep", "dismiss", "undo"]


class AnswerProposal(BaseModel):
    question_span_id: uuid.UUID
    question_quote: str = Field(min_length=1, max_length=1000)
    answer_span_id: uuid.UUID
    answer_quote: str = Field(min_length=1, max_length=1200)


@dataclass(frozen=True)
class Source:
    span: EvidenceSpan
    kind: Kind
    identifier: uuid.UUID
    capture: uuid.UUID | None
    occurred: datetime
    received: datetime
    authored: bool


async def _source(
    session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None, span_id: uuid.UUID,
) -> Source | None:
    span = await session.get(EvidenceSpan, span_id, populate_existing=True)
    doc = await session.get(EvidenceDocument, span.document_id, populate_existing=True) if span else None
    if not doc or doc.owner_user_id != owner or doc.is_superseded:
        return None
    if not await target_visible(session, user_id=owner, area_id=area, target_type="evidence_span", target_id=span_id):
        return None
    if not await lineage_permits(session, owner, "evidence_document", doc.id, area):
        return None
    if doc.capture_id:
        capture = await session.get(Capture, doc.capture_id, populate_existing=True)
        if not capture or capture.user_id != owner or not await target_visible(
            session, user_id=owner, target_type="capture", target_id=capture.id, area_id=area,
        ):
            return None
        if doc.parser == "user_text" and capture.text_content == doc.full_text:
            return Source(span, "note", capture.id, capture.id, capture.captured_at, capture.created_at, True)
        if not doc.source_file_id or doc.parser == "core.document_context":
            return None
        linked = await session.scalar(select(CaptureArtifact.id).join(
            FileAttachment, FileAttachment.id == CaptureArtifact.file_id,
        ).where(CaptureArtifact.capture_id == capture.id, CaptureArtifact.file_id == doc.source_file_id,
                FileAttachment.owner_user_id == owner))
        if (not linked or not await file_processable(session, doc.source_file_id)
                or not await lineage_permits(session, owner, "file_attachment", doc.source_file_id, area)):
            return None
        authored = (doc.structure.get("authorship") == "user"
                    and doc.structure.get("authority_basis") == "capture_intent")
        return Source(span, "file", span.id, capture.id, capture.captured_at, span.created_at, authored)
    if doc.source_event_id:
        event = await session.get(Event, doc.source_event_id, populate_existing=True)
        if not event or event.owner_user_id != owner or event.is_superseded or not await target_visible(
            session, user_id=owner, target_type="event", target_id=event.id, area_id=area,
        ):
            return None
        log = await session.get(RawLog, event.source_log_id, populate_existing=True)
        if not log or log.owner_user_id not in {owner, None}:
            return None
        scheduled = event.event_type in {"calendar", "calendar_event"}
        data = event.data or {}
        if scheduled and (data.get("all_day") or data.get("allDay") or data.get("cancelled") or data.get("canceled")
                          or str(data.get("status")).casefold() in {"canceled", "cancelled", "tentative"}):
            return None
        from app.services.incremental import event_evidence_text

        if (event_evidence_text(event) != doc.full_text
                or doc.structure.get("observed_at") != event.start_time.isoformat()):
            return None
        return Source(span, "calendar" if scheduled else "event", event.id, None,
                      event.start_time, event.created_at, False)
    return None


async def selected_file_passage(
    session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None, identifier: uuid.UUID,
) -> dict | None:
    source = await _source(session, owner, area, identifier)
    if not source or source.kind != "file":
        return None
    page = source.span.page_number
    return {"source_type": "evidence_span", "source_id": str(identifier), "capture_id": str(source.capture),
            "title": f"Document · p. {page}" if page else "File passage",
            "content": source.span.text[:4096], "occurred_at": source.occurred.isoformat()}


def _digest(*values: object) -> str:
    return hashlib.sha256("\0".join(map(str, values)).encode()).hexdigest()


def _token(question: Source, text: str, answer: Source | None, quote: str) -> str:
    if not answer:
        return _digest(question.capture, text, question.occurred)
    return _digest(question.capture, text, question.occurred, answer.kind, answer.identifier, answer.occurred, quote)


def _query(owner: uuid.UUID, area: uuid.UUID | None) -> Select:
    return select(QuestionEvidence).join(DerivationRun, DerivationRun.id == QuestionEvidence.run_id).where(
        QuestionEvidence.owner_user_id == owner, DerivationRun.owner_user_id == owner,
        DerivationRun.status == "completed",
        or_(QuestionEvidence.area_id.is_(None), QuestionEvidence.area_id == area),
    )


async def recall_context(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID | None, known: list[dict],
    disclosed: dict[uuid.UUID, list[str]], dependencies: set[tuple[str, uuid.UUID]],
) -> list[dict]:
    """Expose citable ranges from hybrid retrieval plus a bounded set of prior questions."""
    ids = {uuid.UUID(item["reading_id"]) for item in known}
    if ids:
        spans = dict((await session.execute(select(MemoryReading.id, MemoryReading.evidence_span_id).where(
            MemoryReading.id.in_(ids), MemoryReading.owner_user_id == owner, MemoryReading.is_superseded == False,
        ))).all())
        for item in known:
            span_id = spans.get(uuid.UUID(item["reading_id"]))
            if span_id and item.get("quote"):
                item["span_id"] = str(span_id)
                disclosed.setdefault(span_id, []).append(item["quote"])
    # Keep recent questions and reserve room for older, distinct topics.
    # Repeated templates (e.g. many numbered items) should not crowd out
    # an unrelated question. Only the reader may decide what answers it.
    rows = (await session.execute(_query(owner, area).join(
        EvidenceSpan, EvidenceSpan.id == QuestionEvidence.question_span_id,
    ).join(EvidenceDocument, EvidenceDocument.id == EvidenceSpan.document_id).where(
        QuestionEvidence.answer_span_id.is_(None), EvidenceDocument.owner_user_id == owner,
        EvidenceDocument.is_superseded == False,
    ).add_columns(func.substr(EvidenceSpan.text, QuestionEvidence.question_start + 1,
                              QuestionEvidence.question_end - QuestionEvidence.question_start)).order_by(
        QuestionEvidence.created_at.desc(), QuestionEvidence.id,
    ).limit(96))).all()
    diverse, repeated = [], []
    patterns: set[str] = set()
    for row, phrase in rows:
        pattern = re.sub(r"\d+", "#", " ".join(phrase.casefold().split()))
        (repeated if pattern in patterns else diverse).append(row)
        patterns.add(pattern)
    # Order within each group stays chronological (newest first).
    candidates = [*diverse[:12], *sorted([*diverse[12:], *repeated], key=lambda q: q.created_at, reverse=True)]
    questions = []
    remaining = 3000
    for row in candidates[:32]:
        if row.question_end - row.question_start > remaining:
            continue
        source = await _source(session, owner, area, row.question_span_id)
        if not source or not source.authored or source.capture != row.question_id:
            continue
        text = source.span.text[row.question_start:row.question_end]
        if row.token != _token(source, text, None, ""):
            continue
        questions.append({"span_id": str(source.span.id), "quote": text, "asked_at": source.occurred.isoformat()})
        disclosed.setdefault(source.span.id, []).append(text)
        dependencies.add(("evidence_span", source.span.id))
        remaining -= len(text)
        if len(questions) == 16 or remaining <= 0:
            break
    return questions


async def publish(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID | None, run_id: uuid.UUID,
    current: set[uuid.UUID], disclosed: dict[uuid.UUID, list[str]],
    questions: list[tuple[uuid.UUID, str]], answers: list[AnswerProposal],
) -> tuple[int, int]:
    """Only publish citations shown to the reader, anchored in this batch."""
    cache = {}

    async def resolve(identifier: uuid.UUID, text: str) -> Source | None:
        if not text.strip() or not any(text in shown for shown in disclosed.get(identifier, [])):
            return None
        if identifier not in cache:
            cache[identifier] = await _source(session, owner, area, identifier)
        source = cache[identifier]
        return source if source and text in source.span.text else None

    proposed = [(q, text, None, "") for q, text in questions]
    proposed.extend((a.question_span_id, a.question_quote, a.answer_span_id, a.answer_quote) for a in answers)
    accepted = rejected = 0
    seen = set()
    for qid, text, aid, quote in proposed:
        if qid not in current and aid not in current:
            rejected += 1
            continue
        question = await resolve(qid, text)
        answer = await resolve(aid, quote) if aid else None
        if not question or not question.authored or not question.capture or (aid and not answer):
            rejected += 1
            continue
        if answer and (text == quote or (qid == aid and (text in quote or quote in text))):
            rejected += 1
            continue
        token = _token(question, text, answer, quote)
        identity = _digest(area, token)
        if identity in seen:
            continue
        seen.add(identity)
        existing = await session.scalar(select(QuestionEvidence).where(
            QuestionEvidence.owner_user_id == owner, QuestionEvidence.identity == identity,
        ))
        start = question.span.text.index(text)
        answer_start = answer.span.text.index(quote) if answer else None
        row = existing or QuestionEvidence(owner_user_id=owner, identity=identity, token=token, area_id=area)
        row.question_id, row.question_span_id, row.run_id = question.capture, qid, run_id
        row.question_start, row.question_end = start, start + len(text)
        row.answer_span_id = aid
        row.answer_capture_id = answer.capture if answer else None
        row.answer_start = answer_start
        row.answer_end = answer_start + len(quote) if answer else None
        session.add(row)
        accepted += int(bool(answer))
    return accepted, rejected


async def _resolve(
    session: AsyncSession, owner: uuid.UUID, area: uuid.UUID | None, row: QuestionEvidence,
    cache: dict[uuid.UUID, Source | None],
) -> dict | None:
    for identifier in (row.question_span_id, row.answer_span_id):
        if identifier and identifier not in cache:
            cache[identifier] = await _source(session, owner, area, identifier)
    q = cache.get(row.question_span_id)
    a = cache.get(row.answer_span_id)
    if not q or not q.authored or q.capture != row.question_id or (row.answer_span_id and not a):
        return None
    question = q.span.text[row.question_start:row.question_end]
    quote = a.span.text[row.answer_start:row.answer_end] if a else ""
    if row.token != _token(q, question, a, quote):
        return None
    if not a:
        return {"open_question": question}
    return {
        "question_id": str(q.capture), "question": question, "asked_at": q.occurred,
        "token": row.token, "choice": None, "kind": a.kind, "source_id": str(a.identifier), "quote": quote,
        "capture_id": str(a.capture) if a.capture else None, "occurred_at": a.occurred, "received_at": a.received,
        "page": a.span.page_number, "seconds": a.span.start_seconds,
    }


def explicit_notes(owner: uuid.UUID, area: uuid.UUID) -> Select:
    """An inferred area or a caption is insufficient consent for an external reader."""
    return select(Capture.id).join(ContextLink, ContextLink.target_id == Capture.id).where(
        Capture.user_id == owner, Capture.kind == "note", Capture.source_connection_id.is_(None),
        Capture.context_hints["source_event_id"].as_string().is_(None),
        ContextLink.target_type == "capture", ContextLink.life_area_id == area, ContextLink.source == "user",
    )


async def pending_note_pair(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID, question_id: uuid.UUID,
) -> dict | None:
    """Resolve at most one unambiguous suggestion for a selected question note."""
    notes = explicit_notes(owner, area)
    decisions = select(QuestionLinkDecision.token).where(QuestionLinkDecision.owner_user_id == owner)
    kept = decisions.where(QuestionLinkDecision.question_id == question_id, QuestionLinkDecision.choice == "keep")
    statement = _query(owner, area).where(
        QuestionEvidence.question_id == question_id, QuestionEvidence.question_id.in_(notes),
        QuestionEvidence.answer_capture_id.in_(notes), QuestionEvidence.answer_capture_id != question_id,
        QuestionEvidence.token.notin_(decisions), ~kept.exists(),
    )
    # Stay quiet on overflow instead of selecting a winner from incomplete evidence.
    rows = (await session.scalars(statement.limit(5))).all()
    if len(rows) > 4:
        return None
    cache = {}
    matches = {}
    for row in rows:
        item = await _resolve(session, owner, area, row, cache)
        if item and item["kind"] == "note" and item["capture_id"] == str(row.answer_capture_id):
            matches[row.token] = item
    return next(iter(matches.values())) if len(matches) == 1 else None


async def question_links(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID | None, capture_id: uuid.UUID | None,
    kept: bool = False,
) -> dict:
    if not kept and not capture_id and (await get_attention_settings(session, owner)).level == AttentionLevel.OFF:
        return {"items": [], "more_questions_count": 0}
    decision = QuestionLinkDecision
    saved = _query(owner, area).add_columns(decision.updated_at).join(
        decision, (decision.token == QuestionEvidence.token) & (decision.owner_user_id == owner),
    ).where(decision.choice == "keep").order_by(decision.updated_at.desc())
    pending = _query(owner, area).where(QuestionEvidence.answer_span_id.is_not(None))
    if capture_id:
        pending = pending.where(or_(QuestionEvidence.question_id == capture_id,
                                    QuestionEvidence.answer_capture_id == capture_id))
    else:
        since = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=14)
        pending = pending.where(QuestionEvidence.created_at >= since)
    matches = []
    cache = {}
    if not kept:
        rows = await session.scalars(pending.where(~QuestionEvidence.token.in_(select(decision.token).where(
            decision.owner_user_id == owner,
        ))).order_by(QuestionEvidence.created_at.desc(), QuestionEvidence.id).limit(24))
        for row in rows:
            if item := await _resolve(session, owner, area, row, cache):
                matches.append(item)
        ids = {uuid.UUID(item["question_id"]) for item in matches}
        if capture_id:
            ids.add(capture_id)
        saved = saved.where(or_(QuestionEvidence.question_id.in_(ids),
                                 QuestionEvidence.answer_capture_id == capture_id if capture_id else False))
    answered = {}
    for row, when in await session.execute(saved.limit(24)):
        if item := await _resolve(session, owner, area, row, cache):
            answered.setdefault((item["question_id"], item["question"]), {**item, "choice": "keep", "kept_at": when})
    if kept:
        return {"items": list(answered.values())[:5]}
    actionable_keys: set[tuple[str, str]] = set()
    if capture_id is None:
        for match in matches:
            mkey = (match["question_id"], match["question"])
            prev = answered.get(mkey)
            if prev is None or (
                match["received_at"] > prev["kept_at"]
                and match["occurred_at"] > prev["occurred_at"]
                and match["quote"] != prev["quote"]
            ):
                actionable_keys.add(mkey)
    items = []
    for item in sorted(matches, key=lambda m: m["received_at"], reverse=True):
        key = (item["question_id"], item["question"])
        if previous := answered.get(key):
            if (not items and item["received_at"] > previous["kept_at"]
                    and item["occurred_at"] > previous["occurred_at"]
                    and item["quote"] != previous["quote"]):
                if capture_id is None:
                    return {
                        "items": [item],
                        "previous": previous,
                        "more_questions_count": len(actionable_keys - {key}),
                    }
                return {"items": [item], "previous": previous}
            continue
        if items and (key != (items[0]["question_id"], items[0]["question"])
                      or (item["quote"], item["occurred_at"]) == (items[0]["quote"], items[0]["occurred_at"])):
            continue
        items.append(item)
        if len(items) == 2:
            break
    if capture_id and not items:
        for item in answered.values():
            if str(capture_id) in (item["question_id"], item["capture_id"]):
                return {"items": [item]}
        rows = await session.scalars(_query(owner, area).where(
            QuestionEvidence.question_id == capture_id, QuestionEvidence.answer_span_id.is_(None),
        ).order_by(QuestionEvidence.created_at.desc()).limit(4))
        for row in rows:
            if item := await _resolve(session, owner, area, row, cache):
                return {"items": [], **item}
    if capture_id is None:
        shown_key = {(items[0]["question_id"], items[0]["question"])} if items else set()
        return {"items": items, "more_questions_count": len(actionable_keys - shown_key)}
    return {"items": items}


async def decide_link(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID | None, question_id: uuid.UUID,
    source: tuple[Kind, uuid.UUID], token: str, choice: Choice,
) -> bool:
    await lock_memory(session, owner)
    rows = await session.scalars(_query(owner, area).where(
        QuestionEvidence.question_id == question_id, QuestionEvidence.token == token,
        QuestionEvidence.answer_span_id.is_not(None),
    ))
    kind, identifier = source
    for row in rows:
        item = await _resolve(session, owner, area, row, {})
        if item and item["kind"] == kind and item["source_id"] == str(identifier):
            break
    else:
        return False
    decision = await session.scalar(select(QuestionLinkDecision).where(
        QuestionLinkDecision.owner_user_id == owner, QuestionLinkDecision.token == token,
    ))
    if choice == "undo":
        if decision:
            await session.delete(decision)
        return True
    if decision and decision.choice == choice:
        return True
    if not decision:
        decision = QuestionLinkDecision(
            owner_user_id=owner, question_id=question_id, token=token,
            note_id=identifier if kind == "note" else None,
            span_id=identifier if kind == "file" else None,
            event_id=identifier if kind in {"calendar", "event"} else None,
        )
    decision.choice = choice
    decision.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(decision)
    return True
