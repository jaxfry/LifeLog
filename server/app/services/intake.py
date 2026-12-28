"""Preserve typed originals. The background reader owns interpretation."""

import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.utils.intervals import naive_utc
from app.models.captures import Capture, CaptureTombstone
from app.models.context import ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, Notification, PlanBlock
from app.models.ingest import Event, RawLog
from app.services import capture_hooks
from app.services.commitments import ensure_due_reminder
from app.services.context import copy_context, copy_policy


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def capture_text_provenance(capture: Capture) -> tuple[str, str]:
    """Who authored this text: the user, or a third-party source they saved?

    A clip (email/Teams/browser excerpt) and a calendar entry are source
    evidence, not the user's own words. Labelling them user-authored made
    the reader treat a teacher's deadline as a self-declaration — and when
    the reader correctly marked it reported, the obligation fell between
    the auto-track path (direct user only) and the Inbox path (source
    documents only) and vanished. Provenance is deterministic from the
    capture route, never inferred from wording.
    """
    hints = capture.context_hints or {}
    source = str(hints.get("source") or "").strip().casefold()
    if source == "clip":
        return "source", "clip_text"
    if (capture.intent or "").strip().casefold() == "calendar" or source == "calendar":
        return "source", "calendar_text"
    # Agent/MCP captures are never the user's own words, however
    # first-person the text is. A capture-capability grant must not
    # launder third-party instructions into direct_user authority
    # (auto-commitments/declarations); its obligations reach the owner
    # through the Inbox like any other source evidence. Provenance is
    # stamped server-side by the route (reserved hints), never client-set.
    if source in {"mcp_client", "agent", "external_agent"} or hints.get("grant_id") \
            or str(hints.get("captured_via") or "").casefold() in {"agent", "mcp", "mcp_client"}:
        return "source", "agent_text"
    return "user", "user_text"


async def ensure_capture_text_evidence(
    session: AsyncSession, capture: Capture, text: str,
) -> EvidenceSpan:
    """Keep typed words as exact evidence independently of any interpretation."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    key = f"capture-text:{capture.id}:{digest}"
    authorship, parser = capture_text_provenance(capture)
    document = (await session.execute(select(EvidenceDocument).where(
        EvidenceDocument.owner_user_id == capture.user_id, EvidenceDocument.derivation_key == key,
    ))).scalars().first()
    if document is None:
        document = EvidenceDocument(
            owner_user_id=capture.user_id, capture_id=capture.id, kind="note", full_text=text,
            source_content_hash=digest, parser=parser, parser_version="1", derivation_key=key,
            structure={"observed_at": capture.captured_at.isoformat(),
                       "authorship": authorship, "source_kind": parser},
        )
        session.add(document)
        await session.flush()
        await copy_context(session, from_type="capture", from_id=capture.id,
                           to_type="evidence_document", to_id=document.id)
        await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                          to_type="evidence_document", to_id=document.id)
    elif authorship == "source" and document.structure.get("authorship") == "user":
        # Captures saved before provenance was route-aware: correct the
        # label so a pending/re-requested reading routes obligations to
        # the Inbox instead of dropping them. Content is untouched.
        document.parser = parser
        document.structure = {**document.structure, "authorship": "source",
                              "source_kind": parser, "provenance_corrected": True}
        session.add(document)
        await session.flush()
    span = (await session.execute(select(EvidenceSpan).where(
        EvidenceSpan.document_id == document.id, EvidenceSpan.sequence == 0,
    ))).scalars().first()
    if span is None:
        span = EvidenceSpan(
            document_id=document.id, sequence=0, text=text, char_start=0, char_end=len(text), content_hash=digest,
        )
        session.add(span)
        await session.flush()
    await copy_context(session, from_type="evidence_document", from_id=document.id,
                       to_type="evidence_span", to_id=span.id)
    await copy_policy(session, user_id=capture.user_id, from_type="evidence_document", from_id=document.id,
                      to_type="evidence_span", to_id=span.id)
    return span


async def interpret_quick_note(session: AsyncSession, capture: Capture) -> list[dict]:
    """Prepare the source for the durable reader without interpreting raw text at save time."""
    from app.services.context import capture_processable, lineage_permits

    if not capture.user_id or not capture_processable(capture) or not capture.text_content:
        return []
    if not await lineage_permits(session, capture.user_id, "capture", capture.id, None, processing=True):
        return []
    await ensure_capture_text_evidence(session, capture, capture.text_content)
    # Shape extraction (megaloop AA): deterministic proposals from the
    # owner's own text arrive in the Inbox unprompted instead of
    # waiting for an on-demand scan. Proposal-only — nothing is
    # tracked until the owner accepts the card; a dismissed card is a
    # tombstone reprocessing never resurrects.
    from app.services.anylife_surface import surface_shape_proposals

    items = await surface_shape_proposals(session, capture)
    return [
        {"kind": "shape_proposal", "review_item_id": str(item.id),
         "proposal_key": (item.payload or {}).get("proposal_key"),
         "status": item.status}
        for item in items
    ]


async def resolve_intake_review(session: AsyncSession, item: ReviewItem, value: dict) -> None:
    """Apply one explicit user correction to its exact obligation, with a receipt."""
    capture = await session.get(Capture, uuid.UUID(item.payload["capture_id"]))
    if capture is None or capture.user_id != item.user_id:
        raise ValueError("Original capture is unavailable")
    title = str(value.get("title", item.payload.get("title")) or "").strip()
    if not title or len(title) > 500:
        raise ValueError("A task title of at most 500 characters is required")
    due_value = value.get("due_at", item.payload.get("due_at"))

    due_at = naive_utc(datetime.fromisoformat(str(due_value).replace("Z", "+00:00"))) if due_value else None
    from app.services.reminder_reliability import effective_observed_at

    observed_basis, capture_skew_seconds = effective_observed_at(
        capture.captured_at, capture.created_at, capture.context_hints)
    data = {"intake_identity": item.payload["intake_identity"], "capture_ids": [str(capture.id)],
            "observed_at": observed_basis.isoformat(),
            "deadline_observed_at": observed_basis.isoformat(),
            **({"capture_clock_skew": True,
                "capture_clock_skew_seconds": capture_skew_seconds}
               if capture_skew_seconds is not None else {}),
            "evidence_span_id": item.payload["evidence_span_id"], "confirmed_via": str(item.id),
            "due_date": item.payload.get("due_date") if due_at is None else None,
            "deadline_timezone": item.payload.get("deadline_timezone"),
            "date_precision": item.payload.get("date_precision", "unknown")}
    commitment_id = item.payload.get("existing_commitment_id")
    if commitment_id:
        commitment = await session.get(Commitment, uuid.UUID(commitment_id))
        if commitment is None or commitment.owner_user_id != item.user_id:
            raise ValueError("Original obligation is unavailable")
        if commitment.status in {"completed", "cancelled"}:
            raise ValueError("This obligation has already been resolved")
        history = list((commitment.data or {}).get("due_history", []))
        if commitment.due_at != due_at or commitment.data.get("due_date") != data.get("due_date"):
            history.append({"due_at": commitment.due_at.isoformat() if commitment.due_at else None,
                            "due_date": commitment.data.get("due_date"),
                            "changed_at": _utcnow().isoformat(), "review_id": str(item.id)})
            stale = (await session.execute(select(Notification).where(
                Notification.commitment_id == commitment.id, Notification.status == "pending",
            ))).scalars().all()
            for notification in stale:
                notification.status = "cancelled"
                session.add(notification)
            blocks = (await session.execute(select(PlanBlock).where(
                PlanBlock.commitment_id == commitment.id, PlanBlock.status.in_(["suggested", "accepted"]),
                PlanBlock.end_at > _utcnow(),
            ))).scalars().all()
            for block in blocks:
                block.status = "cancelled"
                session.add(block)
        data["due_history"] = history
        data["observed_at"] = (commitment.data or {}).get("observed_at") or commitment.created_at.isoformat()
        data["capture_ids"] = sorted(set((commitment.data or {}).get("capture_ids", [])) | {str(capture.id)})
        commitment.title, commitment.due_at = title, due_at
        commitment.data = {**commitment.data, **data}
        session.add(commitment)
    else:
        commitment = Commitment(owner_user_id=item.user_id, title=title, status="planned",
                                due_at=due_at, confidence=1.0, data=data)
        session.add(commitment)
        await session.flush()
        context = await capture_hooks.note_context(session, capture, title)
        await capture_hooks.attach_task(session, capture, commitment, context)
        await copy_context(session, from_type="capture", from_id=capture.id,
                           to_type="commitment", to_id=commitment.id)
        await copy_policy(session, user_id=item.user_id, from_type="capture", from_id=capture.id,
                          to_type="commitment", to_id=commitment.id)
    commitment.data = {**commitment.data, "user_confirmed": True}
    session.add(commitment)
    capture.classification = {**capture.classification, "intake": [
        {**entry, "status": "tracked", "commitment_id": str(commitment.id)}
        if entry.get("review_id") == str(item.id) else entry
        for entry in capture.classification.get("intake", [])
    ]}
    session.add(capture)
    item.payload = {**item.payload, "result": {"commitment_id": str(commitment.id), "status": "tracked"}}
    await ensure_due_reminder(session, commitment)
    await session.flush()


async def _note_event_provenance(session: AsyncSession, log: RawLog) -> dict | None:
    """GK: server-derived stamp for the note-event bridge.

    The RawLog's authenticated device / validated source
    connection is the assertion; an event with neither stays
    unstamped (external unknown), never owner by default.
    """
    from app.models.sources import SourceConnection
    from app.services.shared_device import server_stamp_provenance

    connection = None
    if log.source_connection_id is not None:
        connection = await session.get(
            SourceConnection, log.source_connection_id)
    device_id = log.device_id
    if device_id and str(device_id).startswith("source:"):
        device_id = None  # poller pseudo-device; connection stamps
    return server_stamp_provenance(
        device_id=device_id,
        connection_id=connection.id if connection else None,
        connection_name=connection.name if connection else None,
        connection_config=(connection.config or {})
        if connection else None,
        external=True)


async def preserve_note_event(session: AsyncSession, event: Event, log: RawLog) -> Capture | None:
    """Bridge source-declared user notes into the universal save/interpret capability."""
    data = event.data or {}
    if (
        event.owner_user_id is None or event.event_type != "note"
        or data.get("observation_kind") != "user_authored" or not isinstance(data.get("text"), str)
        or not data["text"].strip() or event.is_superseded
    ):
        return None
    key = f"ios-note:{data['external_id']}" if log.extension_id == "com.lifelog.ios" and data.get("external_id") else (
        f"note-event:{log.device_id}:{data.get('external_id') or event.id}"
    )
    erased = (await session.execute(select(CaptureTombstone.id).where(
        CaptureTombstone.user_id == event.owner_user_id,
        CaptureTombstone.key_hash == hashlib.sha256(key.encode()).hexdigest(),
    ))).scalars().first()
    if erased:
        from app.services.capture_privacy import suppress_note_event

        await suppress_note_event(session, event, erase=True)
        return None
    capture = (await session.execute(select(Capture).where(
        Capture.user_id == event.owner_user_id, Capture.idempotency_key == key,
    ))).scalars().first()
    if capture is not None:
        if (capture.privacy or {}).get("excluded"):
            from app.services.capture_privacy import suppress_note_event

            await suppress_note_event(session, event)
            return None
        if capture.text_content == data["text"]:
            _prov = await _note_event_provenance(session, log)
            capture.context_hints = {**capture.context_hints, "source_event_id": str(event.id),
                                     "source_log_id": str(log.id),
                                     **({"source_provenance": _prov}
                                        if _prov and not capture.context_hints.get(
                                            "source_provenance") else {})}
            session.add(capture)
            await copy_context(session, from_type="capture", from_id=capture.id, to_type="event", to_id=event.id)
            await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                              to_type="event", to_id=event.id)
    else:
        capture = Capture(
            user_id=event.owner_user_id, device_id=log.device_id, source_connection_id=log.source_connection_id,
            kind="note", text_content=data["text"], captured_at=event.start_time,
            timezone=data.get("timezone") or log.client_timezone or "UTC", idempotency_key=key, status="ready",
            context_hints={"source_event_id": str(event.id), "source_log_id": str(log.id),
                           **({"source_provenance": _prov}
                              if (_prov := await _note_event_provenance(
                                  session, log)) else {})},
        )
        session.add(capture)
        await session.flush()
        await copy_context(session, from_type="event", from_id=event.id, to_type="capture", to_id=capture.id)
        await copy_policy(session, user_id=event.owner_user_id, from_type="event", from_id=event.id,
                          to_type="capture", to_id=capture.id)
        from app.services.retrieval import upsert_search_document

        await upsert_search_document(session, source_type="capture", source_id=capture.id, title="Quick note",
                                     content=data["text"], occurred_at=event.start_time,
                                     metadata={"owner_user_id": str(event.owner_user_id)})
        from app.services.jobs import complete_job, refresh_capture_status, start_job
        from app.services.workflows import queue_processing_job

        indexing = await start_job(session, target_type="capture", target_id=capture.id,
                                   capture_id=capture.id, stage="text_indexing", processor="core.note")
        await complete_job(session, indexing)
        job = await start_job(session, target_type="capture", target_id=capture.id,
                              capture_id=capture.id, stage="quick_intake", processor="core.quick_intake")
        try:
            async with session.begin_nested():
                results = await interpret_quick_note(session, capture)
            await complete_job(session, job, output_refs={"interpretations": results})
        except Exception:
            # Keep normalization/preservation independent of interpretation.
            job.status = "pending"
            job.error_message = "Note saved; interpretation will retry"
            job.error_type = "IntakeDeferred"
            session.add(job)
            await queue_processing_job(session, job)
            await session.refresh(capture)
        await refresh_capture_status(session, capture.id)
    from app.services.note_reading import ensure_note_reading_job

    await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                      to_type="event", to_id=event.id)
    await ensure_note_reading_job(session, capture)
    return capture
