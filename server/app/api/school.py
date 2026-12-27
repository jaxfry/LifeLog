import uuid
from datetime import date, datetime, time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.config import settings
from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, CommitmentProgress, ContentChunk, FileAttachment, PlanBlock
from app.models.intelligence import MemorySummary
from app.models.planning import PlanningProfile, WorkBreakdownItem
from app.models.school import (
    AcademicSourceLink,
    AcademicSubmission,
    AcademicSubmissionState,
    AcademicTerm,
    AcademicWork,
    ClassMeeting,
    CourseMeetingPattern,
    CourseSection,
    LearningObjective,
)
from app.models.sources import SourceConnection
from app.services import school as school_service
from app.services.commitments import deadline_boundary
from app.services.readiness import ai_provider_configured, storage_readiness

router = APIRouter(prefix="/school")


class TermCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=160)
    slug: str | None = Field(default=None, max_length=80)
    timezone: str = Field(min_length=1, max_length=80)
    starts_on: date
    ends_on: date
    data: dict[str, Any] = Field(default_factory=dict)


class CourseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    term_id: uuid.UUID | None = None
    timezone: str = Field(default="UTC", max_length=80)
    display_name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=80)
    code: str | None = Field(default=None, max_length=80)
    section: str | None = Field(default=None, max_length=80)
    color: str | None = Field(default=None, max_length=40)
    room: str | None = Field(default=None, max_length=120)
    data: dict[str, Any] = Field(default_factory=dict)


class MeetingPatternCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weekday: int = Field(ge=0, le=6)
    starts_at: time
    ends_at: time
    effective_from: date
    effective_until: date | None = None
    room: str | None = Field(default=None, max_length=120)


MeetingStatus = Literal["scheduled", "recording", "processing", "ready", "cancelled", "missed"]


class ClassMeetingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_section_id: uuid.UUID
    scheduled_start_at: datetime
    scheduled_end_at: datetime | None = None
    capture_id: uuid.UUID | None = None
    status: MeetingStatus = "scheduled"
    data: dict[str, Any] = Field(default_factory=dict)


class AcademicWorkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_section_id: uuid.UUID | None = None
    course_name: str | None = Field(default=None, min_length=1, max_length=200)
    term_id: uuid.UUID | None = None
    timezone: str = Field(default="UTC", max_length=80)
    title: str = Field(min_length=1, max_length=500)
    description: str | None = Field(default=None, max_length=1_000_000)
    kind: Literal["assignment", "test", "quiz", "project", "reading", "practice", "other"] = "assignment"
    due_at: datetime | None = None
    not_before: datetime | None = None
    submission_method: str | None = Field(default=None, max_length=200)
    weighting_percent: float | None = Field(default=None, ge=0, le=100)
    estimate_min_minutes: int | None = Field(default=None, ge=0)
    estimate_max_minutes: int | None = Field(default=None, ge=0)
    estimate_source: str | None = Field(default=None, max_length=100)
    difficulty: str | None = Field(default=None, max_length=100)
    data: dict[str, Any] = Field(default_factory=dict)


class AcademicWorkView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    academic_work: AcademicWork
    commitment: Commitment
    course: CourseSection
    is_overdue: bool = False


SubmissionState = Literal["unknown", "draft", "submitted", "returned", "reclaimed", "graded", "missing"]


class SubmissionStateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: SubmissionState
    attempt_key: str = Field(default="default", min_length=1, max_length=100)
    observed_at: datetime | None = None
    source_record_id: uuid.UUID | None = None
    evidence_span_id: uuid.UUID | None = None
    is_inferred: bool = False
    data: dict[str, Any] = Field(default_factory=dict)


class WorkOutcomeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["worked", "finished", "submitted"]
    minutes: int | None = Field(default=None, ge=1, le=240)
    note: str | None = Field(default=None, max_length=2000)
    observed_at: datetime | None = None


class SchoolDashboard(BaseModel):
    generated_at: datetime
    next_meeting: ClassMeeting | None
    upcoming_meetings: list[ClassMeeting]
    open_work: list[AcademicWorkView]
    overdue_count: int


def _bad_request(exc: ValueError) -> HTTPException:
    message = str(exc)
    code = status.HTTP_404_NOT_FOUND if message.endswith("not found") else status.HTTP_400_BAD_REQUEST
    return HTTPException(status_code=code, detail=message)


@router.get("/readiness")
async def get_school_readiness(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return independent, plain-language setup gates for the School clients."""
    term = (
        await session.execute(
            select(AcademicTerm)
            .where(AcademicTerm.owner_user_id == user.id, AcademicTerm.is_active == True)
            .order_by(col(AcademicTerm.starts_on).desc())
        )
    ).scalars().first()
    course_count = (
        await session.execute(
            select(func.count()).select_from(CourseSection).where(
                CourseSection.owner_user_id == user.id,
                CourseSection.is_active == True,
            )
        )
    ).scalar_one()
    timetable_count = (
        await session.execute(
            select(func.count()).select_from(CourseMeetingPattern).where(
                CourseMeetingPattern.owner_user_id == user.id,
            )
        )
    ).scalar_one()
    source_count = (
        await session.execute(
            select(func.count()).select_from(SourceConnection).where(
                SourceConnection.user_id == user.id,
                SourceConnection.is_active == True,
                SourceConnection.status == "active",
            )
        )
    ).scalar_one()
    profile = (
        await session.execute(
            select(PlanningProfile).where(PlanningProfile.owner_user_id == user.id)
        )
    ).scalars().first()
    storage = storage_readiness()
    provider_ready = ai_provider_configured()
    recording_acknowledged = bool(
        term and (term.data or {}).get("recording_permission_acknowledged")
    )
    capabilities = [
        {
            "key": "server_preservation",
            "label": "Server preservation",
            "status": "ready" if storage["status"] == "ok" else "attention",
            "detail": f"{storage['free_gb']} GB free" if storage["free_gb"] is not None else "Storage is not writable",
        },
        {
            "key": "school_context",
            "label": "School context",
            "status": "ready" if term and course_count else "needs_setup",
            "detail": f"{course_count} course(s)" if term else "Add the school year",
        },
        {
            "key": "timetable",
            "label": "Class timetable",
            "status": "ready" if timetable_count else "needs_setup",
            "detail": f"{timetable_count} weekly class time(s)" if timetable_count else "Add at least one class time",
        },
        {
            "key": "planning",
            "label": "Study planning",
            "status": "ready" if profile else "needs_setup",
            "detail": profile.timezone if profile else "Choose capacity and quiet hours",
        },
        {
            "key": "recording_privacy",
            "label": "Optional recording permission",
            "status": "ready" if recording_acknowledged else "optional",
            "detail": "Acknowledged" if recording_acknowledged else "Only needed if you choose to record others",
        },
        {
            "key": "transcription",
            "label": "Class transcription",
            "status": "ready" if settings.TRANSCRIPTION_BACKEND == "whisperx" or provider_ready else "limited",
            "detail": settings.TRANSCRIPTION_BACKEND,
        },
        {
            "key": "document_processing",
            "label": "Whiteboard/PDF processing",
            "status": "ready" if provider_ready else "limited",
            "detail": (
                "Vision + document text"
                if provider_ready
                else "PDF/text only until a vision provider is configured"
            ),
        },
        {
            "key": "assignment_source",
            "label": "Assignment source",
            "status": "ready",
            "detail": f"Manual + {source_count} connected source(s)" if source_count else "Manual capture",
        },
        {
            "key": "assistant",
            "label": "School assistant",
            "status": "ready" if provider_ready else "limited",
            "detail": "Configured" if provider_ready else "Add an AI provider key",
        },
        {
            "key": "notifications",
            "label": "Notifications",
            "status": "device_check" if profile else "needs_setup",
            "detail": (
                "Server policy ready; confirm this device allowed notifications"
                if profile
                else "Set planning preferences first"
            ),
        },
    ]
    blocking = {"server_preservation", "school_context", "planning"}
    overall = "ready" if all(
        item["status"] == "ready" for item in capabilities if item["key"] in blocking
    ) else "needs_setup"
    return {"status": overall, "capabilities": capabilities, "primary_input": "quick_capture",
            "lesson_recording_required": False, "text_capture_requires_school_setup": False}


# --- School activation: inferred + ratified, default off (AU) -------------
# The proposal surface. GET never mints an area; ratify/reject are the
# one-tap decisions; timetable proposals are inferred, not typed.

@router.get("/activation")
async def get_school_activation(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.school_activation import (
        migrate_legacy_school,
        propose_school_from_evidence,
        school_status,
    )

    status_value = await school_status(session, user.id)
    if status_value["reason"] == "legacy_data":
        status_value = await migrate_legacy_school(session, user.id)
        await session.commit()
    elif status_value["state"] == "off":
        status_value = await propose_school_from_evidence(session, user.id)
        await session.commit()
    return status_value


@router.post("/activation/ratify")
async def ratify_school_activation(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.school_activation import ratify_school

    result = await ratify_school(session, user.id)
    await session.commit()
    return result


@router.post("/activation/reject")
async def reject_school_activation(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.school_activation import reject_school

    result = await reject_school(session, user.id)
    await session.commit()
    return result


@router.post("/timetable/infer")
async def infer_school_timetable(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.school_activation import infer_timetable_proposals

    proposals = await infer_timetable_proposals(session, user.id)
    await session.commit()
    return {"proposals": proposals}


@router.post("/timetable/proposals/{proposal_id}/ratify")
async def ratify_timetable_proposal(
    proposal_id: str,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.school_activation import decide_timetable_proposal

    try:
        proposal = await decide_timetable_proposal(session, user.id, proposal_id, accept=True)
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc
    await session.commit()
    return {"proposal": proposal}


@router.post("/timetable/proposals/{proposal_id}/reject")
async def reject_timetable_proposal(
    proposal_id: str,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.school_activation import decide_timetable_proposal

    try:
        proposal = await decide_timetable_proposal(session, user.id, proposal_id, accept=False)
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc
    await session.commit()
    return {"proposal": proposal}


@router.post("/setup", status_code=status.HTTP_201_CREATED)
async def setup_school(
    body: TermCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> AcademicTerm:
    try:
        term = await school_service.create_term(
            session,
            owner_user_id=user.id,
            **body.model_dump(),
        )
        await session.commit()
        await session.refresh(term)
        return term
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc


@router.post("/terms", response_model=AcademicTerm, status_code=status.HTTP_201_CREATED)
async def create_term(
    body: TermCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> AcademicTerm:
    return await setup_school(body, session, user)


@router.get("/terms", response_model=list[AcademicTerm])
async def get_terms(
    include_inactive: bool = False,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[AcademicTerm]:
    return await school_service.list_terms(session, user.id, include_inactive=include_inactive)


@router.post("/courses", response_model=CourseSection, status_code=status.HTTP_201_CREATED)
async def create_course(
    body: CourseCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> CourseSection:
    try:
        values = body.model_dump(exclude={"timezone"})
        term = await school_service.resolve_manual_term(
            session, owner_user_id=user.id, term_id=body.term_id, timezone=body.timezone,
        )
        values["term_id"] = term.id
        course = await school_service.create_course_section(
            session,
            owner_user_id=user.id,
            **values,
        )
        await session.commit()
        await session.refresh(course)
        return course
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc


@router.get("/courses", response_model=list[CourseSection])
async def get_courses(
    term_id: uuid.UUID | None = None,
    include_inactive: bool = False,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[CourseSection]:
    if term_id is not None and await school_service.owned_term(session, term_id, user.id) is None:
        raise HTTPException(status_code=404, detail="Term not found")
    return await school_service.list_courses(
        session,
        user.id,
        term_id=term_id,
        include_inactive=include_inactive,
    )


@router.get("/courses/{course_id}")
async def get_course_detail(
    course_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    course = await school_service.owned_course(session, course_id, user.id)
    if course is None:
        raise HTTPException(status_code=404, detail="Course not found")
    patterns = list(
        (
            await session.execute(
                select(CourseMeetingPattern)
                .where(CourseMeetingPattern.course_section_id == course.id)
                .order_by(CourseMeetingPattern.weekday, CourseMeetingPattern.starts_at)
            )
        ).scalars().all()
    )
    meetings = list(
        (
            await session.execute(
                select(ClassMeeting)
                .where(
                    ClassMeeting.owner_user_id == user.id,
                    ClassMeeting.course_section_id == course.id,
                )
                .order_by(col(ClassMeeting.scheduled_start_at).desc())
                .limit(30)
            )
        ).scalars().all()
    )
    objectives = list(
        (
            await session.execute(
                select(LearningObjective)
                .where(
                    LearningObjective.owner_user_id == user.id,
                    LearningObjective.course_section_id == course.id,
                )
                .order_by(col(LearningObjective.introduced_at).desc())
            )
        ).scalars().all()
    )
    work = await get_work(course.id, True, session, user)
    return {
        "course": course,
        "meeting_patterns": patterns,
        "meetings": meetings,
        "learning_objectives": objectives,
        "work": work,
    }


@router.post(
    "/courses/{course_id}/meeting-patterns",
    response_model=CourseMeetingPattern,
    status_code=status.HTTP_201_CREATED,
)
async def create_meeting_pattern(
    course_id: uuid.UUID,
    body: MeetingPatternCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> CourseMeetingPattern:
    try:
        pattern = await school_service.add_meeting_pattern(
            session,
            owner_user_id=user.id,
            course_section_id=course_id,
            **body.model_dump(),
        )
        await school_service.materialize_upcoming_meetings(
            session,
            owner_user_id=user.id,
        )
        await session.commit()
        await session.refresh(pattern)
        return pattern
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc


@router.post("/meetings", response_model=ClassMeeting, status_code=status.HTTP_201_CREATED)
async def create_meeting(
    body: ClassMeetingCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> ClassMeeting:
    try:
        meeting = await school_service.create_class_meeting(
            session,
            owner_user_id=user.id,
            **body.model_dump(),
        )
        await session.commit()
        await session.refresh(meeting)
        return meeting
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc


@router.get("/meetings", response_model=list[ClassMeeting])
async def get_meetings(
    course_id: uuid.UUID | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[ClassMeeting]:
    statement = select(ClassMeeting).where(ClassMeeting.owner_user_id == user.id)
    if course_id is not None:
        statement = statement.where(ClassMeeting.course_section_id == course_id)
    if start_at is not None:
        statement = statement.where(ClassMeeting.scheduled_start_at >= school_service.normalize_datetime(start_at))
    if end_at is not None:
        statement = statement.where(ClassMeeting.scheduled_start_at < school_service.normalize_datetime(end_at))
    return list(
        (
            await session.execute(
                statement.order_by(col(ClassMeeting.scheduled_start_at).asc()).limit(limit)
            )
        ).scalars().all()
    )


@router.get("/meetings/{meeting_id}")
async def get_meeting_detail(
    meeting_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    meeting = await session.get(ClassMeeting, meeting_id)
    if meeting is None or meeting.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="Class meeting not found")
    course = await school_service.owned_course(session, meeting.course_section_id, user.id)
    capture = await session.get(Capture, meeting.capture_id) if meeting.capture_id else None
    artifacts: list[dict[str, Any]] = []
    if capture is not None:
        rows = (
            await session.execute(
                select(CaptureArtifact, FileAttachment)
                .join(FileAttachment, FileAttachment.id == CaptureArtifact.file_id)
                .where(CaptureArtifact.capture_id == capture.id)
                .order_by(CaptureArtifact.sequence)
            )
        ).all()
        for link, attachment in rows:
            chunks = list(
                (
                    await session.execute(
                        select(ContentChunk)
                        .where(ContentChunk.file_id == attachment.id, ContentChunk.is_superseded == False)
                        .order_by(ContentChunk.sequence)
                    )
                ).scalars().all()
            )
            spans = list(
                (
                    await session.execute(
                        select(EvidenceSpan).where(EvidenceSpan.source_chunk_id.in_([chunk.id for chunk in chunks]))
                    )
                ).scalars().all()
            ) if chunks else []
            span_by_chunk = {span.source_chunk_id: span for span in spans}
            artifacts.append(
                {
                    "link": link,
                    "attachment": attachment,
                    "chunks": [
                        {"chunk": chunk, "evidence_span": span_by_chunk.get(chunk.id)}
                        for chunk in chunks
                    ],
                }
            )
    summary = await session.get(MemorySummary, meeting.summary_id) if meeting.summary_id else None
    objectives = list(
        (
            await session.execute(
                select(LearningObjective).where(
                    LearningObjective.owner_user_id == user.id,
                    LearningObjective.course_section_id == meeting.course_section_id,
                )
            )
        ).scalars().all()
    )
    return {
        "meeting": meeting,
        "course": course,
        "capture": capture,
        "artifacts": artifacts,
        "summary": summary,
        "learning_objectives": objectives,
    }


@router.post("/work", response_model=AcademicWorkView, status_code=status.HTTP_201_CREATED)
async def create_work(
    body: AcademicWorkCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> AcademicWorkView:
    if (
        body.estimate_min_minutes is not None
        and body.estimate_max_minutes is not None
        and body.estimate_max_minutes < body.estimate_min_minutes
    ):
        raise HTTPException(status_code=400, detail="Maximum estimate cannot be below minimum estimate")
    try:
        values = body.model_dump(exclude={"course_name", "term_id", "timezone"})
        if body.course_section_id is not None and (body.course_name is not None or body.term_id is not None):
            raise ValueError("Choose an existing course or enter a new course, not both")
        if body.course_section_id is None:
            course = await school_service.resolve_manual_course(
                session, owner_user_id=user.id, course_name=body.course_name,
                term_id=body.term_id, timezone=body.timezone,
            )
            values["course_section_id"] = course.id
        work, commitment = await school_service.create_academic_work(
            session,
            owner_user_id=user.id,
            **values,
        )
        course = await school_service.owned_course(session, work.course_section_id, user.id)
        if course is None:
            raise ValueError("Course not found")
        await session.commit()
        await session.refresh(work)
        await session.refresh(commitment)
        return AcademicWorkView(
            academic_work=work,
            commitment=commitment,
            course=course,
        )
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc


@router.get("/work", response_model=list[AcademicWorkView])
async def get_work(
    course_id: uuid.UUID | None = None,
    include_completed: bool = False,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[AcademicWorkView]:
    statement = (
        select(AcademicWork, Commitment, CourseSection)
        .join(Commitment, Commitment.id == AcademicWork.commitment_id)
        .join(CourseSection, CourseSection.id == AcademicWork.course_section_id)
        .where(AcademicWork.owner_user_id == user.id)
    )
    if course_id is not None:
        statement = statement.where(AcademicWork.course_section_id == course_id)
    if not include_completed:
        statement = statement.where(Commitment.status.notin_(["completed", "cancelled"]))
    rows = (
        await session.execute(
            statement.order_by(col(Commitment.due_at).asc().nulls_last())
        )
    ).all()
    # EV: held/quarantined work never lists as the owner's schoolwork.
    from app.services.shared_device import surface_held_commitment_ids

    held_ids = await surface_held_commitment_ids(
        session, user.id, [commitment for _w, commitment, _c in rows])
    rows = [row for row in rows if row[1].id not in held_ids]
    now = school_service.normalize_datetime(datetime.now().astimezone())
    return [
        AcademicWorkView(
            academic_work=work,
            commitment=commitment,
            course=course,
            is_overdue=bool(now and deadline_boundary(commitment) and deadline_boundary(commitment) < now),
        )
        for work, commitment, course in rows
    ]


@router.get("/work/{work_id}")
async def get_work_detail(
    work_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    work = await session.get(AcademicWork, work_id)
    if work is None or work.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="Schoolwork not found")
    commitment = await session.get(Commitment, work.commitment_id)
    course = await school_service.owned_course(session, work.course_section_id, user.id)
    if commitment is None or commitment.owner_user_id != user.id or course is None:
        raise HTTPException(status_code=404, detail="Schoolwork not found")
    # EV: held work is unaddressable in detail too.
    from app.services.shared_device import surface_held_commitment_ids

    if commitment.id in await surface_held_commitment_ids(
            session, user.id, [commitment]):
        raise HTTPException(status_code=404, detail="Schoolwork not found")
    submissions = list(
        (
            await session.execute(
                select(AcademicSubmission).where(
                    AcademicSubmission.owner_user_id == user.id,
                    AcademicSubmission.academic_work_id == work.id,
                )
            )
        ).scalars().all()
    )
    submission_states = list(
        (
            await session.execute(
                select(AcademicSubmissionState)
                .where(AcademicSubmissionState.submission_id.in_([item.id for item in submissions]))
                .order_by(AcademicSubmissionState.observed_at)
            )
        ).scalars().all()
    ) if submissions else []
    progress = list(
        (
            await session.execute(
                select(CommitmentProgress)
                .where(
                    CommitmentProgress.owner_user_id == user.id,
                    CommitmentProgress.commitment_id == commitment.id,
                )
                .order_by(CommitmentProgress.observed_at)
            )
        ).scalars().all()
    )
    breakdown = list(
        (
            await session.execute(
                select(WorkBreakdownItem)
                .where(
                    WorkBreakdownItem.owner_user_id == user.id,
                    WorkBreakdownItem.commitment_id == commitment.id,
                )
                .order_by(WorkBreakdownItem.position)
            )
        ).scalars().all()
    )
    blocks = list(
        (
            await session.execute(
                select(PlanBlock)
                .where(
                    PlanBlock.owner_user_id == user.id,
                    PlanBlock.commitment_id == commitment.id,
                    PlanBlock.status != "cancelled",
                )
                .order_by(PlanBlock.start_at)
            )
        ).scalars().all()
    )
    source_links = list(
        (
            await session.execute(
                select(AcademicSourceLink).where(
                    AcademicSourceLink.owner_user_id == user.id,
                    AcademicSourceLink.object_type == "academic_work",
                    AcademicSourceLink.object_id == work.id,
                )
            )
        ).scalars().all()
    )
    evidence_span = None
    evidence_span_value = (commitment.data or {}).get("evidence_span_id")
    if evidence_span_value:
        try:
            evidence_span = (
                await session.execute(
                    select(EvidenceSpan)
                    .join(EvidenceDocument, EvidenceDocument.id == EvidenceSpan.document_id)
                    .where(
                        EvidenceSpan.id == uuid.UUID(str(evidence_span_value)),
                        EvidenceDocument.owner_user_id == user.id,
                    )
                )
            ).scalars().first()
        except ValueError:
            pass
    return {
        "academic_work": work,
        "commitment": commitment,
        "course": course,
        "submissions": submissions,
        "submission_history": submission_states,
        "progress": progress,
        "breakdown": breakdown,
        "plan_blocks": blocks,
        "source_links": source_links,
        "evidence_span": evidence_span,
    }


@router.post(
    "/work/{work_id}/submission-state",
    response_model=AcademicSubmission,
    status_code=status.HTTP_201_CREATED,
)
async def add_submission_state(
    work_id: uuid.UUID,
    body: SubmissionStateCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> AcademicSubmission:
    try:
        submission = await school_service.record_submission_state(
            session,
            owner_user_id=user.id,
            academic_work_id=work_id,
            **body.model_dump(),
        )
        await session.commit()
        await session.refresh(submission)
        return submission
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc


@router.post("/work/{work_id}/outcome")
async def record_work_outcome(
    work_id: uuid.UUID,
    body: WorkOutcomeCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        result = await school_service.record_user_outcome(
            session,
            owner_user_id=user.id,
            academic_work_id=work_id,
            **body.model_dump(),
        )
        await session.commit()
        return {
            "state": body.state,
            "commitment_status": result["commitment"].status,
            "verification": result.get("verification"),
            "submission_id": (
                str(result["submission"].id) if result.get("submission") is not None else None
            ),
            "progress_id": (
                str(result["progress"].id) if result.get("progress") is not None else None
            ),
        }
    except ValueError as exc:
        await session.rollback()
        raise _bad_request(exc) from exc


@router.get("/today", response_model=SchoolDashboard)
async def get_today(
    now: datetime | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SchoolDashboard:
    return SchoolDashboard.model_validate(
        await school_service.dashboard(session, user.id, now=now)
    )
