import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col, or_, select

from app.models.captures import Capture
from app.models.context import LifeArea
from app.models.files import Commitment
from app.models.kernel import Entity
from app.models.school import (
    AcademicSubmission,
    AcademicSubmissionState,
    AcademicTerm,
    AcademicWork,
    ClassMeeting,
    CourseMeetingPattern,
    CourseSection,
)
from app.services.commitments import ensure_due_reminder
from app.services.context import link_target, normalize_slug
from app.services.kernel import create_entity, get_current_entity_by_name


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def normalize_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def current_schoolwork_clause(current: datetime) -> ColumnElement[bool]:
    """A term ending archives old work; an explicit future deadline carries forward."""
    return (
        (CourseSection.is_active == True) & (AcademicTerm.is_active == True)
        & ((AcademicTerm.ends_on >= current.date())
           | (Commitment.due_at.is_not(None) & (Commitment.due_at >= current)))
    )


def school_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    if not slug:
        raise ValueError("Name must contain letters or numbers")
    return slug[:80]


async def ensure_school_area(session: AsyncSession, owner_user_id: uuid.UUID) -> LifeArea:
    area = (
        await session.execute(
            select(LifeArea).where(
                LifeArea.user_id == owner_user_id,
                LifeArea.slug == "school",
            )
        )
    ).scalars().first()
    if area is None:
        area = LifeArea(
            user_id=owner_user_id,
            slug=normalize_slug("school"),
            name="School",
            description="Classes, learning, assignments, assessments, and study plans.",
            icon="graduation-cap",
            color="#6366f1",
            definition={"module": "school", "version": 1},
        )
        session.add(area)
        await session.flush()
    elif not area.is_active:
        area.is_active = True
        area.updated_at = _utcnow()
        session.add(area)
        await session.flush()
    return area


async def create_term(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    name: str,
    starts_on: date,
    ends_on: date,
    timezone: str,
    slug: str | None = None,
    data: dict[str, Any] | None = None,
) -> AcademicTerm:
    if ends_on < starts_on:
        raise ValueError("Term end date must be on or after its start date")
    area = await ensure_school_area(session, owner_user_id)
    normalized_slug = school_slug(slug or name)
    existing = (
        await session.execute(
            select(AcademicTerm).where(
                AcademicTerm.owner_user_id == owner_user_id,
                AcademicTerm.slug == normalized_slug,
            )
        )
    ).scalars().first()
    if existing is not None:
        raise ValueError("A term with this name already exists")
    term = AcademicTerm(
        owner_user_id=owner_user_id,
        life_area_id=area.id,
        slug=normalized_slug,
        name=name.strip(),
        timezone=timezone,
        starts_on=starts_on,
        ends_on=ends_on,
        data=data or {},
    )
    session.add(term)
    await session.flush()
    await link_target(session, area.id, "academic_term", term.id, role="primary", source="school")
    return term


async def owned_term(
    session: AsyncSession, term_id: uuid.UUID, owner_user_id: uuid.UUID
) -> AcademicTerm | None:
    return (
        await session.execute(
            select(AcademicTerm).where(
                AcademicTerm.id == term_id,
                AcademicTerm.owner_user_id == owner_user_id,
            )
        )
    ).scalars().first()


async def list_terms(
    session: AsyncSession, owner_user_id: uuid.UUID, *, include_inactive: bool = False
) -> list[AcademicTerm]:
    statement = select(AcademicTerm).where(AcademicTerm.owner_user_id == owner_user_id)
    if not include_inactive:
        statement = statement.where(AcademicTerm.is_active == True)
    return list(
        (
            await session.execute(
                statement.order_by(col(AcademicTerm.starts_on).desc())
            )
        ).scalars().all()
    )


async def create_course_section(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    term_id: uuid.UUID,
    display_name: str,
    slug: str | None = None,
    code: str | None = None,
    section: str | None = None,
    color: str | None = None,
    room: str | None = None,
    data: dict[str, Any] | None = None,
) -> CourseSection:
    term = await owned_term(session, term_id, owner_user_id)
    if term is None:
        raise ValueError("Term not found")
    normalized_slug = school_slug(slug or code or display_name)
    duplicate = (
        await session.execute(
            select(CourseSection).where(
                CourseSection.owner_user_id == owner_user_id,
                CourseSection.term_id == term.id,
                CourseSection.slug == normalized_slug,
            )
        )
    ).scalars().first()
    if duplicate is not None:
        raise ValueError("A course with this name already exists in the term")
    entity = await get_current_entity_by_name(
        session,
        "academic_course",
        display_name,
        owner_user_id=owner_user_id,
    )
    if entity is None:
        entity = await create_entity(
            session,
            "academic_course",
            display_name,
            owner_user_id=owner_user_id,
            data={"code": code, "school_module": True},
            confidence=1.0,
        )
    course = CourseSection(
        owner_user_id=owner_user_id,
        term_id=term.id,
        course_entity_id=entity.id,
        slug=normalized_slug,
        display_name=display_name.strip(),
        code=code,
        section=section,
        color=color,
        room=room,
        data=data or {},
    )
    session.add(course)
    await session.flush()
    await link_target(session, term.life_area_id, "course_section", course.id, source="school")
    await link_target(session, term.life_area_id, "entity", entity.id, source="school")
    return course


async def owned_course(
    session: AsyncSession, course_id: uuid.UUID, owner_user_id: uuid.UUID
) -> CourseSection | None:
    return (
        await session.execute(
            select(CourseSection).where(
                CourseSection.id == course_id,
                CourseSection.owner_user_id == owner_user_id,
            )
        )
    ).scalars().first()


async def list_courses(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    term_id: uuid.UUID | None = None,
    include_inactive: bool = False,
) -> list[CourseSection]:
    statement = select(CourseSection).where(CourseSection.owner_user_id == owner_user_id)
    if term_id is not None:
        statement = statement.where(CourseSection.term_id == term_id)
    if not include_inactive:
        statement = statement.where(CourseSection.is_active == True)
    return list(
        (
            await session.execute(
                statement.order_by(col(CourseSection.display_name).asc())
            )
        ).scalars().all()
    )


async def add_meeting_pattern(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    course_section_id: uuid.UUID,
    weekday: int,
    starts_at: Any,
    ends_at: Any,
    effective_from: date,
    effective_until: date | None,
    room: str | None,
) -> CourseMeetingPattern:
    course = await owned_course(session, course_section_id, owner_user_id)
    if course is None:
        raise ValueError("Course not found")
    term = await owned_term(session, course.term_id, owner_user_id)
    if term is None:
        raise ValueError("Term not found")
    if effective_from < term.starts_on or effective_from > term.ends_on:
        raise ValueError("Meeting pattern must start within the term")
    if effective_until is not None and effective_until > term.ends_on:
        raise ValueError("Meeting pattern must end within the term")
    pattern = CourseMeetingPattern(
        owner_user_id=owner_user_id,
        course_section_id=course.id,
        weekday=weekday,
        starts_at=starts_at,
        ends_at=ends_at,
        effective_from=effective_from,
        effective_until=effective_until,
        room=room,
    )
    session.add(pattern)
    await session.flush()
    return pattern


async def create_class_meeting(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    course_section_id: uuid.UUID,
    scheduled_start_at: datetime,
    scheduled_end_at: datetime | None = None,
    capture_id: uuid.UUID | None = None,
    meeting_pattern_id: uuid.UUID | None = None,
    source_event_id: uuid.UUID | None = None,
    status: str = "scheduled",
    data: dict[str, Any] | None = None,
) -> ClassMeeting:
    course = await owned_course(session, course_section_id, owner_user_id)
    if course is None:
        raise ValueError("Course not found")
    if capture_id is not None:
        capture = await session.get(Capture, capture_id)
        if capture is None or capture.user_id != owner_user_id:
            raise ValueError("Capture not found")
    if meeting_pattern_id is not None:
        pattern = await session.get(CourseMeetingPattern, meeting_pattern_id)
        if pattern is None or pattern.owner_user_id != owner_user_id:
            raise ValueError("Meeting pattern not found")
    if source_event_id is not None:
        from app.models.ingest import Event

        source_event = await session.get(Event, source_event_id)
        if source_event is None or source_event.owner_user_id != owner_user_id:
            raise ValueError("Calendar event not found")
    start = normalize_datetime(scheduled_start_at)
    end = normalize_datetime(scheduled_end_at)
    if start is None or (end is not None and end <= start):
        raise ValueError("Class meeting end must be after its start")
    meeting = ClassMeeting(
        owner_user_id=owner_user_id,
        course_section_id=course.id,
        capture_id=capture_id,
        meeting_pattern_id=meeting_pattern_id,
        source_event_id=source_event_id,
        scheduled_start_at=start,
        scheduled_end_at=end,
        status=status,
        data=data or {},
    )
    session.add(meeting)
    await session.flush()
    term = await owned_term(session, course.term_id, owner_user_id)
    if term is not None:
        await link_target(session, term.life_area_id, "class_meeting", meeting.id, source="school")
    return meeting


async def materialize_upcoming_meetings(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID | None = None,
    now: datetime | None = None,
    horizon_days: int = 45,
) -> int:
    """Expand manual local-time timetable patterns into idempotent UTC occurrences."""
    current = normalize_datetime(now) or _utcnow()
    statement = (
        select(CourseMeetingPattern, CourseSection, AcademicTerm)
        .join(CourseSection, CourseSection.id == CourseMeetingPattern.course_section_id)
        .join(AcademicTerm, AcademicTerm.id == CourseSection.term_id)
        .where(CourseSection.is_active == True, AcademicTerm.is_active == True)
    )
    if owner_user_id is not None:
        statement = statement.where(CourseMeetingPattern.owner_user_id == owner_user_id)
    rows = (await session.execute(statement)).all()
    created = 0
    for pattern, course, term in rows:
        timezone = ZoneInfo(term.timezone)
        local_today = current.replace(tzinfo=UTC).astimezone(timezone).date()
        first_day = max(local_today, pattern.effective_from, term.starts_on)
        last_day = min(
            local_today + timedelta(days=horizon_days),
            pattern.effective_until or term.ends_on,
            term.ends_on,
        )
        if last_day < first_day:
            continue
        existing = set(
            (
                await session.execute(
                    select(ClassMeeting.scheduled_start_at).where(
                        ClassMeeting.meeting_pattern_id == pattern.id,
                    )
                )
            ).scalars().all()
        )
        day = first_day
        while day <= last_day:
            if day.weekday() == pattern.weekday:
                starts_at = (
                    datetime.combine(day, pattern.starts_at, tzinfo=timezone)
                    .astimezone(UTC)
                    .replace(tzinfo=None)
                )
                ends_at = (
                    datetime.combine(day, pattern.ends_at, tzinfo=timezone)
                    .astimezone(UTC)
                    .replace(tzinfo=None)
                )
                if starts_at not in existing:
                    await create_class_meeting(
                        session,
                        owner_user_id=pattern.owner_user_id,
                        course_section_id=course.id,
                        meeting_pattern_id=pattern.id,
                        scheduled_start_at=starts_at,
                        scheduled_end_at=ends_at,
                        data={"source": "manual_timetable", "room": pattern.room or course.room},
                    )
                    created += 1
            day += timedelta(days=1)
    return created


async def create_academic_work(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    course_section_id: uuid.UUID,
    title: str,
    description: str | None = None,
    kind: str = "assignment",
    due_at: datetime | None = None,
    not_before: datetime | None = None,
    submission_method: str | None = None,
    weighting_percent: float | None = None,
    estimate_min_minutes: int | None = None,
    estimate_max_minutes: int | None = None,
    estimate_source: str | None = None,
    difficulty: str | None = None,
    data: dict[str, Any] | None = None,
    existing_commitment_id: uuid.UUID | None = None,
) -> tuple[AcademicWork, Commitment]:
    course = await owned_course(session, course_section_id, owner_user_id)
    if course is None:
        raise ValueError("Course not found")
    normalized_due = normalize_datetime(due_at)
    normalized_not_before = normalize_datetime(not_before)
    if normalized_due is not None and normalized_not_before is not None and normalized_due < normalized_not_before:
        raise ValueError("Due time must be on or after the available time")
    commitment = await session.get(Commitment, existing_commitment_id) if existing_commitment_id else None
    if existing_commitment_id and (commitment is None or commitment.owner_user_id != owner_user_id):
        raise ValueError("Original obligation is unavailable")
    if commitment is not None:
        if commitment.status in {"completed", "cancelled"}:
            raise ValueError("Original obligation has been resolved")
        existing_work = (await session.execute(select(AcademicWork).where(
            AcademicWork.commitment_id == commitment.id,
        ))).scalars().first()
        if existing_work is not None:
            if existing_work.course_section_id != course.id:
                raise ValueError("Obligation already belongs to another course")
            return existing_work, commitment
    commitment = commitment or Commitment(
        owner_user_id=owner_user_id,
        title=title.strip(),
        description=description,
        status="planned",
        due_at=normalized_due,
        not_before=normalized_not_before,
        confidence=1.0,
        data={
            "life_area": "school",
            "course_section_id": str(course.id),
            "work_kind": kind,
            **(data or {}),
        },
    )
    commitment.status = "planned"
    commitment.due_at, commitment.not_before = normalized_due, normalized_not_before
    commitment.data = {**commitment.data, "course_section_id": str(course.id), "life_area": "school",
                       "work_kind": kind, **(data or {})}
    session.add(commitment)
    await session.flush()
    work = AcademicWork(
        owner_user_id=owner_user_id,
        commitment_id=commitment.id,
        course_section_id=course.id,
        kind=kind,
        submission_method=submission_method,
        weighting_percent=weighting_percent,
        estimate_min_minutes=estimate_min_minutes,
        estimate_max_minutes=estimate_max_minutes,
        estimate_source=estimate_source,
        difficulty=difficulty,
        data=data or {},
    )
    session.add(work)
    await session.flush()
    await ensure_due_reminder(
        session, commitment, kind="schoolwork_due", deep_link=f"lifelog://school/work/{work.id}",
        payload={"type": "schoolwork_reminder", "academic_work_id": str(work.id),
                 "course_section_id": str(course.id)},
    )
    term = await owned_term(session, course.term_id, owner_user_id)
    if term is not None:
        await link_target(session, term.life_area_id, "commitment", commitment.id, source="school")
        await link_target(session, term.life_area_id, "academic_work", work.id, source="school")
    return work, commitment


async def owned_work(
    session: AsyncSession, work_id: uuid.UUID, owner_user_id: uuid.UUID
) -> AcademicWork | None:
    return (
        await session.execute(
            select(AcademicWork).where(
                AcademicWork.id == work_id,
                AcademicWork.owner_user_id == owner_user_id,
            )
        )
    ).scalars().first()


async def record_submission_state(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    academic_work_id: uuid.UUID,
    state: str,
    attempt_key: str = "default",
    observed_at: datetime | None = None,
    source_record_id: uuid.UUID | None = None,
    evidence_span_id: uuid.UUID | None = None,
    is_inferred: bool = False,
    data: dict[str, Any] | None = None,
) -> AcademicSubmission:
    work = await owned_work(session, academic_work_id, owner_user_id)
    if work is None:
        raise ValueError("Schoolwork not found")
    submission = (
        await session.execute(
            select(AcademicSubmission).where(
                AcademicSubmission.owner_user_id == owner_user_id,
                AcademicSubmission.academic_work_id == work.id,
                AcademicSubmission.attempt_key == attempt_key,
            )
        )
    ).scalars().first()
    timestamp = normalize_datetime(observed_at) or _utcnow()
    if submission is None:
        submission = AcademicSubmission(
            owner_user_id=owner_user_id,
            academic_work_id=work.id,
            attempt_key=attempt_key,
        )
        session.add(submission)
        await session.flush()
    submission.state = state
    submission.source_record_id = source_record_id
    submission.evidence_span_id = evidence_span_id
    submission.is_inferred = is_inferred
    submission.data = {**(submission.data or {}), **(data or {})}
    submission.updated_at = _utcnow()
    if state == "submitted":
        submission.submitted_at = timestamp
    elif state == "returned":
        submission.returned_at = timestamp
    elif state == "graded":
        submission.graded_at = timestamp
    session.add(submission)
    session.add(
        AcademicSubmissionState(
            submission_id=submission.id,
            state=state,
            source_record_id=source_record_id,
            evidence_span_id=evidence_span_id,
            observed_at=timestamp,
            data=data or {},
        )
    )
    await session.flush()
    return submission


async def dashboard(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    now: datetime | None = None,
    area_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    current = normalize_datetime(now) or _utcnow()
    visible_work = None
    visible_meetings = None
    if area_id is not None:
        from app.services.context import scoped_target_ids

        visible_work = await scoped_target_ids(
            session, area_id=area_id, user_id=owner_user_id, target_type="commitment"
        )
        visible_meetings = await scoped_target_ids(
            session, area_id=area_id, user_id=owner_user_id, target_type="class_meeting"
        )
    meetings = list(
        (
            await session.execute(
                select(ClassMeeting)
                .where(
                    ClassMeeting.owner_user_id == owner_user_id,
                    ClassMeeting.status.notin_(["cancelled", "missed"]),
                    or_(
                        ClassMeeting.scheduled_end_at.is_(None),
                        ClassMeeting.scheduled_end_at >= current,
                    ),
                    ClassMeeting.id.in_(visible_meetings) if visible_meetings is not None else True,
                )
                .order_by(col(ClassMeeting.scheduled_start_at).asc())
                .limit(10)
            )
        ).scalars().all()
    )
    rows = (
        await session.execute(
            select(AcademicWork, Commitment, CourseSection)
            .join(Commitment, Commitment.id == AcademicWork.commitment_id)
            .join(CourseSection, CourseSection.id == AcademicWork.course_section_id)
            .join(AcademicTerm, AcademicTerm.id == CourseSection.term_id)
            .where(
                AcademicWork.owner_user_id == owner_user_id,
                Commitment.status.notin_(["completed", "cancelled"]),
                current_schoolwork_clause(current),
                Commitment.id.in_(visible_work) if visible_work is not None else True,
            )
            .order_by(col(Commitment.due_at).asc().nulls_last(), col(Commitment.created_at).desc())
        )
    ).all()
    work = [
        {
            "academic_work": academic_work,
            "commitment": commitment,
            "course": course,
            "is_overdue": commitment.due_at is not None and commitment.due_at < current,
        }
        for academic_work, commitment, course in rows
    ]
    return {
        "generated_at": current,
        "next_meeting": meetings[0] if meetings else None,
        "upcoming_meetings": meetings,
        "open_work": work,
        "overdue_count": sum(1 for item in work if item["is_overdue"]),
    }


async def owned_entity(
    session: AsyncSession, entity_id: uuid.UUID, owner_user_id: uuid.UUID
) -> Entity | None:
    entity = await session.get(Entity, entity_id)
    return entity if entity is not None and entity.owner_user_id == owner_user_id else None
