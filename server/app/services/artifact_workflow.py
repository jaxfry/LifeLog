"""Durable, fan-out artifact workflow used by capture-originated media."""

import uuid

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.files import UPLOAD_DIR
from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.evidence import EvidenceSpan
from app.models.files import ContentChunk, FileAttachment, MemoryProposal
from app.models.kernel import Relation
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
from app.services.context import copy_context, copy_policy, link_target
from app.services.derivations import complete_derivation, start_derivation
from app.services.evidence import ensure_artifact_evidence
from app.services.inbox import upsert_review_item
from app.services.jobs import complete_job, refresh_capture_status, skip_job, start_job
from app.services.retrieval import upsert_search_document
from app.services.workflows import queue_processing_job


async def run_artifact_workflow_job(session: AsyncSession, job: ProcessingJob) -> None:
    """Execute exactly one durable unit; downstream work is committed to outbox."""
    if job.stage == "quick_intake" and job.target_type == "capture":
        from app.services.intake import interpret_quick_note

        capture = await session.get(Capture, job.target_id)
        if capture is None:
            raise ValueError("Capture no longer exists")
        results = await interpret_quick_note(session, capture)
        await complete_job(session, job, output_refs={"interpretations": results})
        await refresh_capture_status(session, capture.id)
    elif job.stage == "content_extraction" and job.target_type == "file_attachment":
        await _extract_content_stage(session, job)
    elif job.stage == "classification" and job.target_type == "file_attachment":
        await _classify_stage(session, job)
    elif job.stage == "span_enrichment" and job.target_type == "content_chunk":
        await _enrich_span_stage(session, job)
    else:
        raise ValueError(f"Unsupported artifact workflow stage {job.stage}/{job.target_type}")


async def _extract_content_stage(session: AsyncSession, job: ProcessingJob) -> None:
    attachment = await session.get(FileAttachment, job.target_id)
    if attachment is None:
        raise ValueError("artifact no longer exists")
    capture = await session.get(Capture, job.capture_id) if job.capture_id else None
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
    blocks = await extract_content(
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
            from app.services.school_recaps import maybe_generate_class_recap

            await maybe_generate_class_recap(session, capture)
            await refresh_capture_status(session, job.capture_id)
        return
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
    try:
        memory = await extract_memory(session, chunk, owner_user_id=owner_id)
    except RuntimeError as exc:
        attachment.processing_error = f"Content ready; semantic extraction unavailable: {exc}"
        session.add(attachment)
        await skip_job(session, job, exc)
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
    await _run_academic_stage(session, attachment, capture, version)
    if capture is not None and capture.user_id is not None:
        proposals = (
            (
                await session.execute(
                    select(MemoryProposal).where(
                        MemoryProposal.file_id == attachment.id,
                        MemoryProposal.status == "pending",
                    )
                )
            )
            .scalars()
            .all()
        )
        for proposal in proposals:
            await upsert_review_item(
                session,
                user_id=capture.user_id,
                kind="memory_proposal",
                source_type="memory_proposal",
                source_id=proposal.id,
                capture_id=capture.id,
                title=f"Review suggested {proposal.kind}",
                summary=proposal.evidence_quote,
                payload={
                    "proposal_kind": proposal.kind,
                    "confidence": proposal.confidence,
                    "proposal": proposal.payload,
                },
                consequential=proposal.kind == "commitment",
            )
    attachment.is_processed = True
    attachment.processing_status = "ready"
    session.add(attachment)
    if capture is not None:
        await session.flush()
        from app.services.school_recaps import maybe_generate_class_recap

        await maybe_generate_class_recap(session, capture)
        await refresh_capture_status(session, capture.id)


async def _run_academic_stage(
    session: AsyncSession,
    attachment: FileAttachment,
    capture: Capture | None,
    version: int,
) -> None:
    if capture is None or capture.user_id is None:
        return
    course_id_value = (capture.context_hints or {}).get("course_section_id")
    if not course_id_value:
        from app.services.intake import infer_capture_course

        extracted = (await session.execute(select(ContentChunk).where(
            ContentChunk.file_id == attachment.id, ContentChunk.is_superseded == False,
        ).order_by(ContentChunk.sequence))).scalars().all()
        course = await infer_capture_course(
            session, capture, attachment.filename + "\n" + "\n".join(chunk.content for chunk in extracted)[:20000]
        )
        if course is None:
            return
        course_id_value = str(course.id)
        capture.context_hints = {**(capture.context_hints or {}), "course_section_id": course_id_value}
        session.add(capture)
    existing = (
        (
            await session.execute(
                select(ProcessingJob).where(
                    ProcessingJob.target_type == "file_attachment",
                    ProcessingJob.target_id == attachment.id,
                    ProcessingJob.stage == "academic_extraction",
                    ProcessingJob.input_version == version,
                )
            )
        )
        .scalars()
        .one_or_none()
    )
    if existing is not None and existing.status in {"completed", "skipped"}:
        return
    job = await start_job(
        session,
        target_type="file_attachment",
        target_id=attachment.id,
        stage="academic_extraction",
        processor="school.academic_extraction",
        processor_version="1",
        input_version=version,
        capture_id=capture.id,
    )
    try:
        from app.models.school import AcademicTerm, CourseSection
        from app.services.academic_extraction import extract_academic_memory

        course = await session.get(CourseSection, uuid.UUID(str(course_id_value)))
        if course is None or course.owner_user_id != capture.user_id:
            raise ValueError("Capture references an unavailable course")
        term = await session.get(AcademicTerm, course.term_id)
        if term:
            for target_type, target_id in (("capture", capture.id), ("file_attachment", attachment.id)):
                await link_target(session, term.life_area_id, target_type, target_id, source="course_recognition")
        chunks = (
            (
                await session.execute(
                    select(ContentChunk).where(
                        ContentChunk.file_id == attachment.id,
                        ContentChunk.processing_version == version,
                        ContentChunk.is_superseded == False,
                    )
                )
            )
            .scalars()
            .all()
        )
        spans = (
            (
                await session.execute(
                    select(EvidenceSpan).where(EvidenceSpan.source_chunk_id.in_([chunk.id for chunk in chunks]))
                )
            )
            .scalars()
            .all()
        )
        if term:
            for chunk in chunks:
                await copy_context(session, from_type="file_attachment", from_id=attachment.id,
                                   to_type="content_chunk", to_id=chunk.id)
            for document_id in {span.document_id for span in spans}:
                await copy_context(session, from_type="file_attachment", from_id=attachment.id,
                                   to_type="evidence_document", to_id=document_id)
            for span in spans:
                await copy_context(session, from_type="evidence_document", from_id=span.document_id,
                                   to_type="evidence_span", to_id=span.id)
        created = await extract_academic_memory(
            session,
            owner_user_id=capture.user_id,
            attachment=attachment,
            course=course,
            chunks=list(chunks),
            evidence_spans={span.source_chunk_id: span for span in spans if span.source_chunk_id is not None},
            timezone=term.timezone if term is not None else capture.timezone or "UTC",
            observed_at=capture.captured_at,
        )
        await complete_job(session, job, output_refs={"school_items_created": created})
    except (RuntimeError, ValueError) as exc:
        await skip_job(session, job, exc)


def _parser_name(attachment: FileAttachment) -> str:
    if attachment.mime_type == "application/pdf":
        return "pymupdf_layout"
    if attachment.mime_type.startswith(("audio/", "video/")):
        return "transcript_adapter"
    return "artifact_blocks"
