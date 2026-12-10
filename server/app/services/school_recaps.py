"""Versioned class recaps whose every factual point has exact evidence."""

import json
import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.evidence import EvidenceSpan
from app.models.files import ContentChunk, FileAttachment
from app.models.intelligence import DerivationAttempt, DerivationRun, MemorySummary
from app.models.school import ClassMeeting, CourseSection
from app.services.ai import call_llm
from app.services.derivations import complete_derivation, fail_derivation, start_derivation
from app.services.grounding import align_evidence_quote
from app.services.jobs import complete_job, skip_job, start_job
from app.services.model_router import ModelRole
from app.services.retrieval import upsert_search_document

RECAP_VERSION = "1"


class RecapPoint(BaseModel):
    statement: str = Field(min_length=1, max_length=1000)
    evidence_span_id: uuid.UUID
    evidence_quote: str = Field(min_length=1, max_length=2000)


class RecapResult(BaseModel):
    points: list[RecapPoint] = Field(default_factory=list, max_length=12)


async def maybe_generate_class_recap(session: AsyncSession, capture: Capture | None) -> bool:
    if capture is None or capture.user_id is None:
        return False
    meeting = (
        await session.execute(
            select(ClassMeeting).where(
                ClassMeeting.owner_user_id == capture.user_id,
                ClassMeeting.capture_id == capture.id,
            )
        )
    ).scalars().first()
    if meeting is None:
        return False
    attachments = list(
        (
            await session.execute(
                select(FileAttachment)
                .join(CaptureArtifact, CaptureArtifact.file_id == FileAttachment.id)
                .where(CaptureArtifact.capture_id == capture.id)
                .order_by(FileAttachment.id)
            )
        ).scalars().all()
    )
    if not attachments or any(item.processing_status != "ready" for item in attachments):
        return False
    if settings.INCREMENTAL_INTELLIGENCE_ENABLED:
        return await project_shared_class_recap(session, capture=capture, meeting=meeting)
    input_version = len(attachments) * 100_000 + sum(
        (index + 1) * item.processing_version for index, item in enumerate(attachments)
    )
    existing = (
        await session.execute(
            select(ProcessingJob).where(
                ProcessingJob.target_type == "class_meeting",
                ProcessingJob.target_id == meeting.id,
                ProcessingJob.stage == "class_recap",
                ProcessingJob.input_version == input_version,
            )
        )
    ).scalars().first()
    if existing is not None and existing.status in {"completed", "skipped"}:
        return existing.status == "completed"
    job = await start_job(
        session,
        target_type="class_meeting",
        target_id=meeting.id,
        stage="class_recap",
        processor="school.grounded_recap",
        processor_version=RECAP_VERSION,
        input_version=input_version,
        capture_id=capture.id,
    )
    try:
        summary = await generate_class_recap(session, meeting=meeting)
        await complete_job(session, job, output_refs={"memory_summary_id": str(summary.id)})
        return True
    except (RuntimeError, ValueError) as exc:
        running = (
            await session.execute(
                select(DerivationRun).where(
                    DerivationRun.owner_user_id == capture.user_id,
                    DerivationRun.target_type == "class_meeting",
                    DerivationRun.target_id == meeting.id,
                    DerivationRun.status == "running",
                )
            )
        ).scalars().first()
        if running is not None:
            attempt = (
                await session.execute(
                    select(DerivationAttempt).where(
                        DerivationAttempt.derivation_run_id == running.id,
                        DerivationAttempt.status == "running",
                    )
                )
            ).scalars().first()
            if attempt is not None:
                await fail_derivation(session, running, attempt, exc)
        await skip_job(session, job, exc)
        return False


async def generate_class_recap(
    session: AsyncSession,
    *,
    meeting: ClassMeeting,
) -> MemorySummary:
    course = await session.get(CourseSection, meeting.course_section_id)
    if course is None or course.owner_user_id != meeting.owner_user_id:
        raise ValueError("Class course not found")
    if meeting.capture_id is None:
        raise ValueError("Class has no capture")
    file_ids = list(
        (
            await session.execute(
                select(CaptureArtifact.file_id).where(CaptureArtifact.capture_id == meeting.capture_id)
            )
        ).scalars().all()
    )
    if not file_ids:
        raise ValueError("Class capture has no artifacts")
    chunks = list(
        (
            await session.execute(
                select(ContentChunk)
                .where(
                    ContentChunk.file_id.in_(file_ids),
                    ContentChunk.is_superseded == False,
                    ContentChunk.content_type.notin_(["ocr_status", "transcription_status"]),
                )
                .order_by(ContentChunk.file_id, ContentChunk.sequence)
            )
        ).scalars().all()
    )
    spans = list(
        (
            await session.execute(
                select(EvidenceSpan).where(EvidenceSpan.source_chunk_id.in_([chunk.id for chunk in chunks]))
            )
        ).scalars().all()
    )
    spans_by_id = {span.id: span for span in spans}
    if not spans_by_id:
        raise ValueError("Class capture has no usable evidence")
    inputs = {
        "meeting_id": str(meeting.id),
        "spans": [{"id": str(span.id), "hash": span.content_hash} for span in spans],
    }
    run, attempt, should_run = await start_derivation(
        session,
        owner_user_id=meeting.owner_user_id,
        purpose="school_class_recap",
        target_type="class_meeting",
        target_id=meeting.id,
        inputs=inputs,
        processor="school.grounded_recap",
        processor_version=RECAP_VERSION,
        prompt_version=RECAP_VERSION,
        ontology_version="school-v1",
        model_role=ModelRole.SUMMARIZATION.value,
    )
    if not should_run:
        existing = (
            await session.execute(
                select(MemorySummary).where(
                    MemorySummary.owner_user_id == meeting.owner_user_id,
                    MemorySummary.derivation_key == run.derivation_key,
                )
            )
        ).scalar_one()
        meeting.summary_id = existing.id
        session.add(meeting)
        return existing
    evidence_text = "\n\n".join(f"[span:{span.id}]\n{span.text}" for span in spans)[:60_000]
    schema = RecapResult.model_json_schema()
    response = await call_llm(
        db_session=session,
        system_prompt=(
            "Create a concise class recap using only supplied evidence. Return independent factual "
            "points. Every point must identify one supplied span and quote a short verbatim passage "
            "from that same span. Omit anything unsupported; do not invent context. Return only JSON "
            f"matching this schema: {json.dumps(schema)}"
        ),
        user_prompt=f"Course: {course.display_name}\n\n{evidence_text}",
        session_context={
            "operation": "school_class_recap",
            "owner_user_id": meeting.owner_user_id,
            "class_meeting_id": meeting.id,
        },
        cache_key=f"school-recap:{run.input_fingerprint}:{RECAP_VERSION}",
        max_tokens=2500,
        role=ModelRole.SUMMARIZATION,
    )
    cleaned = response.strip().removeprefix("```json").removesuffix("```").strip()
    try:
        result = RecapResult.model_validate_json(cleaned)
    except ValidationError as exc:
        raise RuntimeError(f"AI returned an invalid class recap: {exc}") from exc
    observations: list[dict] = []
    refs: list[dict] = []
    for point in result.points:
        span = spans_by_id.get(point.evidence_span_id)
        if span is None:
            continue
        alignment = align_evidence_quote(span.text, point.evidence_quote)
        if alignment is None or alignment.method not in {"exact", "whitespace_normalized"}:
            continue
        observations.append(
            {
                "statement": point.statement,
                "evidence_span_id": str(span.id),
                "evidence_quote": point.evidence_quote,
            }
        )
        refs.append(
            {
                "evidence_span_id": str(span.id),
                "page_number": span.page_number,
                "start_seconds": span.start_seconds,
                "end_seconds": span.end_seconds,
                "speaker_label": span.speaker_label,
                "locator": span.locator,
            }
        )
    if not observations:
        raise RuntimeError("Class recap had no exactly grounded points")
    summary = MemorySummary(
        owner_user_id=meeting.owner_user_id,
        scope_type="class_meeting",
        scope_id=meeting.id,
        period_from=meeting.actual_start_at or meeting.scheduled_start_at,
        period_until=meeting.actual_end_at or meeting.scheduled_end_at,
        summary_text="\n".join(f"• {item['statement']}" for item in observations),
        observations=observations,
        evidence_refs=refs,
        dependency_hash=run.input_fingerprint,
        derivation_key=run.derivation_key,
        coverage={"point_count": len(observations), "span_count": len(spans)},
    )
    previous = list(
        (
            await session.execute(
                select(MemorySummary).where(
                    MemorySummary.owner_user_id == meeting.owner_user_id,
                    MemorySummary.scope_type == "class_meeting",
                    MemorySummary.scope_id == meeting.id,
                    MemorySummary.is_superseded == False,
                )
            )
        ).scalars().all()
    )
    session.add(summary)
    await session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    for item in previous:
        item.is_superseded = True
        item.invalidated_at = now
        item.superseded_by = summary.id
        session.add(item)
    meeting.summary_id = summary.id
    meeting.updated_at = now
    session.add(meeting)
    await upsert_search_document(
        session,
        source_type="memory_summary",
        source_id=summary.id,
        title=f"{course.display_name} class recap",
        content=summary.summary_text,
        occurred_at=meeting.actual_start_at or meeting.scheduled_start_at,
        version=int(RECAP_VERSION),
        metadata={
            "owner_user_id": str(meeting.owner_user_id),
            "class_meeting_id": str(meeting.id),
            "course_section_id": str(course.id),
            "evidence_refs": refs,
        },
    )
    await complete_derivation(
        session,
        run,
        attempt,
        output_refs={"memory_summary_id": str(summary.id), "point_count": len(observations)},
    )
    return summary


async def project_shared_class_recap(
    session: AsyncSession, *, capture: Capture, meeting: ClassMeeting,
) -> bool:
    """Render existing grounded memory as a School view; perform no second AI pass."""
    from app.models.intelligence import MemoryReading
    from app.services.context import copy_context, copy_policy, lineage_permits
    from app.services.derivations import fingerprint
    from app.services.memory_dependencies import depend

    readings = (await session.execute(select(MemoryReading).where(
        MemoryReading.owner_user_id == capture.user_id, MemoryReading.capture_id == capture.id,
        MemoryReading.status == "completed", MemoryReading.is_superseded == False,
    ).order_by(MemoryReading.created_at))).scalars().all()
    points, refs, retained = [], [], []
    for reading in readings:
        if not await lineage_permits(session, capture.user_id, "memory_reading", reading.id, None, processing=True):
            continue
        span = await session.get(EvidenceSpan, reading.evidence_span_id) if reading.evidence_span_id else None
        if span is None:
            continue
        for observation in reading.observations:
            quote = observation.get("quote") or ""
            if not observation.get("grounding_exact") or quote not in span.text:
                continue
            points.append({"statement": observation["statement"], "evidence_span_id": str(span.id),
                           "evidence_quote": quote, "reading_id": str(reading.id)})
            refs.append({"evidence_span_id": str(span.id), "page_number": span.page_number,
                         "start_seconds": span.start_seconds, "end_seconds": span.end_seconds,
                         "speaker_label": span.speaker_label, "locator": span.locator})
        retained.append(reading)
    if not points:
        return False  # Interpretation may still be pending; its completion calls this again.
    key = fingerprint({"processor": "school.shared_recap.v1", "meeting": str(meeting.id), "points": points})
    summary = await session.scalar(select(MemorySummary).where(
        MemorySummary.owner_user_id == capture.user_id, MemorySummary.derivation_key == key,
    ))
    if summary is None:
        summary = MemorySummary(owner_user_id=capture.user_id, scope_type="class_meeting", scope_id=meeting.id,
            period_from=meeting.actual_start_at or meeting.scheduled_start_at,
            period_until=meeting.actual_end_at or meeting.scheduled_end_at,
            summary_text="\n".join(f"• {point['statement']}" for point in points[:100]),
            observations=points[:100], evidence_refs=refs[:100], dependency_hash=key, derivation_key=key,
            coverage={"point_count": min(100, len(points)), "available_points": len(points),
                      "basis": "shared_grounded_memory", "semantic_completeness": "unverified"})
        session.add(summary)
        await session.flush()
        previous = (await session.execute(select(MemorySummary).where(
            MemorySummary.owner_user_id == capture.user_id, MemorySummary.scope_type == "class_meeting",
            MemorySummary.scope_id == meeting.id, MemorySummary.id != summary.id,
            MemorySummary.is_superseded == False,
        ))).scalars().all()
        for prior in previous:
            prior.is_superseded, prior.superseded_by = True, summary.id
            session.add(prior)
        for reading in retained:
            await depend(session, capture.user_id, "memory_reading", reading.id, "memory_summary", summary.id)
        await copy_context(session, from_type="capture", from_id=capture.id,
                           to_type="memory_summary", to_id=summary.id)
        await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                          to_type="memory_summary", to_id=summary.id)
        await upsert_search_document(session, source_type="memory_summary", source_id=summary.id,
            title="Class recap", content=summary.summary_text, occurred_at=summary.period_from,
            metadata={"owner_user_id": str(capture.user_id), "basis": "shared_grounded_memory"})
    meeting.summary_id = summary.id
    session.add(meeting)
    await session.flush()
    return True
