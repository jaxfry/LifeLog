"""Owner-scoped capture erasure across originals, evidence, and derived projections."""

import hashlib
import json
import uuid
from pathlib import Path

from sqlalchemy import delete, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.accounting import AIUsage
from app.models.assistant_context import UserContext
from app.models.captures import Capture, CaptureArtifact, CaptureTombstone, ProcessingJob, UploadSession, WorkflowOutbox
from app.models.claims import ClaimEvidence, EntityMention, EntityResolutionDecision, FactEvidence, MemoryClaim
from app.models.context import ContextLink, MemoryPolicy, ReviewDecision, ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import (
    Commitment,
    CommitmentProgress,
    ContentChunk,
    FileAttachment,
    MemoryProposal,
    Notification,
    PlanBlock,
)
from app.models.ingest import Event, RawLog
from app.models.intelligence import (
    DerivationAttempt,
    DerivationRun,
    DirtyScope,
    MemoryDependency,
    MemoryReading,
)
from app.models.kernel import Measurement, Relation
from app.models.planning import WorkBreakdownItem, WorkSession
from app.models.retrieval import EmbeddingRecord, ProcessingFailure, SearchDocument
from app.services import capture_hooks


async def suppress_note_source(session: AsyncSession, capture: Capture, *, erase: bool = False) -> set[uuid.UUID]:
    """Suppress the compatibility Event too, so replay cannot resurrect a deleted note."""
    value = (capture.context_hints or {}).get("source_event_id")
    if not value:
        return set()
    try:
        event = await session.get(Event, uuid.UUID(str(value)))
    except ValueError:
        return set()
    if event is None or event.owner_user_id != capture.user_id or event.event_type != "note":
        return set()
    return await suppress_note_event(session, event, erase=erase)


_TEXT_KEYS = frozenset({"text", "body", "content", "note", "title", "summary"})


def _scrub_raw_payload(value, *, external_id, text, erase: bool):
    """Redact one note from a raw payload of any extension shape.

    FINAL-c7 finding 9: this used to rewrite only ``com.lifelog.ios``
    batches, so a non-iOS note's full text survived its own forget in
    ``RawLog.payload``. Matching records (by id/external_id) lose their
    text fields on erase and gain an exclusion marker either way;
    exact copies of the note text anywhere else in the payload are
    redacted on erase. Sibling records are untouched. Payload/ingest
    hashes are retained deliberately: they are what makes re-ingesting
    the same batch dedup onto this scrubbed row instead of resurrecting
    the text (disclosed in the delete report).
    """
    if isinstance(value, dict):
        record_id = value.get("id", value.get("external_id"))
        if external_id is not None and record_id == external_id:
            rewritten = {}
            for key, item in value.items():
                if erase and key in _TEXT_KEYS:
                    continue
                if key == "data" and isinstance(item, dict):
                    rewritten[key] = (
                        {"_lifelog_excluded": True} if erase
                        else {**item, "_lifelog_excluded": True}
                    )
                else:
                    rewritten[key] = _scrub_raw_payload(
                        item, external_id=external_id, text=text, erase=erase)
            if "data" not in rewritten:
                rewritten["_lifelog_excluded"] = True
            return rewritten
        return {
            key: _scrub_raw_payload(
                item, external_id=external_id, text=text, erase=erase)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _scrub_raw_payload(item, external_id=external_id, text=text,
                               erase=erase)
            for item in value
        ]
    if erase and text and isinstance(value, str) and text in value:
        return value.replace(text, "[forgotten]")
    return value


async def suppress_note_event(session: AsyncSession, event: Event, *, erase: bool = False) -> set[uuid.UUID]:
    """Remove a note from normalization and its source batch without discarding other signals."""
    external_id = (event.data or {}).get("external_id")
    text = (event.data or {}).get("text")
    event.is_superseded = True
    await session.execute(update(Relation).where(Relation.source_event_id == event.id).values(is_superseded=True))
    if erase:
        event.data = {"capture_erased": True}
    session.add(event)
    raw = await session.get(RawLog, event.source_log_id)
    if raw is not None:
        raw.payload = _scrub_raw_payload(
            raw.payload or {}, external_id=external_id,
            text=text if isinstance(text, str) else None, erase=erase)
        session.add(raw)
    return {event.id}


async def capture_commitments(session: AsyncSession, capture: Capture) -> list[Commitment]:
    """Exact source ids only; similarity is never sufficient for erasure."""
    records = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
    ))).scalars().all()
    return [record for record in records if str(capture.id) in (
        (record.data or {}).get("capture_ids", []) + (record.data or {}).get("excluded_capture_ids", [])
    )]


async def exclude_capture_intake(session: AsyncSession, capture: Capture) -> None:
    from app.services.memory_dependencies import invalidate

    await invalidate(session, capture.user_id, {("capture", capture.id)})
    from app.services.assistant_context import retire_user_context
    from app.services.attention import remove_attention_sources
    from app.services.context import set_policy
    from app.services.reading_memory import supersede_reading_claims

    readings = (await session.execute(select(MemoryReading).where(
        MemoryReading.owner_user_id == capture.user_id,
        MemoryReading.capture_id == capture.id,
    ))).scalars().all()
    reading_ids = {reading.id for reading in readings}
    claims = (await session.execute(select(MemoryClaim).where(
        MemoryClaim.owner_user_id == capture.user_id,
        MemoryClaim.data["reading_id"].as_string().in_([str(value) for value in reading_ids]),
    ))).scalars().all() if reading_ids else []
    for reading in readings:
        await supersede_reading_claims(session, reading)
        reading.is_superseded = True
        reading.status = "superseded"
        session.add(reading)
    targets = [("memory_reading", reading.id) for reading in readings]
    targets.extend(("memory_claim", claim.id) for claim in claims)
    for target_type, target_id in targets:
        await set_policy(session, capture.user_id, target_type, target_id,
                         visibility="private", sensitivity="excluded",
                         reason="Source capture excluded from recall")
    if targets:
        await session.execute(update(SearchDocument).where(
            SearchDocument.owner_user_id == capture.user_id,
            SearchDocument.source_id.in_([target_id for _, target_id in targets]),
        ).values(is_superseded=True))
    await remove_attention_sources(session, capture.user_id, {claim.id for claim in claims})

    for record in (await session.execute(select(UserContext).where(
        UserContext.source_capture_id == capture.id, UserContext.owner_user_id == capture.user_id,
        UserContext.is_current == True,
    ))).scalars():
        await retire_user_context(session, record)
    event_ids = await suppress_note_source(session, capture)
    if event_ids:
        for document in (await session.execute(select(SearchDocument).where(
            SearchDocument.owner_user_id == capture.user_id, SearchDocument.source_id.in_(event_ids),
        ))).scalars():
            document.is_superseded = True
            session.add(document)
    for record in await capture_commitments(session, capture):
        remaining = [value for value in record.data.get("capture_ids", []) if value != str(capture.id)]
        record.data = {**record.data, "capture_ids": remaining, "excluded_capture_ids": sorted(
            set(record.data.get("excluded_capture_ids", [])) | {str(capture.id)}
        )}
        if not remaining:
            record.status = "cancelled"
            for model in (Notification, PlanBlock):
                for child in (await session.execute(select(model).where(model.commitment_id == record.id))).scalars():
                    if child.status in {"pending", "suggested", "accepted"}:
                        child.status = "cancelled"
                        session.add(child)
        session.add(record)


# Materialized commitments the owner accepted (or finished). Provenance is
# not ownership: deleting the source photo must not silently delete these.
ACCEPTED_COMMITMENT_STATUSES = frozenset({"planned", "in_progress", "completed"})


def _is_accepted(record: Commitment) -> bool:
    """Accepted = materialized and not merely auto-activated unconfirmed."""
    if record.status not in ACCEPTED_COMMITMENT_STATUSES:
        return False
    data = record.data or {}
    return bool(
        data.get("user_confirmed") or data.get("confirmed_via")
        or not data.get("auto_activated")
    )


async def erase_capture(
    session: AsyncSession,
    *,
    capture: Capture,
    owner_user_id: uuid.UUID,
    cascade_commitments: bool = False,
) -> tuple[list[Path], dict]:
    """Erase a capture and its derived projections; report what happened.

    Accepted commitments sourced from this capture are preserved and
    detached by default (``source_deleted`` provenance note, reminders
    intact); shared-source commitments keep their remaining sources.
    Sole-source suggested commitments are deleted. Only an explicit
    ``cascade_commitments=True`` (full forget) deletes accepted ones.
    Conversation copies of the forgotten content are scrubbed either way.
    """
    if capture.user_id != owner_user_id:
        raise ValueError("Capture not found")
    report: dict = {
        "deleted_capture_id": str(capture.id),
        "cascade_commitments": cascade_commitments,
        "commitments_preserved": 0,
        "commitments_deleted": 0,
        "preserved_commitment_ids": [],
        "deleted_commitment_ids": [],
        "conversation_turns_scrubbed": 0,
    }
    from app.services.cache import invalidate_cache
    from app.services.memory_dependencies import descendant_targets, invalidate

    # Snapshot unaccepted work before invalidation wipes it: deleting a
    # photo must report the pending obligations it takes with it, by
    # title, not silently delete them behind zeroed scrub counts.
    descendants = await descendant_targets(
        session, owner_user_id, {("capture", capture.id)})
    descendant_ids = {identifier for _kind, identifier in descendants}
    pending_items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_user_id,
        ReviewItem.status == "pending",
        or_(ReviewItem.capture_id == capture.id,
            ReviewItem.id.in_([identifier for kind, identifier in descendants
                               if kind == "review_item"] or [capture.id])),
    ))).scalars())
    report["pending_review_items_deleted"] = len(pending_items)
    report["pending_review_item_titles"] = [item.title for item in pending_items]
    report["pending_review_item_ids"] = sorted(str(item.id) for item in pending_items)
    pre_search_documents = len(list((await session.execute(
        select(SearchDocument.id).where(
            SearchDocument.owner_user_id == owner_user_id,
            SearchDocument.source_id.in_(list(descendant_ids)),
        ))).scalars()))
    pre_claim_ids = {identifier for kind, identifier in descendants
                     if kind == "memory_claim"}
    pre_claim_ids.update((await session.execute(select(MemoryClaim.id).where(
        MemoryClaim.owner_user_id == owner_user_id,
        MemoryClaim.data["capture_id"].as_string() == str(capture.id),
    ))).scalars())

    await invalidate(session, owner_user_id, {("capture", capture.id)})
    await invalidate_cache()
    if capture.idempotency_key:
        key_hash = hashlib.sha256(capture.idempotency_key.encode()).hexdigest()
        existing = (await session.execute(select(CaptureTombstone).where(
            CaptureTombstone.user_id == owner_user_id, CaptureTombstone.key_hash == key_hash,
        ))).scalars().first()
        if existing is None:
            session.add(CaptureTombstone(user_id=owner_user_id, key_hash=key_hash))
    event_ids = await suppress_note_source(session, capture, erase=True)
    intake_commitments = await capture_commitments(session, capture)
    sole_intake_ids: list[uuid.UUID] = []
    preserved_ids: set[uuid.UUID] = set()
    deleted_titles: list[str] = []

    def _detach(record: Commitment, remaining: list) -> None:
        from datetime import UTC, datetime

        excluded = [
            value for value in record.data.get("excluded_capture_ids", [])
            if value != str(capture.id)
        ]
        data = {**record.data, "capture_ids": remaining,
                "excluded_capture_ids": excluded, "evidence_span_id": None}
        if not remaining:
            data["source_deleted"] = True
            data["source_deleted_at"] = datetime.now(UTC).replace(
                tzinfo=None,
            ).isoformat()
            data["provenance_note"] = (
                "Source capture deleted; accepted commitment preserved."
            )
        record.data = data
        if record.source_file_id is not None:
            record.source_file_id = None
        if record.source_chunk_id is not None:
            record.source_chunk_id = None
        session.add(record)
        preserved_ids.add(record.id)

    for record in intake_commitments:
        remaining = [
            value for value in record.data.get("capture_ids", [])
            if value != str(capture.id)
        ]
        if remaining:
            _detach(record, remaining)  # shared source: always preserved
        elif cascade_commitments or not _is_accepted(record):
            sole_intake_ids.append(record.id)
            deleted_titles.append(record.title)
        else:
            _detach(record, [])  # accepted work survives its photo
    file_ids = list(
        (
            await session.execute(
                select(CaptureArtifact.file_id).where(CaptureArtifact.capture_id == capture.id)
            )
        ).scalars().all()
    )
    attachments = list(
        (
            await session.execute(
                select(FileAttachment).where(
                    FileAttachment.id.in_(file_ids),
                    FileAttachment.owner_user_id == owner_user_id,
                )
            )
        ).scalars().all()
    ) if file_ids else []
    # Shared content-addressed blobs (finding 9): an attachment still
    # linked from another capture is that capture's original too --
    # erasing this capture must not delete it, its chunks, or its
    # evidence. Likewise a blob whose stored_path is referenced by a
    # surviving attachment row is retained by cleanup's refcount; both
    # retentions are counted in the report, never silent.
    shared_file_ids = set(
        (
            await session.execute(
                select(CaptureArtifact.file_id).where(
                    CaptureArtifact.file_id.in_(file_ids),
                    CaptureArtifact.capture_id != capture.id,
                )
            )
        ).scalars().all()
    ) if file_ids else set()
    deletable_file_ids = [fid for fid in file_ids if fid not in shared_file_ids]
    deletable_attachments = [
        item for item in attachments if item.id not in shared_file_ids
    ]
    retained_blob_paths = {
        item.stored_path for item in attachments if item.id in shared_file_ids
    }
    if deletable_attachments:
        surviving_paths = set(
            (
                await session.execute(
                    select(FileAttachment.stored_path).where(
                        FileAttachment.stored_path.in_(
                            [item.stored_path for item in deletable_attachments]),
                        FileAttachment.id.notin_(
                            [item.id for item in deletable_attachments]),
                    )
                )
            ).scalars().all()
        )
        retained_blob_paths |= surviving_paths
    report["shared_blobs_retained"] = len(retained_blob_paths)
    chunk_ids = list(
        (
            await session.execute(select(ContentChunk.id).where(
                ContentChunk.file_id.in_(deletable_file_ids)))
        ).scalars().all()
    ) if deletable_file_ids else []
    documents = list(
        (
            await session.execute(
                select(EvidenceDocument).where(
                    EvidenceDocument.owner_user_id == owner_user_id,
                    or_(
                        EvidenceDocument.capture_id == capture.id,
                        EvidenceDocument.source_file_id.in_(deletable_file_ids) if deletable_file_ids else False,
                    ),
                )
            )
        ).scalars().all()
    )
    document_ids = [item.id for item in documents]
    span_ids = list(
        (
            await session.execute(select(EvidenceSpan.id).where(EvidenceSpan.document_id.in_(document_ids)))
        ).scalars().all()
    ) if document_ids else []
    file_commitments = list(
        (
            await session.execute(
                select(Commitment).where(
                    Commitment.owner_user_id == owner_user_id,
                    or_(
                        Commitment.source_file_id.in_(file_ids) if file_ids else False,
                        Commitment.source_chunk_id.in_(chunk_ids) if chunk_ids else False,
                    ),
                )
            )
        ).scalars().all()
    ) if file_ids or chunk_ids else []
    commitment_ids = list(sole_intake_ids)
    for record in file_commitments:
        if record.id in preserved_ids or record.id in commitment_ids:
            if record.id in preserved_ids:
                _detach(record, list(record.data.get("capture_ids", [])))
            continue
        remaining = [
            value for value in record.data.get("capture_ids", [])
            if value != str(capture.id)
        ]
        if remaining or (not cascade_commitments and _is_accepted(record)):
            _detach(record, remaining)
        else:
            commitment_ids.append(record.id)
            deleted_titles.append(record.title)
    domain_targets: dict[str, set[uuid.UUID]] = {}
    for observer in capture_hooks.observers:
        targets = await observer.erase(session, capture, set(span_ids), set(commitment_ids))
        for target_type, ids in targets.items():
            domain_targets.setdefault(target_type, set()).update(ids)
    domain_ids = set().union(*domain_targets.values()) if domain_targets else set()
    summary_ids = domain_targets.get("memory_summary", set())

    mention_ids = list(
        (
            await session.execute(select(EntityMention.id).where(EntityMention.span_id.in_(span_ids)))
        ).scalars().all()
    ) if span_ids else []
    claim_ids = set(
        (
            await session.execute(select(ClaimEvidence.claim_id).where(ClaimEvidence.span_id.in_(span_ids)))
        ).scalars().all()
    ) if span_ids else set()
    if mention_ids:
        claim_ids.update(
            (
                await session.execute(
                    select(MemoryClaim.id).where(
                        or_(
                            MemoryClaim.subject_mention_id.in_(mention_ids),
                            MemoryClaim.object_mention_id.in_(mention_ids),
                        )
                    )
                )
            ).scalars().all()
        )
    claim_id_list = list(claim_ids)
    reading_ids = set((await session.execute(select(MemoryReading.id).where(
        MemoryReading.owner_user_id == owner_user_id,
        MemoryReading.capture_id == capture.id,
    ))).scalars().all())
    if claim_id_list:
        from app.services.attention import remove_attention_sources

        await remove_attention_sources(session, owner_user_id, set(claim_id_list))

    # Forget residue: chat turns quoting this capture (or its exact text /
    # canary tokens) are derived copies — scrub them in this transaction,
    # preserving unrelated conversation. Needles are collected before any
    # deletion; preserved commitments keep their search projection.
    from app.services.conversation_scrub import (
        distinctive_needles,
        scrub_derived_copies,
    )

    needle_texts: list[str | None] = [capture.text_content, capture.intent]
    needle_texts.extend(deleted_titles)
    if span_ids:
        needle_texts.extend((await session.execute(
            select(EvidenceSpan.text).where(EvidenceSpan.id.in_(span_ids))
        )).scalars().all())
    if claim_id_list:
        for claim in (await session.execute(select(MemoryClaim).where(
            MemoryClaim.id.in_(claim_id_list),
        ))).scalars():
            data = claim.data or {}
            needle_texts.extend([
                data.get("quote"), data.get("statement"),
                (data.get("proposed_action") or {}).get("title"),
            ])
    needles = distinctive_needles(needle_texts) | {str(capture.id)}
    scrub_counts = await scrub_derived_copies(
        session, owner_user_id, needles=needles,
        preserve_search_source_ids=preserved_ids,
    )
    report.update(scrub_counts)

    proposal_ids = list(
        (
            await session.execute(select(MemoryProposal.id).where(MemoryProposal.file_id.in_(deletable_file_ids)))
        ).scalars().all()
    ) if file_ids else []
    all_source_ids = {
        capture.id, *event_ids, *deletable_file_ids, *chunk_ids, *document_ids, *span_ids,
        *summary_ids, *proposal_ids, *domain_ids,
        *reading_ids, *claim_ids, *mention_ids,
    }
    review_ids = list(
        (
            await session.execute(
                select(ReviewItem.id).where(
                    ReviewItem.user_id == owner_user_id,
                    or_(ReviewItem.capture_id == capture.id, ReviewItem.source_id.in_(list(all_source_ids))),
                )
            )
        ).scalars().all()
    )

    search_ids = list(
        (
            await session.execute(
                select(SearchDocument.id).where(
                    SearchDocument.owner_user_id == owner_user_id,
                    SearchDocument.source_id.in_(list(all_source_ids)),
                )
            )
        ).scalars().all()
    )
    job_ids = list(
        (
            await session.execute(select(ProcessingJob.id).where(ProcessingJob.capture_id == capture.id))
        ).scalars().all()
    )
    run_ids = list(
        (
            await session.execute(
                select(DerivationRun.id).where(
                    DerivationRun.owner_user_id == owner_user_id,
                    DerivationRun.target_id.in_(list(all_source_ids | domain_ids)),
                )
            )
        ).scalars().all()
    )

    if review_ids:
        review_id_set = {str(value) for value in review_ids}
        for notice in (await session.execute(select(Notification).where(
            Notification.owner_user_id == owner_user_id,
            Notification.kind == "inbox_escalation",
        ))).scalars():
            items = [
                item for item in (notice.payload or {}).get("items") or []
                if str(item.get("capture_id")) != str(capture.id)
                and str(item.get("review_item_id")) not in review_id_set
            ]
            if len(items) == len((notice.payload or {}).get("items") or []):
                continue
            notice.payload = {"items": items}
            if items:
                notice.body = "; ".join(
                    f"{item['title']} due {item['due_date']} (not yet accepted)"
                    for item in items[:5]
                )
                notice.title = (
                    f"{len(items)} unaccepted deadline"
                    f"{'s' if len(items) != 1 else ''} need you in your Inbox"
                )
            else:
                if notice.status == "pending":
                    notice.status = "cancelled"
                notice.title = "Cancelled escalation"
                notice.body = None
            session.add(notice)
        await session.execute(delete(ReviewDecision).where(ReviewDecision.review_item_id.in_(review_ids)))
    await session.execute(
        delete(EntityResolutionDecision).where(EntityResolutionDecision.review_item_id.in_(review_ids))
    ) if review_ids else None
    await session.execute(delete(ReviewItem).where(ReviewItem.id.in_(review_ids))) if review_ids else None
    # Derived-layer forget: tombstone erased claim derivations and collect
    # entities whose only lineage is in the erased graph, before deletion.
    from app.services.forget_tombstones import record_tombstones

    candidate_entity_ids: set[uuid.UUID] = set()
    if claim_id_list:
        erased_claims = list((await session.execute(
            select(MemoryClaim).where(MemoryClaim.id.in_(claim_id_list))
        )).scalars())
        await record_tombstones(
            session, owner_user_id, "claim_derivation",
            [claim.derivation_key for claim in erased_claims])
        for claim in erased_claims:
            for entity_id in (claim.subject_entity_id, claim.object_entity_id):
                if entity_id is not None:
                    candidate_entity_ids.add(entity_id)
    if mention_ids:
        candidate_entity_ids.update(
            value for value in (await session.execute(
                select(EntityMention.resolved_entity_id).where(
                    EntityMention.id.in_(mention_ids))
            )).scalars() if value is not None)
    if claim_id_list:
        await session.execute(delete(FactEvidence).where(FactEvidence.claim_id.in_(claim_id_list)))
        await session.execute(delete(ClaimEvidence).where(ClaimEvidence.claim_id.in_(claim_id_list)))
        await session.execute(delete(MemoryClaim).where(MemoryClaim.id.in_(claim_id_list)))
    if mention_ids:
        await session.execute(
            delete(EntityResolutionDecision).where(EntityResolutionDecision.mention_id.in_(mention_ids))
        )
        await session.execute(delete(EntityMention).where(EntityMention.id.in_(mention_ids)))

    if span_ids:
        await session.execute(delete(CommitmentProgress).where(CommitmentProgress.evidence_span_id.in_(span_ids)))
    if commitment_ids:
        await session.execute(delete(Notification).where(Notification.commitment_id.in_(commitment_ids)))
        await session.execute(delete(PlanBlock).where(PlanBlock.commitment_id.in_(commitment_ids)))
        await session.execute(delete(WorkSession).where(WorkSession.commitment_id.in_(commitment_ids)))
        await session.execute(delete(CommitmentProgress).where(CommitmentProgress.commitment_id.in_(commitment_ids)))
        await session.execute(delete(WorkBreakdownItem).where(WorkBreakdownItem.commitment_id.in_(commitment_ids)))
        await session.execute(delete(Commitment).where(Commitment.id.in_(commitment_ids)))

    if deletable_file_ids:
        await session.execute(delete(AIUsage).where(AIUsage.source_file_id.in_(deletable_file_ids)))
        await session.execute(delete(Relation).where(Relation.source_file_id.in_(deletable_file_ids)))
        await session.execute(delete(Measurement).where(Measurement.source_file_id.in_(deletable_file_ids)))
        await session.execute(delete(MemoryProposal).where(MemoryProposal.file_id.in_(deletable_file_ids)))
    if event_ids:
        await session.execute(delete(Relation).where(Relation.source_event_id.in_(event_ids)))
        await session.execute(delete(Measurement).where(Measurement.source_event_id.in_(event_ids)))
    if span_ids:
        await session.execute(delete(ClaimEvidence).where(ClaimEvidence.span_id.in_(span_ids)))
    if reading_ids:
        await session.execute(update(MemoryReading).where(
            MemoryReading.superseded_by.in_(reading_ids),
        ).values(superseded_by=None))
        await session.execute(delete(MemoryReading).where(MemoryReading.id.in_(reading_ids)))
    if span_ids:
        await session.execute(delete(EvidenceSpan).where(EvidenceSpan.id.in_(span_ids)))
    if document_ids:
        await session.execute(delete(EvidenceDocument).where(EvidenceDocument.id.in_(document_ids)))
    if search_ids:
        await session.execute(delete(EmbeddingRecord).where(EmbeddingRecord.search_document_id.in_(search_ids)))
        await session.execute(delete(SearchDocument).where(SearchDocument.id.in_(search_ids)))
    if run_ids:
        await session.execute(delete(DerivationAttempt).where(DerivationAttempt.derivation_run_id.in_(run_ids)))
        await session.execute(delete(DerivationRun).where(DerivationRun.id.in_(run_ids)))
    target_ids = list(all_source_ids | set(commitment_ids) | domain_ids)
    await session.execute(delete(ContextLink).where(ContextLink.target_id.in_(target_ids)))
    await session.execute(
        delete(MemoryPolicy).where(
            MemoryPolicy.user_id == owner_user_id,
            MemoryPolicy.target_id.in_(target_ids),
        )
    )
    if chunk_ids:
        await session.execute(delete(ContentChunk).where(ContentChunk.id.in_(chunk_ids)))
    await session.execute(delete(CaptureArtifact).where(CaptureArtifact.capture_id == capture.id))
    if deletable_file_ids:
        await session.execute(delete(FileAttachment).where(FileAttachment.id.in_(deletable_file_ids)))
    uploads = list(
        (
            await session.execute(select(UploadSession).where(UploadSession.capture_id == capture.id))
        ).scalars().all()
    )
    await session.execute(delete(UploadSession).where(UploadSession.capture_id == capture.id))
    if job_ids:
        outbox = list(
            (
                await session.execute(
                    select(WorkflowOutbox).where(WorkflowOutbox.topic == "processing_job")
                )
            ).scalars().all()
        )
        doomed_job_ids = {str(item) for item in job_ids}
        doomed_outbox_ids = [item.id for item in outbox if str(item.payload.get("job_id")) in doomed_job_ids]
        if doomed_outbox_ids:
            await session.execute(delete(WorkflowOutbox).where(WorkflowOutbox.id.in_(doomed_outbox_ids)))
        await session.execute(delete(ProcessingJob).where(ProcessingJob.id.in_(job_ids)))
    await session.execute(
        delete(ProcessingFailure).where(
            ProcessingFailure.source_id.in_(list(all_source_ids | set(job_ids)))
        )
    )
    scopes = list(
        (
            await session.execute(select(DirtyScope).where(DirtyScope.owner_user_id == owner_user_id))
        ).scalars().all()
    )
    needles = {str(item) for item in all_source_ids}
    scope_ids = [item.id for item in scopes if any(value in json.dumps(item.source_refs) for value in needles)]
    if scope_ids:
        await session.execute(delete(DirtyScope).where(DirtyScope.id.in_(scope_ids)))
    from app.services.assistant_context import reset_context_projection

    for record in (await session.execute(select(UserContext).where(
        UserContext.source_capture_id == capture.id, UserContext.owner_user_id == owner_user_id,
    ))).scalars():
        await reset_context_projection(session, record)
    await session.execute(delete(UserContext).where(
        UserContext.owner_user_id == owner_user_id, UserContext.source_capture_id == capture.id,
    ))
    if preserved_ids:
        # Sever lineage edges from the erased graph into preserved
        # commitments: a missing upstream capture would otherwise make
        # accepted work invisible everywhere — preserved in name only.
        await session.execute(delete(MemoryDependency).where(
            MemoryDependency.owner_user_id == owner_user_id,
            MemoryDependency.target_type == "commitment",
            MemoryDependency.target_id.in_(list(preserved_ids)),
            MemoryDependency.source_id.in_(list(all_source_ids)),
        ))
    # Cascade into inferred structures / memberships / open-loop quotes /
    # orphan entities, inside this same transaction.
    from app.services.forget_cascade import cascade_forget_derived

    cascade_counts = await cascade_forget_derived(
        session, owner_user_id,
        erased_ids=set(all_source_ids) | set(commitment_ids) | domain_ids,
        needles={capture.text_content or "", capture.intent or "",
                 *deleted_titles},
        candidate_entity_ids=candidate_entity_ids,
    )
    report["derived_forget"] = cascade_counts
    await session.delete(capture)
    await session.flush()
    report["commitments_preserved"] = len(preserved_ids)
    report["preserved_commitment_ids"] = sorted(str(v) for v in preserved_ids)
    report["commitments_deleted"] = len(set(commitment_ids))
    report["deleted_commitment_ids"] = sorted(str(v) for v in set(commitment_ids))
    report["claims_deleted"] = len(set(claim_id_list) | pre_claim_ids)
    report["search_documents_deleted"] = max(
        pre_search_documents, len(search_ids))
    from app.services.conversation_scrub import (
        RESIDUE_DISCLOSURE,
        distinctive_needles,
        verify_forget_residue,
    )

    # CE: prove it, don't assert it -- re-scan every copy class for
    # the forgotten text and attach the receipt to the delete report.
    report["residue_verification"] = await verify_forget_residue(
        session, owner_user_id,
        needles=distinctive_needles(
            [capture.text_content, capture.intent, *deleted_titles]),
    )
    report["residue_disclosure"] = list(RESIDUE_DISCLOSURE) + (
        ["shared_blobs_retained: a content-addressed original still "
         "referenced by a surviving record was kept for that record"]
        if report.get("shared_blobs_retained") else []
    )
    paths = [Path(item.stored_path) for item in deletable_attachments] + [
        Path(item.temp_path) for item in uploads
    ]
    return paths, report
