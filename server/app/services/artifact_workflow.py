"""Durable, fan-out artifact workflow used by capture-originated media."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.core.files import UPLOAD_DIR
from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.context import ReviewItem
from app.models.evidence import EvidenceSpan
from app.models.files import ContentChunk, FileAttachment, MemoryProposal
from app.models.kernel import Relation
from app.services import capture_hooks
from app.services.artifacts import (
    ARTIFACT_PROCESSING_VERSION,
    MEMORY_EXTRACTION_VERSION,
    _persist_and_promote_memory,
    _persist_chunks,
    classify_artifact,
    extract_content,
    extract_memory,
    record_extraction_quality,
)
from app.services.context import copy_context, copy_policy
from app.services.derivations import complete_derivation, start_derivation
from app.services.evidence import ensure_artifact_evidence
from app.services.inbox import upsert_review_item
from app.services.jobs import complete_job, fail_job, refresh_capture_status, skip_job, start_job
from app.services.retrieval import upsert_search_document
from app.services.workflows import queue_processing_job


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class UnsupportedStageError(ValueError):
    """Dispatch bug: a queued stage/target pair with no handler.

    Deterministic — retrying can never succeed — so the worker fails it
    immediately and job health counts it separately from data failures.
    """


async def queue_artifact_workflow(
    session: AsyncSession, attachment: FileAttachment, capture_id: uuid.UUID | None,
) -> ProcessingJob:
    """All file entry points share the same versioned workflow and outbox."""
    previous = None
    extraction = None
    for stage, processor in (("content_extraction", "core.artifact"),
                             ("classification", "core.artifact_classifier"),
                             ("memory_enrichment", "core.artifact_memory")):
        job = await session.scalar(select(ProcessingJob).where(
            ProcessingJob.target_type == "file_attachment", ProcessingJob.target_id == attachment.id,
            ProcessingJob.input_version == attachment.processing_version, ProcessingJob.stage == stage,
        ))
        if job is None:
            job = ProcessingJob(capture_id=capture_id, target_type="file_attachment", target_id=attachment.id,
                input_version=attachment.processing_version, stage=stage, processor=processor,
                dependency_job_ids=[str(previous.id)] if previous else [])
            session.add(job)
            await session.flush()
        if extraction is None:
            extraction = job
        previous = job
    await queue_processing_job(session, extraction)
    return extraction


async def run_artifact_workflow_job(session: AsyncSession, job: ProcessingJob) -> None:
    """Execute exactly one durable unit; downstream work is committed to outbox."""
    from app.core.lifecycle_lock import lock_memory
    from app.services.context import capture_processable, file_processable

    if job.capture_id:
        capture = await session.get(Capture, job.capture_id)
        if capture is None:
            return
        await lock_memory(session, capture.user_id)
        await session.refresh(job)
        if job.status in {"completed", "cancelled", "skipped"}:
            return
        await session.refresh(capture)
        if not capture_processable(capture):
            job.status = "cancelled"
            session.add(job)
            return
    if job.target_type == "file_attachment" and not await file_processable(session, job.target_id):
        job.status = "cancelled"
        session.add(job)
        return
    if job.stage == "incremental_interpretation" and job.target_type == "dirty_scope":
        from app.services.incremental import run_incremental_job

        await run_incremental_job(session, job)
    elif job.stage == "normalization" and job.target_type == "raw_log":
        from app.workers.process import process_log

        await process_log(session, job.target_id, managed=True)
    elif job.stage == "quick_intake" and job.target_type == "capture":
        from app.services.intake import interpret_quick_note

        capture = await session.get(Capture, job.target_id)
        if capture is None:
            raise ValueError("Capture no longer exists")
        results = await interpret_quick_note(session, capture)
        await complete_job(session, job, output_refs={"interpretations": results})
        from app.services.note_reading import ensure_note_reading_job

        await ensure_note_reading_job(session, capture)
        await refresh_capture_status(session, capture.id)
    elif job.stage == "note_reading" and job.target_type == "capture":
        from app.services.note_reading import (
            NoteReadingUnavailable,
            mark_reading_unavailable,
            read_note,
        )

        capture = await session.get(Capture, job.target_id)
        if capture is None:
            raise ValueError("Capture no longer exists")
        try:
            reading = await read_note(session, capture)
        except NoteReadingUnavailable as reason:
            await mark_reading_unavailable(session, capture, str(reason))
            await complete_job(
                session,
                job,
                output_refs={"status": "unavailable", "reason": str(reason)},
            )
        else:
            await complete_job(
                session,
                job,
                output_refs={
                    "reading_id": str(reading.id),
                    "observations": len(reading.observations),
                },
            )
            # Silent abstention guard: read successfully, tracked nothing,
            # but the text looks obligation-bearing.
            from app.services.abstention import maybe_surface_abstention

            await maybe_surface_abstention(
                session, capture, tracked_count=len(reading.observations),
            )
        await refresh_capture_status(session, capture.id)
    elif job.stage == "action_reconciliation" and job.target_type == "memory_reading":
        from app.models.intelligence import MemoryReading
        from app.services.reading_memory import reconcile_reading_actions

        reading = await session.get(MemoryReading, job.target_id)
        capture = await session.get(Capture, job.capture_id)
        if reading is None or capture is None:
            raise ValueError("Action source is unavailable")
        result = await reconcile_reading_actions(session, reading=reading, capture=capture)
        await complete_job(session, job, output_refs=result)
        await refresh_capture_status(session, capture.id)
    elif job.stage == "conversation_reading" and job.target_type == "conversation_turn":
        from app.models.assistant_context import Conversation, ConversationTurn
        from app.services.conversation_memory import (
            ConversationReadingUnavailable,
            mark_conversation_reading_unavailable,
            read_conversation_turn,
        )

        turn = await session.get(ConversationTurn, job.target_id)
        if turn is None:
            raise ValueError("Conversation turn no longer exists")
        conversation = await session.get(Conversation, turn.conversation_id)
        if conversation is None:
            raise ValueError("Conversation no longer exists")
        try:
            reading = await read_conversation_turn(session, conversation, turn)
        except ConversationReadingUnavailable as reason:
            await mark_conversation_reading_unavailable(session, turn, str(reason))
            await complete_job(
                session,
                job,
                output_refs={"status": "unavailable", "reason": str(reason)},
            )
        else:
            await complete_job(
                session,
                job,
                output_refs={
                    "reading_id": str(reading.id),
                    "observations": len(reading.observations),
                },
            )
    elif job.stage == "content_extraction" and job.target_type == "file_attachment":
        await _extract_content_stage(session, job)
    elif job.stage == "classification" and job.target_type == "file_attachment":
        await _classify_stage(session, job)
    elif job.stage == "span_enrichment" and job.target_type == "content_chunk":
        await _enrich_span_stage(session, job)
    elif job.stage == "memory_enrichment" and job.target_type == "file_attachment":
        await _memory_enrichment_root_stage(session, job)
    else:
        raise UnsupportedStageError(
            f"Unsupported artifact workflow stage {job.stage}/{job.target_type}"
        )


async def _memory_enrichment_root_stage(session: AsyncSession, job: ProcessingJob) -> None:
    """The enrichment root is a barrier over per-span children, not work itself.

    Normally ``_finalize_enrichment`` completes it inline when the last
    span child finishes and nobody queues it directly. If it is dispatched
    anyway (generic job drivers did, producing 22 "Unsupported stage"
    errors per sim), defer while children are live and finalize once they
    are terminal — never error, never silently complete early.
    """
    attachment = await session.get(FileAttachment, job.target_id)
    if attachment is None:
        raise ValueError("artifact no longer exists")
    capture = await session.get(Capture, job.capture_id) if job.capture_id else None
    chunk_ids = (await session.execute(select(ContentChunk.id).where(
        ContentChunk.file_id == attachment.id,
    ))).scalars().all()
    children = []
    if chunk_ids:
        children = list((await session.execute(select(ProcessingJob).where(
            ProcessingJob.target_type == "content_chunk",
            ProcessingJob.stage == "span_enrichment",
            ProcessingJob.input_version == job.input_version,
            ProcessingJob.target_id.in_(chunk_ids),
        ))).scalars().all())
    if children and all(child.status in ("completed", "skipped", "failed", "cancelled")
                         for child in children):
        from app.services.jobs import StageBlockedError

        try:
            await _finalize_enrichment(session, attachment, capture, job.input_version)
        except StageBlockedError:
            # Dependency rows missing/incomplete but every span child is
            # terminal: the barrier's work is done either way.
            pass
        await session.refresh(job)
        if job.status not in ("completed", "skipped"):
            await complete_job(session, job, output_refs={"span_job_ids": [str(c.id) for c in children]})
        return
    defer_count = int((job.output_refs or {}).get("enrichment_defer_count") or 0) + 1
    if defer_count > 80:
        raise RuntimeError(
            "memory_enrichment barrier waited too long for span children; "
            "failing loudly instead of deferring forever"
        )
    job.status, job.available_at = "pending", _now() + timedelta(seconds=15)
    job.lease_token, job.lease_expires_at = None, None
    job.attempts = max(0, job.attempts - 1)
    job.output_refs = {**(job.output_refs or {}), "enrichment_defer_count": defer_count,
                       "coverage": "deferred", "reason": "waiting_for_span_enrichment"}
    session.add(job)
    await queue_processing_job(
        session, job, reason_key=f"enrichment-wait:{defer_count}:{job.available_at.isoformat()}",
    )


async def _extract_content_stage(
    session: AsyncSession, job: ProcessingJob, *, extracted_blocks: list[tuple] | None = None,
) -> None:
    attachment = await session.get(FileAttachment, job.target_id)
    if attachment is None:
        raise ValueError("artifact no longer exists")
    capture = await session.get(Capture, job.capture_id) if job.capture_id else None
    if capture is not None and extracted_blocks is None:
        from app.models.captures import UploadSession

        uploads = await session.scalar(select(UploadSession.id).where(
            UploadSession.capture_id == capture.id, UploadSession.status.in_(["pending", "uploading"]),
        ).limit(1))
        links = (await session.execute(select(CaptureArtifact).where(
            CaptureArtifact.capture_id == capture.id,
        ))).scalars().all()
        expected = capture.context_hints.get("expected_artifacts", 0)
        if uploads or (isinstance(expected, int) and len(links) < expected):
            job.status, job.available_at = "pending", _now() + timedelta(seconds=15)
            job.lease_token, job.lease_expires_at = None, None
            job.attempts = max(0, job.attempts - 1)
            job.output_refs = {"coverage": "deferred", "reason": "waiting_for_pages"}
            session.add(job)
            await queue_processing_job(session, job, reason_key=f"pages:{job.available_at.isoformat()}")
            return
    if (extracted_blocks is None and capture is not None and attachment.mime_type.startswith("image/")
            and await _extract_image_bundle(session, capture, job)):
        return
    version = job.input_version
    attachment.processing_status = "processing"
    attachment.processing_error = None
    session.add(attachment)
    await session.execute(
        update(ContentChunk)
        .where(ContentChunk.file_id == attachment.id, ContentChunk.is_superseded == False)
        .values(is_superseded=True)
    )
    await session.execute(
        update(Relation)
        .where(Relation.source_file_id == attachment.id, Relation.is_superseded == False)
        .values(is_superseded=True)
    )
    blocks = extracted_blocks if extracted_blocks is not None else await extract_content(
        session,
        UPLOAD_DIR / attachment.stored_path,
        attachment.mime_type,
        attachment.filename,
        source_file_id=attachment.id,
    )
    chunks = await _persist_chunks(session, attachment, blocks, version)
    owner_id = capture.user_id if capture is not None and capture.user_id else attachment.owner_user_id
    if owner_id is None:
        raise ValueError("artifact has no owner")
    quality = await record_extraction_quality(
        session,
        owner_user_id=owner_id,
        attachment=attachment,
        capture_id=capture.id if capture else None,
        blocks=blocks,
    )
    run, attempt, should_run = await start_derivation(
        session,
        owner_user_id=owner_id,
        purpose="artifact_evidence_normalization",
        target_type="file_attachment",
        target_id=attachment.id,
        inputs={"content_hash": attachment.content_hash, "version": version, "chunks": [str(x.id) for x in chunks]},
        processor="core.artifact_evidence",
        processor_version=str(ARTIFACT_PROCESSING_VERSION),
        ontology_version="1",
    )
    document, spans = await ensure_artifact_evidence(
        session,
        owner_user_id=owner_id,
        attachment=attachment,
        capture_id=capture.id if capture else None,
        chunks=chunks,
        parser=_parser_name(attachment),
    )
    document.structure = {**document.structure,
        "observed_at": (capture.captured_at if capture else attachment.created_at).isoformat(),
        "timezone": capture.timezone if capture else "UTC",
        "authorship": "user" if capture and capture.kind == "audio"
        and capture.intent in {"voice_note", "personal_note"} else "source",
        "authority_basis": "capture_intent"}
    session.add(document)
    if should_run:
        await complete_derivation(
            session,
            run,
            attempt,
            output_refs={"document_id": str(document.id), "span_ids": [str(item.id) for item in spans.values()]},
        )
    for chunk in chunks:
        await copy_context(
            session,
            from_type="file_attachment",
            from_id=attachment.id,
            to_type="artifact_chunk",
            to_id=chunk.id,
        )
        await copy_policy(
            session,
            user_id=owner_id,
            from_type="file_attachment",
            from_id=attachment.id,
            to_type="artifact_chunk",
            to_id=chunk.id,
        )
    await complete_job(
        session,
        job,
        output_refs={"chunk_ids": [str(chunk.id) for chunk in chunks], "quality_state": quality},
    )
    if settings.INCREMENTAL_INTELLIGENCE_ENABLED:
        from app.services.document_intake import queue_document_interpretation

        await queue_document_interpretation(session, owner=owner_id, document=document, capture=capture)
    classification = (
        (
            await session.execute(
                select(ProcessingJob).where(
                    ProcessingJob.target_type == "file_attachment",
                    ProcessingJob.target_id == attachment.id,
                    ProcessingJob.stage == "classification",
                    ProcessingJob.input_version == version,
                )
            )
        )
        .scalars()
        .one()
    )
    await queue_processing_job(session, classification)


async def _extract_image_bundle(session: AsyncSession, capture: Capture, job: ProcessingJob) -> bool:
    """One vision call for a complete ordered multi-image capture, not page agents."""
    from app.core.ai_files import _process_image
    from app.models.captures import UploadSession
    from app.services.artifacts import _ocr_quality, ocr_document_pages

    files = (await session.execute(select(FileAttachment).join(
        CaptureArtifact, CaptureArtifact.file_id == FileAttachment.id,
    ).where(CaptureArtifact.capture_id == capture.id).order_by(CaptureArtifact.sequence))).scalars().all()
    if len(files) < 2 or any(not file.mime_type.startswith("image/") for file in files):
        return False
    uploading = await session.scalar(select(UploadSession.id).where(
        UploadSession.capture_id == capture.id, UploadSession.status.in_(["pending", "uploading"]),
    ).limit(1))
    if uploading:
        return False  # The interpretation barrier still waits for all declared pages.
    jobs = (await session.execute(select(ProcessingJob).where(
        ProcessingJob.capture_id == capture.id, ProcessingJob.stage == "content_extraction",
    ))).scalars().all()
    current = {file.id: next((job for job in jobs if job.target_id == file.id
                             and job.input_version == file.processing_version), None) for file in files}
    if any(job is None for job in current.values()):
        return False
    leader = current[files[0].id]
    if leader.id != job.id and leader.status != "completed":
        if leader.status == "failed":
            await fail_job(session, job, RuntimeError("Document extraction failed; retry the complete capture"))
        else:
            job.status, job.available_at = "pending", _now() + timedelta(seconds=15)
            job.lease_token, job.lease_expires_at = None, None
            job.attempts = max(0, job.attempts - 1)
            job.output_refs = {"coverage": "deferred", "reason": "waiting_for_document_extraction"}
            session.add(job)
            await queue_processing_job(session, job, reason_key=f"document:{job.available_at.isoformat()}")
        return True
    if any(job.status == "completed" for job in current.values()):
        return False
    from app.services.context import file_processable

    for file in files:
        if not await file_processable(session, file.id):
            return False
    images = []
    for index, file in enumerate(files, start=1):
        data = _process_image(UPLOAD_DIR / file.stored_path)
        if data is None:
            raise ValueError(f"Document page {index} could not be decoded")
        images.append((index, data, "image/jpeg"))
    pages = await ocr_document_pages(session, images, "Ordered capture pages", files[0].id)
    for index, file in enumerate(files, start=1):
        page = pages[index]
        blocks = []
        if page.transcript.strip():
            quality = _ocr_quality(page.transcript)
            blocks.append((page.transcript.strip(), "ocr", {"page": index, "parser": "vision_ocr",
                "quality_state": quality, "requires_review": quality != "unreviewed"}))
        if page.description.strip():
            blocks.append((page.description.strip(), "visual_description", {"page": index,
                "parser": "vision_description", "quality_state": "model_inferred", "requires_review": True,
                "evidence_origin": "model_description"}))
        if not blocks:
            blocks = [("[No usable visual content extracted.]", "ocr_status", {"page": index,
                "parser": "vision_ocr", "quality_state": "unusable", "requires_review": True})]
        await _extract_content_stage(session, current[file.id], extracted_blocks=blocks)
    return True


async def _classify_stage(session: AsyncSession, job: ProcessingJob) -> None:
    attachment = await session.get(FileAttachment, job.target_id)
    if attachment is None:
        raise ValueError("artifact no longer exists")
    chunks = (
        (
            await session.execute(
                select(ContentChunk)
                .where(
                    ContentChunk.file_id == attachment.id,
                    ContentChunk.processing_version == job.input_version,
                    ContentChunk.is_superseded == False,
                )
                .order_by(ContentChunk.sequence)
            )
        )
        .scalars()
        .all()
    )
    if not chunks:
        raise ValueError("content extraction produced no current chunks")
    if all(chunk.content_type in {"ocr_status", "transcription_status"} for chunk in chunks):
        await complete_job(
            session,
            job,
            output_refs={"label": "unreadable_media", "quality_state": "unusable"},
        )
        root = (
            (
                await session.execute(
                    select(ProcessingJob).where(
                        ProcessingJob.target_type == "file_attachment",
                        ProcessingJob.target_id == attachment.id,
                        ProcessingJob.stage == "memory_enrichment",
                        ProcessingJob.input_version == job.input_version,
                    )
                )
            )
            .scalars()
            .one_or_none()
        )
        if root is not None:
            await skip_job(session, root, "No usable extracted content")
        attachment.is_processed = True
        attachment.processing_status = "ready"
        attachment.processing_error = "Original preserved; no usable text or speech was extracted."
        session.add(attachment)
        if job.capture_id is not None:
            await session.flush()
            capture = await session.get(Capture, job.capture_id)
            for observer in capture_hooks.observers:
                await observer.recap(session, capture)
            await refresh_capture_status(session, job.capture_id)
        return
    if settings.INCREMENTAL_INTELLIGENCE_ENABLED:
        # Format is objective. Semantic classification belongs to the shared
        # interpretation run, rather than two additional compulsory LLM passes.
        classification = {"format": attachment.mime_type, "semantic_processing": "incremental_pending"}
    else:
        classification = await classify_artifact(session, job.capture_id, attachment, list(chunks))
    await complete_job(session, job, output_refs=classification)
    for chunk in chunks:
        child = ProcessingJob(
            capture_id=job.capture_id,
            target_type="content_chunk",
            target_id=chunk.id,
            stage="span_enrichment",
            work_key=str(chunk.id),
            processor="core.artifact_memory",
            processor_version=str(MEMORY_EXTRACTION_VERSION),
            input_version=job.input_version,
            dependency_job_ids=[str(job.id)],
        )
        session.add(child)
        await session.flush()
        await queue_processing_job(session, child)


async def _enrich_span_stage(session: AsyncSession, job: ProcessingJob) -> None:
    chunk = await session.get(ContentChunk, job.target_id)
    if chunk is None:
        raise ValueError("artifact chunk no longer exists")
    attachment = await session.get(FileAttachment, chunk.file_id)
    if attachment is None:
        raise ValueError("artifact no longer exists")
    capture_link = (
        (await session.execute(select(CaptureArtifact).where(CaptureArtifact.file_id == attachment.id)))
        .scalars()
        .first()
    )
    capture = await session.get(Capture, capture_link.capture_id) if capture_link else None
    owner_id = capture.user_id if capture is not None and capture.user_id else attachment.owner_user_id
    if owner_id is None:
        raise ValueError("artifact has no owner")
    span = (
        (await session.execute(select(EvidenceSpan).where(EvidenceSpan.source_chunk_id == chunk.id))).scalars().first()
    )
    await upsert_search_document(
        session,
        source_type="artifact_chunk",
        source_id=chunk.id,
        title=attachment.filename,
        content=chunk.content,
        occurred_at=attachment.created_at,
        version=job.input_version,
        metadata={"file_id": str(attachment.id), "locator": chunk.locator, "owner_user_id": str(owner_id)},
    )
    if settings.INCREMENTAL_INTELLIGENCE_ENABLED:
        await complete_job(session, job, output_refs={"chunk_id": str(chunk.id),
                                                      "semantic_processing": "incremental_pending"})
        await _finalize_enrichment(session, attachment, capture, job.input_version)
        return
    try:
        memory = await extract_memory(session, chunk, owner_user_id=owner_id)
    except RuntimeError as exc:
        attachment.processing_error = f"Content ready; semantic extraction unavailable: {exc}"
        session.add(attachment)
        await skip_job(session, job, exc)
        if capture is not None:
            from app.services.capture_failures import report_capture_failure

            await report_capture_failure(
                session, capture, stage="memory_enrichment", error=exc,
                file_id=attachment.id, filename=attachment.filename,
                input_version=job.input_version,
            )
        await _finalize_enrichment(session, attachment, capture, job.input_version)
        return
    await _persist_and_promote_memory(
        session,
        attachment,
        chunk,
        memory,
        owner_user_id=owner_id,
        evidence_span=span,
    )
    await complete_job(session, job, output_refs={"chunk_id": str(chunk.id)})
    await _finalize_enrichment(session, attachment, capture, job.input_version)


async def _finalize_enrichment(
    session: AsyncSession,
    attachment: FileAttachment,
    capture: Capture | None,
    version: int,
) -> None:
    children = (
        (
            await session.execute(
                select(ProcessingJob).where(
                    ProcessingJob.target_type == "content_chunk",
                    ProcessingJob.stage == "span_enrichment",
                    ProcessingJob.input_version == version,
                    ProcessingJob.target_id.in_(
                        (await session.execute(select(ContentChunk.id).where(ContentChunk.file_id == attachment.id)))
                        .scalars()
                        .all()
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    if not children or any(child.status in ("pending", "running") for child in children):
        return
    root = (
        (
            await session.execute(
                select(ProcessingJob).where(
                    ProcessingJob.target_type == "file_attachment",
                    ProcessingJob.target_id == attachment.id,
                    ProcessingJob.stage == "memory_enrichment",
                    ProcessingJob.input_version == version,
                )
            )
        )
        .scalars()
        .one_or_none()
    )
    if root is not None:
        root = await start_job(
            session,
            target_type="file_attachment",
            target_id=attachment.id,
            stage="memory_enrichment",
            processor="core.artifact_memory",
            input_version=version,
            capture_id=capture.id if capture else None,
        )
        if all(child.status == "skipped" for child in children):
            await skip_job(session, root, "Semantic enrichment unavailable for every span")
        else:
            await complete_job(session, root, output_refs={"span_job_ids": [str(child.id) for child in children]})
    for observer in capture_hooks.observers:
        await observer.enrich_artifact(session, attachment, capture, version)
    if capture is not None and capture.user_id is not None:
        current_chunk_ids = (
            await session.execute(
                select(ContentChunk.id).where(
                    ContentChunk.file_id == attachment.id,
                    ContentChunk.is_superseded == False,
                )
            )
        ).scalars().all()
        stale = select(MemoryProposal.id).where(
            MemoryProposal.file_id == attachment.id,
            MemoryProposal.status == "pending",
        )
        if current_chunk_ids:
            stale = stale.where(MemoryProposal.chunk_id.notin_(current_chunk_ids))
        stale_ids = (await session.execute(stale)).scalars().all()
        if stale_ids:
            await session.execute(
                update(MemoryProposal)
                .where(MemoryProposal.id.in_(stale_ids))
                .values(status="rejected")
            )
            await session.execute(
                update(ReviewItem)
                .where(
                    ReviewItem.source_type == "memory_proposal",
                    ReviewItem.source_id.in_(stale_ids),
                    ReviewItem.status == "pending",
                )
                .values(status="dismissed", decided_at=_now())
            )
        proposals = (
            (
                await session.execute(
                    select(MemoryProposal).where(
                        MemoryProposal.file_id == attachment.id,
                        MemoryProposal.chunk_id.in_(current_chunk_ids)
                        if current_chunk_ids
                        else False,
                        MemoryProposal.status == "pending",
                    )
                )
            )
            .scalars()
            .all()
        )
        for proposal in proposals:
            # Entity and relation proposals are optional enrichment, not
            # decisions the user must arbitrate. Surfacing one row per table
            # cell or header buried the consequential work in noise.
            if proposal.kind != "commitment":
                continue
            await upsert_review_item(
                session,
                user_id=capture.user_id,
                kind="memory_proposal",
                source_type="memory_proposal",
                source_id=proposal.id,
                capture_id=capture.id,
                title="Confirm this task",
                summary=proposal.evidence_quote,
                payload={
                    "proposal_kind": proposal.kind,
                    "confidence": proposal.confidence,
                    "proposal": proposal.payload,
                },
                consequential=True,
                choices=[
                    {"id": "accept", "label": "Track this task"},
                    {"id": "reject", "label": "Don't track"},
                ],
            )
    attachment.is_processed = True
    attachment.processing_status = "ready"
    session.add(attachment)
    if capture is not None:
        await session.flush()
        for observer in capture_hooks.observers:
            await observer.recap(session, capture)
        await refresh_capture_status(session, capture.id)




def _parser_name(attachment: FileAttachment) -> str:
    if attachment.mime_type == "application/pdf":
        return "pymupdf_layout"
    if attachment.mime_type.startswith(("audio/", "video/")):
        return "transcript_adapter"
    return "artifact_blocks"
