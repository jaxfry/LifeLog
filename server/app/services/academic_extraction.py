import json
import uuid
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.evidence import EvidenceSpan
from app.models.files import Commitment, ContentChunk, FileAttachment, MemoryProposal, Notification
from app.models.school import AcademicTerm, AcademicWork, CourseSection, LearningObjective
from app.services.academic_contracts import AcademicExtraction
from app.services.academic_dates import resolve_academic_date_phrase_detailed
from app.services.ai import call_llm
from app.services.context import link_target
from app.services.date_phrases import describe_resolution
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
    observed_at: datetime | None = None,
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
    term = await session.get(AcademicTerm, course.term_id)
    await session.execute(select(CourseSection.id).where(CourseSection.id == course.id).with_for_update(key_share=True))
    existing_work = (await session.execute(select(AcademicWork, Commitment).join(
        Commitment, Commitment.id == AcademicWork.commitment_id
    ).where(AcademicWork.owner_user_id == owner_user_id, AcademicWork.course_section_id == course.id))).all()
    generic = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_user_id, Commitment.source_file_id == attachment.id,
        Commitment.id.notin_(select(AcademicWork.commitment_id)),
        Commitment.status.in_(["suggested", "planned", "in_progress"]),
    ))).scalars().all()
    for candidate in extraction.schoolwork:
        span = _grounded_span(candidate.evidence_quote, chunks, evidence_spans)
        if span is None:
            continue
        phrase = candidate.original_due_phrase
        if phrase and " ".join(phrase.casefold().split()) not in " ".join(candidate.evidence_quote.casefold().split()):
            phrase = None
        resolution = resolve_academic_date_phrase_detailed(
            phrase,
            observed_at=observed_at or attachment.created_at,
            timezone_name=timezone,
        )
        resolved_due_at = (
            resolution.due_at if resolution.status not in {"conflict", "unknown"} else None
        )
        resolved_precision = resolution.precision if resolved_due_at else "unknown"
        identity = " ".join(candidate.title.casefold().split())
        matches = [(work, commitment) for work, commitment in existing_work
                   if " ".join(commitment.title.casefold().split()) == identity]
        existing = matches[0][1] if len(matches) == 1 else None
        if existing is not None and resolved_due_at is not None and existing.due_at == resolved_due_at:
            duplicates = [record for record in generic
                          if " ".join(record.title.casefold().split()) == identity and record.due_at == resolved_due_at]
            for duplicate in duplicates:
                duplicate.status = "cancelled"
                duplicate.data = {**duplicate.data, "duplicate_of_commitment_id": str(existing.id)}
                session.add(duplicate)
                for notice in (await session.execute(select(Notification).where(
                    Notification.commitment_id == duplicate.id, Notification.status == "pending",
                ))).scalars():
                    notice.status = "cancelled"
                    session.add(notice)
            for proposal in (await session.execute(select(MemoryProposal).where(
                MemoryProposal.file_id == attachment.id, MemoryProposal.kind == "commitment",
            ))).scalars():
                if " ".join(str(proposal.payload.get("title", "")).casefold().split()) == identity:
                    proposal.status = "rejected"
                    proposal.decided_at = datetime.now(UTC).replace(tzinfo=None)
                    proposal.payload = {**proposal.payload, "canonical_commitment_id": str(existing.id),
                                        "resolution": "duplicate_proposal"}
                    session.add(proposal)
                    for card in (await session.execute(select(ReviewItem).where(
                        ReviewItem.user_id == owner_user_id, ReviewItem.source_type == "memory_proposal",
                        ReviewItem.source_id == proposal.id, ReviewItem.status == "pending",
                    ))).scalars():
                        card.status = "dismissed"
                        session.add(card)
            existing.data = {**existing.data, "corroborating_evidence_span_ids": sorted(
                set(existing.data.get("corroborating_evidence_span_ids", [])) | {str(span.id)}
            )}
            session.add(existing)
            continue
        if existing is not None and existing.status in {"completed", "cancelled"}:
            existing = None
        revision = resolved_due_at.isoformat() if resolved_due_at else candidate.original_due_phrase
        source_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"lifelog:academic:{owner_user_id}:{course.id}:{identity}:{revision}",
        )
        matching_generic = [record for record in generic if " ".join(record.title.casefold().split()) == identity]
        reuse = matching_generic[0] if len(matching_generic) == 1 and existing is None else None
        review = await upsert_review_item(
            session,
            user_id=owner_user_id,
            kind="proposed_action",
            source_type="academic_work_candidate",
            source_id=source_id,
            title=f"Add schoolwork: {candidate.title}",
            summary=(
                f"{candidate.evidence_quote}\n{describe_resolution(resolution, phrase)}"
                if phrase else candidate.evidence_quote
            ),
            payload={
                "action": {
                    "type": "create_schoolwork",
                    "existing_commitment_id": str(existing.id) if existing else None,
                    "reuse_commitment_id": str(reuse.id) if reuse else None,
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
                    **resolution.as_data(),
                    "date_needs_review": bool(phrase) and resolution.needs_review,
                    "original_due_phrase": candidate.original_due_phrase,
                    "timezone_assumption": timezone,
                    "observed_at": (observed_at or attachment.created_at).isoformat(),
                    "confidence": candidate.confidence,
                }
            },
            consequential=True,
            confidence=candidate.confidence,
            life_area_id=term.life_area_id if term else None,
            priority="high" if candidate.due_at else "normal",
            choices=[
                {"id": "accept", "label": "Add to School"},
                {"id": "reject", "label": "Not schoolwork"},
            ],
        )
        # Shared extraction and the School lens describe one obligation. Keep
        # its exact source/claim lineage while delegating only the redundant card.
        proposals = (await session.execute(select(MemoryProposal).where(
            MemoryProposal.file_id == attachment.id, MemoryProposal.kind == "commitment",
        ))).scalars().all()
        for proposal in proposals:
            if " ".join(str(proposal.payload.get("title", "")).casefold().split()) != identity:
                continue
            if proposal.status == "pending":
                proposal.status = "rejected"
                proposal.decided_at = datetime.now(UTC).replace(tzinfo=None)
                proposal.payload = {**proposal.payload, "delegated_to_review_id": str(review.id),
                                    "resolution": "delegated_to_school_review"}
                session.add(proposal)
            cards = (await session.execute(select(ReviewItem).where(
                ReviewItem.user_id == owner_user_id, ReviewItem.source_type == "memory_proposal",
                ReviewItem.source_id == proposal.id, ReviewItem.status == "pending",
            ))).scalars().all()
            for card in cards:
                card.status = "dismissed"
                card.payload = {**card.payload, "delegated_to_review_id": str(review.id)}
                session.add(card)
        if reuse is not None:
            for notice in (await session.execute(select(Notification).where(
                Notification.commitment_id == reuse.id, Notification.status == "pending",
            ))).scalars():
                notice.status = "cancelled"
                session.add(notice)
        created += 1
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
