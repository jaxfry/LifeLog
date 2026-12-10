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
from app.models.intelligence import DerivationAttempt, DerivationRun, DirtyScope, MemoryReading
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


async def suppress_note_event(session: AsyncSession, event: Event, *, erase: bool = False) -> set[uuid.UUID]:
    """Remove a note from normalization and its source batch without discarding other signals."""
    external_id = (event.data or {}).get("external_id")
    event.is_superseded = True
    await session.execute(update(Relation).where(Relation.source_event_id == event.id).values(is_superseded=True))
    if erase:
        event.data = {"capture_erased": True}
    session.add(event)
    raw = await session.get(RawLog, event.source_log_id)
    if raw is not None and raw.extension_id == "com.lifelog.ios":
        payload = dict(raw.payload or {})
        records = payload.get("events", [])
        rewritten = []
        for record in records:
            if isinstance(record, dict) and record.get("id") == external_id and record.get("type") == "note":
                record = {**record, "data": {
                    **({} if erase else record.get("data", {})), "_lifelog_excluded": True,
                }}
            rewritten.append(record)
        raw.payload = {**payload, "events": rewritten}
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


async def erase_capture(
    session: AsyncSession,
    *,
    capture: Capture,
    owner_user_id: uuid.UUID,
) -> list[Path]:
    if capture.user_id != owner_user_id:
        raise ValueError("Capture not found")
    from app.services.cache import invalidate_cache
    from app.services.memory_dependencies import invalidate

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
    sole_intake_ids = []
    for record in intake_commitments:
        remaining = [value for value in record.data.get("capture_ids", []) if value != str(capture.id)]
        if remaining:
            excluded = [value for value in record.data.get("excluded_capture_ids", []) if value != str(capture.id)]
            record.data = {**record.data, "capture_ids": remaining, "excluded_capture_ids": excluded,
                           "evidence_span_id": None}
            session.add(record)
        else:
            sole_intake_ids.append(record.id)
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
    chunk_ids = list(
        (
            await session.execute(select(ContentChunk.id).where(ContentChunk.file_id.in_(file_ids)))
        ).scalars().all()
    ) if file_ids else []
    documents = list(
        (
            await session.execute(
                select(EvidenceDocument).where(
                    EvidenceDocument.owner_user_id == owner_user_id,
                    or_(
                        EvidenceDocument.capture_id == capture.id,
                        EvidenceDocument.source_file_id.in_(file_ids) if file_ids else False,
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
    commitment_ids = list(
        (
            await session.execute(
                select(Commitment.id).where(
                    Commitment.owner_user_id == owner_user_id,
                    or_(
                        Commitment.source_file_id.in_(file_ids) if file_ids else False,
                        Commitment.source_chunk_id.in_(chunk_ids) if chunk_ids else False,
                    ),
                )
            )
        ).scalars().all()
    )
    commitment_ids = list(set(commitment_ids) | set(sole_intake_ids))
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

    proposal_ids = list(
        (
            await session.execute(select(MemoryProposal.id).where(MemoryProposal.file_id.in_(file_ids)))
        ).scalars().all()
    ) if file_ids else []
    all_source_ids = {
        capture.id, *event_ids, *file_ids, *chunk_ids, *document_ids, *span_ids,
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
        await session.execute(delete(ReviewDecision).where(ReviewDecision.review_item_id.in_(review_ids)))
    await session.execute(
        delete(EntityResolutionDecision).where(EntityResolutionDecision.review_item_id.in_(review_ids))
    ) if review_ids else None
    await session.execute(delete(ReviewItem).where(ReviewItem.id.in_(review_ids))) if review_ids else None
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

    if file_ids:
        await session.execute(delete(AIUsage).where(AIUsage.source_file_id.in_(file_ids)))
        await session.execute(delete(Relation).where(Relation.source_file_id.in_(file_ids)))
        await session.execute(delete(Measurement).where(Measurement.source_file_id.in_(file_ids)))
        await session.execute(delete(MemoryProposal).where(MemoryProposal.file_id.in_(file_ids)))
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
    if file_ids:
        await session.execute(delete(FileAttachment).where(FileAttachment.id.in_(file_ids)))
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
    await session.delete(capture)
    await session.flush()
    return [Path(item.stored_path) for item in attachments] + [Path(item.temp_path) for item in uploads]
