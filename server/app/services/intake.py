"""Interpret explicit quick notes without turning ordinary memories into chores.

This is a base Capability. Course lookup is a School lens; generic reminders use
the same commitments. Deterministic explicit intent can be accepted immediately.
Unclear consequential intent produces one stable decision, not repeated prompts.
"""

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.utils.intervals import naive_utc
from app.models.auth import User
from app.models.captures import Capture, CaptureTombstone
from app.models.context import MemoryPolicy, ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, Notification, PlanBlock
from app.models.ingest import Event, RawLog
from app.services import capture_hooks
from app.services.commitments import ensure_due_reminder
from app.services.context import copy_context, copy_policy
from app.services.date_phrases import resolve_obligation_deadline
from app.services.inbox import upsert_review_item

_TASK = re.compile(
    r"\b(homework|hw|worksheet|assignment|lab|quiz|test|exam|study|remind me to|remember to|need to|todo)\b", re.I
)
_DUE = re.compile(r"\b(?:due|by)\s+(.+)$", re.I)
_DATE = re.compile(
    r"\b(?:next\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tomorrow|"
    r"mon|tue|wed|thu|fri|sat|sun)\b.*$", re.I
)
_UNCERTAIN = re.compile(r"\b(maybe|might|probably|not sure|example|hypothetical|cancelled|canceled)\b|\?", re.I)
_NEGATED = re.compile(r"\b(?:no|not|don't|do not|already|finished|completed|done|submitted)\b", re.I)
_ACTION = re.compile(
    r"^(?:[\w ]{1,40}:\s*)?(?:finish|complete|submit|send|call|pay|book|buy|schedule|review|read|practice)\b", re.I
)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _key(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _observation_time(record: Commitment, *, deadline: bool = False) -> datetime:
    data = record.data or {}
    value = (data.get("deadline_observed_at") if deadline else None) or data.get("observed_at")
    try:
        return naive_utc(datetime.fromisoformat(str(value))) if value else record.created_at
    except ValueError:
        return record.created_at


async def ensure_capture_text_evidence(
    session: AsyncSession, capture: Capture, text: str,
) -> EvidenceSpan:
    """Keep typed words as exact evidence independently of any interpretation."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    key = f"capture-text:{capture.id}:{digest}"
    document = (await session.execute(select(EvidenceDocument).where(
        EvidenceDocument.owner_user_id == capture.user_id, EvidenceDocument.derivation_key == key,
    ))).scalars().first()
    if document is None:
        document = EvidenceDocument(
            owner_user_id=capture.user_id, capture_id=capture.id, kind="note", full_text=text,
            source_content_hash=digest, parser="user_text", parser_version="1", derivation_key=key,
            structure={"observed_at": capture.captured_at.isoformat(), "authorship": "user"},
        )
        session.add(document)
        await session.flush()
        await copy_context(session, from_type="capture", from_id=capture.id,
                           to_type="evidence_document", to_id=document.id)
        await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                          to_type="evidence_document", to_id=document.id)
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
    """Optional deterministic fast path for explicit task/declaration statements.

    This is not the final interpretation. General meaning is handled by the
    versioned ``note_reading`` pipeline; this scanner only keeps immediate
    commitments and declarations responsive.
    """
    from app.services.context import capture_processable

    if not capture_processable(capture):
        return []
    if (
        capture.user_id is None or (capture.privacy or {}).get("excluded")
        or (capture.privacy or {}).get("process") is False
    ):
        return []
    from app.core.lifecycle_lock import lock_memory
    from app.services.commitments import action_policy

    await lock_memory(session, capture.user_id)
    activation = await action_policy(session, capture.user_id)
    if activation == "off":
        return [{"status": "saved_memory", "reason": "Automatic note actions are off"}]
    text = capture.text_content or ""
    if not text.strip():
        return []
    # Serialize obligation deduplication for an owner on PostgreSQL.
    # NO KEY UPDATE serializes reconciliation while allowing the KEY SHARE
    # locks acquired by concurrent capture/evidence foreign-key inserts.
    await session.execute(select(User.id).where(User.id == capture.user_id).with_for_update(key_share=True))
    span = await ensure_capture_text_evidence(session, capture, text)
    now = _utcnow()
    historical = capture.captured_at < now - timedelta(days=90)
    results = []
    for line in text.splitlines():
        line = line.strip().lstrip("-* ")
        completion = re.match(r"^(?:i\s+)?(?:finished|completed|done with)\s+(.+)$", line, re.I)
        if completion is None:
            completion = re.match(r"^(.+?)\s+(?:is|are)\s+(?:finished|completed|done)[.!]?$", line, re.I)
        if completion:
            if historical:
                continue
            target = _key(completion.group(1))
            active = list((await session.execute(select(Commitment).where(
                Commitment.owner_user_id == capture.user_id, Commitment.status.in_(["planned", "in_progress"]),
            ))).scalars())
            matched = [record for record in active if (_key(record.title) == target or (
                len(target.split()) >= 2 and _key(record.title).startswith(target + " ")
            )) and _observation_time(record) <= capture.captured_at]
            if len(matched) == 1:
                record = matched[0]
                from app.services.commitments import record_outcome

                record_outcome(record, "finished", capture.captured_at)
                record.updated_at = _utcnow()
                record.data = {**record.data, "completion_capture_id": str(capture.id),
                               "completion_evidence_span_id": str(span.id), "completion_origin": "user_report"}
                session.add(record)
                pending = (await session.execute(select(Notification).where(
                    Notification.commitment_id == record.id, Notification.status == "pending",
                ))).scalars().all()
                for notification in pending:
                    if record.status == "completed":
                        notification.status = "cancelled"
                    session.add(notification)
                blocks = (await session.execute(select(PlanBlock).where(
                    PlanBlock.commitment_id == record.id, PlanBlock.status.in_(["suggested", "accepted"]),
                    PlanBlock.end_at > _utcnow(),
                ))).scalars().all()
                for block in blocks:
                    block.status = "cancelled"
                    session.add(block)
                results.append({"status": "marked_completed", "commitment_id": str(record.id),
                                "submission_verified": False})
            else:
                results.append({"status": "completion_unmatched", "target": completion.group(1),
                                "reason": "No unique active task matched; nothing was marked completed"})
            continue
        declared = re.match(
            r"^(?:remember that\s+|actually[,:]?\s+)?(?:i (?:now )?prefer\s+|my goal is\s+|i decided\s+)(.+)$",
            line, re.I,
        )
        if declared:
            if historical:
                continue
            from app.models.planning import PlanningProfile
            from app.services.assistant_context import declare_user_context

            kind = "preference" if re.search(r"\bprefer\b", line, re.I) else (
                "goal" if re.search(r"\bgoal\b", line, re.I) else "decision"
            )
            block = re.search(
                r"\b(\d+)\s*[- ]?\s*(?:minute|min)\s+(?:study|focus)\s+(?:blocks?|sessions?)\b", line, re.I
            )
            context_key = (
                "study_block_minutes" if block else hashlib.sha256(declared.group(1).encode()).hexdigest()[:24]
            )
            if not block:
                from app.services.assistant_context import resolve_declaration_key

                context_key = await resolve_declaration_key(session, capture.user_id, kind, line, context_key)
            record = await declare_user_context(
                session, owner_user_id=capture.user_id, kind=kind, key=context_key, content=line,
                source_capture_id=capture.id,
                observed_at=capture.captured_at,
                visibility="private" if (capture.privacy or {}).get("visibility") == "private" else "global",
            )
            policy = (await session.execute(select(MemoryPolicy).where(
                MemoryPolicy.user_id == capture.user_id, MemoryPolicy.target_type == "capture",
                MemoryPolicy.target_id == capture.id,
            ))).scalars().first()
            if (
                record.is_current and record.visibility == "global" and block
                and (policy is None or policy.visibility == "global") and 5 <= int(block.group(1)) <= 120
            ):
                profile = (await session.execute(select(PlanningProfile).where(
                    PlanningProfile.owner_user_id == capture.user_id,
                ))).scalars().first()
                profile = profile or PlanningProfile(owner_user_id=capture.user_id, timezone=capture.timezone or "UTC")
                profile.data = {**profile.data, "block_preference_context_id": str(record.id),
                                "block_preference_baseline": profile.data.get(
                                    "block_preference_baseline", profile.preferred_block_minutes
                                )}
                profile.preferred_block_minutes = [int(block.group(1))]
                profile.updated_at = _utcnow()
                session.add(profile)
            results.append({"status": "remembered", "context_id": str(record.id), "kind": kind,
                            "key": record.key, "revision": record.revision})
            continue
        if re.match(
            r"^(?:idea|thought|journal|we discussed|we learned|we talked about|i learned|i finished|yesterday|"
            r"i(?:'m| am) (?:building|designing)|i (?:love|hate|like))\b", line, re.I,
        ):
            continue
        if re.search(r"\b(?:was|were|enjoyed|learned|discussed)\b", line, re.I) and not _DUE.search(line):
            continue
        line = re.sub(r"^(?:don't|do not) forget(?: to)?\s+", "Remember to ", line, flags=re.I)
        line = re.sub(r"^(?:the )?teacher said(?: (?:we|i) (?:have|need))? to\s+", "", line, flags=re.I)
        context = await capture_hooks.note_context(session, capture, line)
        task_cue = bool(_TASK.search(line) or _ACTION.search(line) or (
            context.task_cue
        ))
        due_match = _DUE.search(line) or (_DATE.search(line) if task_cue else None)
        if (
            due_match is not None and due_match.re is _DUE and not task_cue
            and line[due_match.start():].lower().startswith("by ")
            and not re.match(
                r"^(?:finish|complete|submit|send|call|pay|book|buy|schedule|review|read|practice)\b", line, re.I
            )
        ):
            continue
        if not line or (not task_cue and due_match is None):
            continue
        if _NEGATED.search(line):
            # Mentioning completed work is a memory, not permission to fabricate
            # a completion receipt or create another task.
            continue
        due_phrase = (
            (due_match.group(1) if due_match.re is _DUE else due_match.group()).strip(" .") if due_match else None
        )
        timezone_name = capture.timezone
        if not timezone_name:
            from app.models.planning import PlanningProfile

            profile = (await session.execute(select(PlanningProfile).where(
                PlanningProfile.owner_user_id == capture.user_id,
            ))).scalars().first()
            timezone_name = profile.timezone if profile else (context.timezone or "UTC")
        due_at, due_date, precision = resolve_obligation_deadline(
            due_phrase, observed_at=capture.captured_at, timezone_name=timezone_name,
        )
        # Old imports do not establish today's outstanding work, but an explicit
        # future obligation still matters even if its announcement arrived late.
        if historical and (due_at is None or due_at < now) and (due_date is None or due_date < now.date().isoformat()):
            continue
        title = (line[:due_match.start()] if due_match else line).strip(" :,-.")
        title = re.sub(r"\s+(?:is|are|was|were|will\s+be|on)$", "", title, flags=re.I)
        title = re.sub(r"^(?:remind me to|remember to|need to|todo)\s*:?\s*", "", title, flags=re.I)
        if not title:
            continue
        identity_text = f"{capture.user_id}:{context.key}:{_key(title)}"
        identity = hashlib.sha256(identity_text.encode()).hexdigest()
        existing = (await session.execute(select(Commitment).where(
            Commitment.owner_user_id == capture.user_id,
            Commitment.data["intake_identity"].as_string() == identity,
        ).order_by((Commitment.due_at == due_at).desc().nulls_last(),
                   Commitment.created_at.desc(), Commitment.id.desc()))).scalars().first()
        if existing is None:
            from app.services.commitments import matching_capture_commitments

            matches = await matching_capture_commitments(session, capture=capture, title=title)
            if len(matches) == 1:
                existing = matches[0]
        if existing is not None and existing.status in {"completed", "cancelled"}:
            if due_at and existing.due_at and due_at > existing.due_at and due_at >= capture.captured_at:
                # A later explicitly dated occurrence can be new recurring work.
                existing = None
            else:
                results.append({"title": existing.title, "status": "already_resolved",
                                "commitment_id": str(existing.id)})
                continue
        ambiguous = (activation == "review" or bool(_UNCERTAIN.search(line))
                     or (due_phrase is not None and precision == "unknown"))
        if existing is not None and (existing.due_at != due_at or existing.data.get("due_date") != due_date) and (
            capture.captured_at < _observation_time(existing, deadline=True)
        ):
            results.append({"title": existing.title, "status": "saved_older_task_observation",
                            "commitment_id": str(existing.id)})
            continue
        if existing is not None and (existing.due_at != due_at or existing.data.get("due_date") != due_date):
            ambiguous = True
        if ambiguous:
            revision = due_at.isoformat() if due_at else _key(due_phrase or "unknown")
            review_id = uuid.uuid5(uuid.NAMESPACE_URL, f"lifelog:intake:{identity}:{revision}")
            item = await upsert_review_item(
                session, user_id=capture.user_id, kind="proposed_action", source_type="quick_intake",
                source_id=review_id, title=f"Clarify: {title}", summary=line, consequential=True,
                capture_id=capture.id,
                payload={"capture_id": str(capture.id), "evidence_span_id": str(span.id),
                         "existing_commitment_id": str(existing.id) if existing else None,
                         "original_due_phrase": due_phrase, "reason": "Uncertain or changed task details",
                         "title": title, "due_at": due_at.isoformat() if due_at else None,
                         "due_date": due_date, "deadline_timezone": timezone_name, "date_precision": precision,
                         "context": context.data, "context_key": context.key, "intake_identity": identity},
                choices=[{"id": "accept", "label": "Track this"}, {"id": "reject", "label": "Keep as a note"}],
            )
            results.append({"title": title, "status": "needs_review" if item.status == "pending" else "decided",
                            "review_id": str(item.id)})
            continue
        if existing is not None:
            if not existing.data.get("capture_ids") and not existing.data.get("auto_activated"):
                results.append({"title": existing.title, "status": "already_tracked",
                                "commitment_id": str(existing.id)})
                continue
            sources = set((existing.data or {}).get("capture_ids", [])) | {str(capture.id)}
            existing.data = {**existing.data, "capture_ids": sorted(sources)}
            session.add(existing)
            results.append({"title": existing.title, "status": "already_tracked", "commitment_id": str(existing.id)})
            continue
        data = {"intake_identity": identity, "capture_ids": [str(capture.id)],
                "identity_scope": context.key,
                "evidence_span_id": str(span.id), "original_due_phrase": due_phrase,
                "date_precision": precision, "due_date": due_date, "deadline_timezone": timezone_name,
                "observed_at": capture.captured_at.isoformat(),
                "deadline_observed_at": capture.captured_at.isoformat(), "source": "user_capture"}
        commitment = Commitment(owner_user_id=capture.user_id, title=title, due_at=due_at,
                                status="planned", confidence=1.0, data=data)
        session.add(commitment)
        await session.flush()
        await capture_hooks.attach_task(session, capture, commitment, context)
        await ensure_due_reminder(session, commitment)
        commitment.data = {**commitment.data, **data}
        await copy_context(session, from_type="capture", from_id=capture.id,
                           to_type="commitment", to_id=commitment.id)
        await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                          to_type="commitment", to_id=commitment.id)
        from app.services.reading_memory import link_reading_claims_to_commitment

        await link_reading_claims_to_commitment(session, commitment)
        results.append({"title": title, "status": "tracked", "commitment_id": str(commitment.id)})
    if not results:
        results = [{"status": "saved_historical_memory" if historical else "saved_memory", "reason": (
            "Historical original preserved; no current obligation identified" if historical
            else "No explicit task or declaration recognized"
        )}]
    capture.classification = {**(capture.classification or {}), "intake": results}
    await copy_context(session, from_type="capture", from_id=capture.id,
                       to_type="evidence_document", to_id=span.document_id)
    await copy_context(session, from_type="evidence_document", from_id=span.document_id,
                       to_type="evidence_span", to_id=span.id)
    await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                      to_type="evidence_span", to_id=span.id)
    capture.updated_at = _utcnow()
    session.add(capture)
    await session.flush()
    return results


async def resolve_intake_review(session: AsyncSession, item: ReviewItem, value: dict) -> None:
    """Apply one explicit user correction to its exact obligation, with a receipt."""
    capture = await session.get(Capture, uuid.UUID(item.payload["capture_id"]))
    if capture is None or capture.user_id != item.user_id:
        raise ValueError("Original capture is unavailable")
    title = str(value.get("title", item.payload.get("title")) or "").strip()
    if not title or len(title) > 500:
        raise ValueError("A task title of at most 500 characters is required")
    due_value = value.get("due_at", item.payload.get("due_at"))
    from app.core.utils.intervals import naive_utc

    due_at = naive_utc(datetime.fromisoformat(str(due_value).replace("Z", "+00:00"))) if due_value else None
    data = {"intake_identity": item.payload["intake_identity"], "capture_ids": [str(capture.id)],
            "observed_at": capture.captured_at.isoformat(),
            "deadline_observed_at": capture.captured_at.isoformat(),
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
    item.payload = {**item.payload, "result": {"commitment_id": str(commitment.id), "status": "tracked"}}
    await ensure_due_reminder(session, commitment)
    await session.flush()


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
            capture.context_hints = {**capture.context_hints, "source_event_id": str(event.id),
                                     "source_log_id": str(log.id)}
            session.add(capture)
            await copy_context(session, from_type="capture", from_id=capture.id, to_type="event", to_id=event.id)
            await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                              to_type="event", to_id=event.id)
    else:
        capture = Capture(
            user_id=event.owner_user_id, device_id=log.device_id, source_connection_id=log.source_connection_id,
            kind="note", text_content=data["text"], captured_at=event.start_time,
            timezone=data.get("timezone") or log.client_timezone or "UTC", idempotency_key=key, status="ready",
            context_hints={"source_event_id": str(event.id), "source_log_id": str(log.id)},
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
