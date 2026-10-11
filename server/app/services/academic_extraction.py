import json
import uuid

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.evidence import EvidenceSpan
from app.models.files import ContentChunk, FileAttachment
from app.models.school import AcademicTerm, CourseSection, LearningObjective
from app.services.academic_contracts import AcademicExtraction
from app.services.academic_dates import resolve_academic_date_phrase
from app.services.ai import call_llm
from app.services.context import link_target
from app.services.grounding import align_evidence_quote
from app.services.inbox import upsert_review_item
from app.services.model_router import ModelRole

ACADEMIC_EXTRACTION_VERSION = 1


async def extract_academic_memory(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    attachment: FileAttachment,
    course: CourseSection,
    chunks: list[ContentChunk],
    evidence_spans: dict[uuid.UUID, EvidenceSpan],
    timezone: str,
) -> int:
    """Propose typed School state grounded in exact immutable spans."""
    text = "\n\n".join(
        f"[chunk:{chunk.id}]\n{chunk.content}" for chunk in chunks
    )[:40_000]
    if not text.strip():
        return 0
    schema = AcademicExtraction.model_json_schema()
    response = await call_llm(
        db_session=session,
        system_prompt=(
            "Extract only academic work and learning objectives explicitly stated in the supplied "
            "course evidence. Never turn examples or vague intentions into assignments. Preserve the "
            "exact due-date phrase and distinguish exact, date-only, relative, and unknown precision. "
            f"Resolve relative dates using timezone {timezone!r} only when the evidence anchors them. "
            "Every item needs a short verbatim evidence_quote. Return only JSON matching this schema:\n"
            f"{json.dumps(schema)}"
        ),
        user_prompt=text,
        session_context={
            "operation": "academic_extraction",
            "owner_user_id": owner_user_id,
            "source_file_id": attachment.id,
            "course_section_id": course.id,
        },
        cache_key=f"academic:{attachment.content_hash}:{attachment.processing_version}",
        max_tokens=4096,
        role=ModelRole.EXTRACTION,
    )
    cleaned = response.strip().removeprefix("```json").removesuffix("```").strip()
    try:
        extraction = AcademicExtraction.model_validate_json(cleaned)
    except ValidationError as exc:
        raise RuntimeError(f"AI returned invalid academic extraction: {exc}") from exc
    created = 0
    for index, candidate in enumerate(extraction.schoolwork):
        span = _grounded_span(candidate.evidence_quote, chunks, evidence_spans)
        if span is None:
            continue
        resolved_due_at, resolved_precision = resolve_academic_date_phrase(
            candidate.original_due_phrase,
            observed_at=attachment.created_at,
            timezone_name=timezone,
        )
        source_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"lifelog:academic:{attachment.id}:{attachment.processing_version}:{index}",
        )
        await upsert_review_item(
            session,
            user_id=owner_user_id,
            kind="proposed_action",
            source_type="academic_work_candidate",
            source_id=source_id,
            title=f"Add schoolwork: {candidate.title}",
            summary=candidate.evidence_quote,
            payload={
                "action": {
                    "type": "create_schoolwork",
                    "course_section_id": str(course.id),
                    "title": candidate.title,
                    "description": candidate.description,
                    "kind": candidate.kind,
                    "due_at": resolved_due_at.isoformat() if resolved_due_at else None,
                    "not_before": candidate.not_before.isoformat() if candidate.not_before else None,
                    "estimate_min_minutes": candidate.estimate_min_minutes,
                    "estimate_max_minutes": candidate.estimate_max_minutes,
                    "evidence_span_id": str(span.id),
                    "source_file_id": str(attachment.id),
                    "date_precision": resolved_precision,
                    "original_due_phrase": candidate.original_due_phrase,
                    "timezone_assumption": timezone,
                    "confidence": candidate.confidence,
                }
            },
            consequential=True,
            confidence=candidate.confidence,
            priority="high" if candidate.due_at else "normal",
            choices=[
                {"id": "accept", "label": "Add to School"},
                {"id": "reject", "label": "Not schoolwork"},
            ],
        )
        created += 1
    term = await session.get(AcademicTerm, course.term_id)
    existing_objectives = (
        (
            await session.execute(
                select(LearningObjective).where(
                    LearningObjective.owner_user_id == owner_user_id,
                    LearningObjective.course_section_id == course.id,
                )
            )
        )
        .scalars()
        .all()
    )
    for candidate in extraction.learning_objectives:
        if candidate.confidence < 0.8:
            continue
        span = _grounded_span(candidate.evidence_quote, chunks, evidence_spans)
        if span is None:
            continue
        normalized = " ".join(candidate.description.casefold().split())
        objective = next(
            (item for item in existing_objectives if " ".join(item.description.casefold().split()) == normalized),
            None,
        )
        if objective is None:
            objective = LearningObjective(
                owner_user_id=owner_user_id,
                course_section_id=course.id,
                description=candidate.description,
                introduced_at=attachment.created_at,
                evidence_span_id=span.id,
            )
            session.add(objective)
            await session.flush()
            existing_objectives.append(objective)
            if term is not None:
                await link_target(
                    session,
                    term.life_area_id,
                    "learning_objective",
                    objective.id,
                    source="academic_extraction",
                    confidence=candidate.confidence,
                    data={"source_file_id": str(attachment.id), "evidence_span_id": str(span.id)},
                )
            created += 1
    return created


def _grounded_span(
    quote: str,
    chunks: list[ContentChunk],
    evidence_spans: dict[uuid.UUID, EvidenceSpan],
) -> EvidenceSpan | None:
    for chunk in chunks:
        match = align_evidence_quote(chunk.content, quote)
        if match is not None and match.method in {"exact", "whitespace_normalized"}:
            return evidence_spans.get(chunk.id)
    return None
