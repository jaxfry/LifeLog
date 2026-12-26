"""School adapts its domain records to shared capture and planning capabilities."""

import re
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import delete, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, ProcessingJob
from app.models.context import LifeArea
from app.models.evidence import EvidenceSpan
from app.models.files import Commitment, ContentChunk, FileAttachment
from app.models.ingest import Event, RawLog
from app.models.intelligence import MemorySummary
from app.models.retrieval import SearchDocument
from app.models.school import (
    AcademicSourceLink,
    AcademicSubmission,
    AcademicSubmissionState,
    AcademicTerm,
    AcademicWork,
    ClassMeeting,
    CourseSection,
    LearningObjective,
    MasteryObservation,
)
from app.services.capture_hooks import NoteContext
from app.services.context import copy_context, copy_policy, link_target, scoped_targets_query
from app.services.jobs import complete_job, skip_job, start_job
from app.services.planning_inputs import PlanningInputs
from app.services.school import create_academic_work, owned_course
from app.services.textnorm import canonical_key


def _key(value: str) -> str:
    return canonical_key(value)


async def _school_area(session: AsyncSession, user_id: uuid.UUID) -> LifeArea | None:
    return (await session.execute(select(LifeArea).where(
        LifeArea.user_id == user_id, LifeArea.slug == "school",
    ))).scalars().first()


async def school_active(session: AsyncSession, user_id: uuid.UUID) -> bool:
    """School is opt-in by evidence, not default-on (REAUDIT-c3 A7/C1).

    No school area => not active: a brand-new non-school life is not
    school-active until the user creates a term/area (create_term
    ensures the area) or ratifies a school link proposal. An existing
    area the user deactivated stays off.
    """
    area = await _school_area(session, user_id)
    return area is not None and area.is_active


async def school_planning_inputs(
    session: AsyncSession, owner_user_id: uuid.UUID, start_at: datetime,
    end_at: datetime, area_id: uuid.UUID | None,
) -> PlanningInputs:
    if not await school_active(session, owner_user_id):
        return PlanningInputs()
    meetings_query = select(ClassMeeting).where(
        ClassMeeting.owner_user_id == owner_user_id, ClassMeeting.status.notin_(["cancelled", "missed"]),
        ClassMeeting.scheduled_start_at < end_at, ClassMeeting.scheduled_end_at > start_at,
    )
    work_query = select(AcademicWork).where(AcademicWork.owner_user_id == owner_user_id)
    if area_id is not None:
        meetings_query = meetings_query.where(ClassMeeting.id.in_(scoped_targets_query(
            area_id=area_id, user_id=owner_user_id, target_type="class_meeting",
        )))
        work_query = work_query.where(AcademicWork.commitment_id.in_(scoped_targets_query(
            area_id=area_id, user_id=owner_user_id, target_type="commitment",
        )))
    meetings = list((await session.execute(meetings_query)).scalars())
    work = list((await session.execute(work_query)).scalars())
    return PlanningInputs(
        busy=[(item.scheduled_start_at, item.scheduled_end_at) for item in meetings],
        estimates={item.commitment_id: item.estimate_max_minutes or item.estimate_min_minutes
                   for item in work if item.estimate_max_minutes is not None or item.estimate_min_minutes is not None},
        revisions={"school": max((item.updated_at.isoformat() for item in [*meetings, *work]), default=None)},
    )


class SchoolCaptureObserver:
    async def validate(self, session: AsyncSession, user: User, hints: dict) -> None:
        try:
            course = await owned_course(session, uuid.UUID(str(hints["course_section_id"])), user.id) if hints.get(
                "course_section_id"
            ) else None
            if hints.get("course_section_id") and course is None:
                raise HTTPException(status_code=400, detail="Unknown School course")
            if hints.get("class_meeting_id"):
                meeting = await session.get(ClassMeeting, uuid.UUID(str(hints["class_meeting_id"])))
                if meeting is None or meeting.owner_user_id != user.id:
                    raise HTTPException(status_code=400, detail="Unknown School class meeting")
                if course and meeting.course_section_id != course.id:
                    raise HTTPException(status_code=400, detail="School class meeting does not match the course")
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="School context IDs must be UUIDs") from exc

    async def saved(self, session: AsyncSession, capture: Capture) -> None:
        value = (capture.context_hints or {}).get("class_meeting_id")
        if not value:
            return
        meeting = await session.get(ClassMeeting, uuid.UUID(str(value)))
        if meeting is None or meeting.owner_user_id != capture.user_id:
            raise ValueError("Class meeting unavailable")
        if meeting.capture_id is not None and meeting.capture_id != capture.id:
            raise HTTPException(status_code=409, detail="School class meeting already has a capture")
        meeting.capture_id = capture.id
        meeting.actual_start_at = meeting.actual_start_at or capture.captured_at
        if meeting.status == "scheduled":
            meeting.status = "recording"
        meeting.updated_at = datetime.now(UTC).replace(tzinfo=None)
        session.add(meeting)

    async def changed(self, session: AsyncSession, capture: Capture) -> None:
        meeting = (await session.execute(select(ClassMeeting).where(
            ClassMeeting.owner_user_id == capture.user_id, ClassMeeting.capture_id == capture.id,
        ))).scalars().first()
        if meeting is None:
            return
        if (capture.privacy or {}).get("excluded") and meeting.summary_id:
            await session.execute(update(SearchDocument).where(
                SearchDocument.owner_user_id == capture.user_id,
                SearchDocument.source_type == "memory_summary", SearchDocument.source_id == meeting.summary_id,
            ).values(is_superseded=True))
        if capture.status == "ready":
            meeting.status = "ready"
        elif capture.status in {"processing", "awaiting_review", "partially_ready", "failed"}:
            meeting.status = "processing"
        elif capture.status in {"preserved", "uploading"}:
            meeting.status = "recording"
        elif capture.status == "cancelled":
            meeting.status = "cancelled"
        meeting.updated_at = datetime.now(UTC).replace(tzinfo=None)
        session.add(meeting)

    async def note_context(self, session: AsyncSession, capture: Capture, text: str) -> NoteContext | None:
        course = await infer_capture_course(session, capture, text)
        school_match = re.search(
            r"\b(school|homework|hw|worksheet|assignment|quiz|exam|study|scholarship)\b", text, re.I,
        )
        if course is None and not school_match:
            return None
        area = await _school_area(session, capture.user_id)
        if area is None or not area.is_active:
            # Keyword/course evidence alone never creates or reactivates
            # the School area and never links the capture (A7): "medical
            # exam" and a parent researching "scholarship" must not file
            # into School. Record a ratifiable proposal on the capture
            # instead; linking waits for the user to have a school area.
            capture.classification = {
                **(capture.classification or {}),
                "school_link_proposal": {
                    "status": "proposed",
                    "source": "course_match" if course else "keyword",
                    "matched_term": school_match.group(1).casefold() if school_match else None,
                    "course_section_id": str(course.id) if course else None,
                },
            }
            session.add(capture)
            await session.flush()
            # Aggregate into a ratifiable proposal only past the evidence
            # bar (AU); a single keyword proposes nothing visible.
            from app.services.school_activation import propose_school_from_evidence
            await propose_school_from_evidence(session, capture.user_id)
            return None
        # Area exists and is active: the user has ratified school as
        # part of their life, so recognition may link into it.
        await link_target(session, area.id, "capture", capture.id, source="recognition_rule")
        term = await session.get(AcademicTerm, course.term_id) if course else None
        return NoteContext(
            key=str(course.id) if course else "general", timezone=term.timezone if term else None,
            data={"course_section_id": str(course.id) if course else None, "life_area_id": str(area.id)},
        )

    async def attach_task(
        self, session: AsyncSession, capture: Capture, commitment: Commitment, context: NoteContext,
    ) -> None:
        course_id = context.data.get("course_section_id")
        if not context.data.get("life_area_id"):
            return
        await link_target(session, uuid.UUID(context.data["life_area_id"]), "commitment", commitment.id)
        if not course_id or (commitment.data.get("auto_activated")
                             and commitment.data.get("fulfillment_action") in {"pay", "send", "deliver"}):
            return
        existing = (await session.execute(select(AcademicWork).where(
            AcademicWork.commitment_id == commitment.id,
        ))).scalars().first()
        if existing is None:
            work, _ = await create_academic_work(
                session, owner_user_id=capture.user_id, course_section_id=uuid.UUID(course_id),
                title=commitment.title, due_at=commitment.due_at, not_before=commitment.not_before,
                kind="quiz" if re.search(r"\bquiz\b", commitment.title, re.I) else (
                    "test" if re.search(r"\b(?:test|exam)\b", commitment.title, re.I) else "assignment"
                ),
                existing_commitment_id=commitment.id, data=commitment.data,
            )
            commitment.data = {**commitment.data, "academic_work_id": str(work.id)}
            await copy_policy(session, user_id=capture.user_id, from_type="capture", from_id=capture.id,
                              to_type="academic_work", to_id=work.id)
        inferred = set((capture.classification or {}).get("recognized_course_ids", [])) | {course_id}
        capture.classification = {**capture.classification, "recognized_course_ids": sorted(inferred)}
        if not capture.context_hints.get("course_section_id") or capture.context_hints.get("course_hint_origin"):
            hints = {**capture.context_hints}
            if len(inferred) == 1:
                hints.update(course_section_id=course_id, course_hint_origin="recognition")
            else:
                hints.pop("course_section_id", None)
                hints.pop("course_hint_origin", None)
            capture.context_hints = hints
        session.add(capture)

    async def process_event(self, session: AsyncSession, event: Event, raw: RawLog) -> None:
        from app.services.progress_inference import infer_school_progress_from_event
        from app.services.school_reconciliation import reconcile_school_observation

        if event.owner_user_id and await school_active(session, event.owner_user_id):
            await reconcile_school_observation(session, event, raw)
            await infer_school_progress_from_event(session, event)

    async def enrich_artifact(
        self, session: AsyncSession, attachment: FileAttachment, capture: Capture | None, version: int,
    ) -> None:
        if capture and capture.user_id and await school_active(session, capture.user_id):
            await enrich_school_artifact(session, attachment, capture, version)

    async def recap(self, session: AsyncSession, capture: Capture | None) -> None:
        from app.services.school_recaps import maybe_generate_class_recap

        if capture and capture.user_id and await school_active(session, capture.user_id):
            await maybe_generate_class_recap(session, capture)

    async def erase(
        self, session: AsyncSession, capture: Capture, span_ids: set[uuid.UUID], commitment_ids: set[uuid.UUID],
    ) -> dict[str, set[uuid.UUID]]:
        meetings = list((await session.execute(select(ClassMeeting).where(
            ClassMeeting.owner_user_id == capture.user_id, ClassMeeting.capture_id == capture.id,
        ))).scalars())
        summaries = {meeting.summary_id for meeting in meetings if meeting.summary_id}
        work_ids = set((await session.execute(select(AcademicWork.id).where(
            AcademicWork.owner_user_id == capture.user_id, AcademicWork.commitment_id.in_(commitment_ids),
        ))).scalars())
        submissions = set((await session.execute(select(AcademicSubmission.id).where(
            AcademicSubmission.owner_user_id == capture.user_id,
            or_(AcademicSubmission.academic_work_id.in_(work_ids), AcademicSubmission.evidence_span_id.in_(span_ids)),
        ))).scalars())
        objectives = set((await session.execute(select(LearningObjective.id).where(
            LearningObjective.owner_user_id == capture.user_id, LearningObjective.evidence_span_id.in_(span_ids),
        ))).scalars())
        await session.execute(delete(MasteryObservation).where(
            MasteryObservation.learning_objective_id.in_(objectives),
        ))
        await session.execute(delete(LearningObjective).where(LearningObjective.id.in_(objectives)))
        await session.execute(delete(AcademicSubmissionState).where(
            AcademicSubmissionState.submission_id.in_(submissions),
        ))
        await session.execute(delete(AcademicSubmission).where(AcademicSubmission.id.in_(submissions)))
        await session.execute(delete(AcademicSourceLink).where(
            AcademicSourceLink.owner_user_id == capture.user_id,
            AcademicSourceLink.object_id.in_(work_ids | submissions | objectives),
        ))
        await session.execute(delete(AcademicWork).where(AcademicWork.id.in_(work_ids)))
        for meeting in meetings:
            meeting.summary_id = None
            meeting.capture_id = None
            meeting.status = "scheduled"
            meeting.data = {**meeting.data, "capture_deleted": True}
            session.add(meeting)
        await session.flush()
        await session.execute(delete(MemorySummary).where(MemorySummary.id.in_(summaries)))
        return {"academic_work": work_ids, "academic_submission": submissions,
                "learning_objective": objectives, "memory_summary": summaries,
                "class_meeting": {meeting.id for meeting in meetings}}


async def infer_capture_course(session: AsyncSession, capture: Capture, text: str) -> CourseSection | None:
    """Use explicit unique course names/aliases, never silently choose between matches."""
    courses = list((await session.execute(select(CourseSection).join(
        AcademicTerm, AcademicTerm.id == CourseSection.term_id,
    ).where(
        CourseSection.owner_user_id == capture.user_id, CourseSection.is_active == True,
        AcademicTerm.starts_on <= capture.captured_at.date(), AcademicTerm.ends_on >= capture.captured_at.date(),
    ))).scalars().all())
    explicit = (capture.context_hints or {}).get("course_section_id")
    if explicit and not (capture.context_hints or {}).get("course_hint_origin"):
        return next((course for course in courses if str(course.id) == str(explicit)), None)
    tokens = set(_key(text).split())
    matches = []
    for course in courses:
        aliases = [course.display_name, course.code or "", *((course.data or {}).get("aliases") or [])]
        if any(
            len(word) >= 4 and any(token == word or (len(token) >= 3 and word.startswith(token)) for token in tokens)
            for alias in aliases if isinstance(alias, str) for word in _key(alias).split()
            if word not in {"class", "school", "course", "advanced", "studies"}
        ):
            matches.append(course)
    return matches[0] if len(matches) == 1 else None


async def enrich_school_artifact(
    session: AsyncSession,
    attachment: FileAttachment,
    capture: Capture | None,
    version: int,
) -> None:
    if capture is None or capture.user_id is None:
        return
    from app.core.config import settings

    if settings.INCREMENTAL_INTELLIGENCE_ENABLED:
        # Semantic understanding belongs to the shared complete-document run.
        # Accepted work receives domain facets through attach_task, without a
        # second model interpreting a truncated file independently.
        return
    course_id_value = (capture.context_hints or {}).get("course_section_id")
    if not course_id_value:
        from app.services.school_support import infer_capture_course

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

