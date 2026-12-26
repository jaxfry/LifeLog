import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col, or_, select

from app.core.lifecycle_lock import lock_memory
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
from app.services.commitments import deadline_boundary, ensure_due_reminder
from app.services.context import link_target, normalize_slug
from app.services.kernel import create_entity, get_current_entity_by_name
from app.services.textnorm import slug_variants, slugify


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
    )


def school_slug(value: str) -> str:
    slug = slugify(value)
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
                AcademicTerm.slug.in_(slug_variants(slug or name)),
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
    # Explicitly creating school data is ratification by action; record it
    # as the same inferred structure an evidence proposal would create, so
    # CRUD is a correction path, not a parallel universe (AU).
    from app.core.config import school_module_composed
    if school_module_composed():
        from app.services.school_activation import ratify_school
        await ratify_school(session, owner_user_id, source="user_created_term")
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
                CourseSection.slug.in_(slug_variants(slug or code or display_name)),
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


async def resolve_manual_term(
    session: AsyncSession, *, owner_user_id: uuid.UUID,
    term_id: uuid.UUID | None = None, timezone: str = "UTC",
) -> AcademicTerm:
    """Reuse an active term, or create a calendar filing bucket on first write.

    A fallback bucket does not assert attendance or academic-year dates. No
    planning profile or recording consent is inferred. The caller commits all
    first-use writes together; the owner lock serializes concurrent PG writes.
    """
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Unknown timezone") from exc
    await lock_memory(session, owner_user_id)
    if term_id is not None:
        term = await owned_term(session, term_id, owner_user_id)
        if term is None or not term.is_active:
            raise ValueError("Active term not found")
        return term
    terms = await list_terms(session, owner_user_id)
    if terms:
        return terms[0]
    year = datetime.now(ZoneInfo(timezone)).year
    return await create_term(
        session, owner_user_id=owner_user_id, name=f"Schoolwork added in {year}",
        starts_on=date(year, 1, 1), ends_on=date(year, 12, 31),
        timezone=timezone, data={"calendar_filing_bucket": True},
    )


async def resolve_manual_course(
    session: AsyncSession, *, owner_user_id: uuid.UUID,
    course_name: str | None = None, term_id: uuid.UUID | None = None,
    timezone: str = "UTC",
) -> CourseSection:
    """Select/create a course atomically with a manually entered assignment."""
    name = (course_name or "General schoolwork").strip()
    school_slug(name)  # validate: name must contain letters or numbers
    term = await resolve_manual_term(
        session, owner_user_id=owner_user_id, term_id=term_id, timezone=timezone,
    )
    course = (await session.execute(select(CourseSection).where(
        CourseSection.owner_user_id == owner_user_id,
        CourseSection.term_id == term.id,
        CourseSection.slug.in_(slug_variants(name)),
        CourseSection.is_active == True,
    ))).scalars().first()
    if course is not None:
        return course
    return await create_course_section(
        session, owner_user_id=owner_user_id, term_id=term.id, display_name=name,
    )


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
    # A deactivated school area is the owner saying "off": do not keep
    # materializing their timetable behind their back (AU). Owners with
    # legacy patterns and no area row are legacy-active, not paused.
    paused = set((await session.execute(select(LifeArea.user_id).where(
        LifeArea.slug == "school", LifeArea.is_active == False,
    ))).scalars().all())
    created = 0
    for pattern, course, term in rows:
        if pattern.owner_user_id in paused:
            continue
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
    commitment.due_at, commitment.not_before = normalized_due, normalized_not_before
    commitment.data = {**commitment.data, "identity_scope": str(course.id),
                       "course_section_id": str(course.id), "life_area": "school",
                       "work_kind": kind, **(data or {})}
    session.add(commitment)
    await session.flush()
    if not commitment.data.get("auto_activated"):
        commitment.data = {**commitment.data, "fulfillment_action": "submit"}
    session.add(commitment)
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
    previous_time = (submission.data or {}).get("state_observed_at")
    previous_at = datetime.fromisoformat(previous_time) if previous_time else None
    ranks = {"unknown": 0, "missing": 1, "submitted": 2, "returned": 3, "graded": 4}
    current_observation = previous_at is None or timestamp > previous_at or (
        timestamp == previous_at and ranks.get(state, 0) >= ranks.get(submission.state, 0)
    )
    session.add(AcademicSubmissionState(
        submission_id=submission.id, state=state, source_record_id=source_record_id,
        evidence_span_id=evidence_span_id, observed_at=timestamp,
        data={**(data or {}), "is_current_observation": current_observation},
    ))
    if not current_observation:
        await session.flush()
        return submission
    submission.state = state
    submission.source_record_id, submission.evidence_span_id = source_record_id, evidence_span_id
    submission.is_inferred = is_inferred
    submission.data = {**(submission.data or {}), **(data or {}), "state_observed_at": timestamp.isoformat()}
    submission.updated_at = _utcnow()
    if state == "submitted":
        submission.submitted_at = timestamp
    elif state == "returned":
        submission.returned_at = timestamp
    elif state == "graded":
        submission.graded_at = timestamp
    session.add(submission)
    verified = bool(source_record_id and not is_inferred and (data or {}).get("source_verified"))
    if verified:
        commitment = await session.get(Commitment, work.commitment_id)
        previous = (commitment.data or {}).get("completion_verification") or {}
        prior_at = datetime.fromisoformat(previous["observed_at"]) if previous.get("observed_at") else None
        if prior_at is None or timestamp >= prior_at:
            history = list(commitment.data.get("completion_history", []))
            if previous and previous != {"state": state, "observed_at": timestamp.isoformat()}:
                history.append(previous)
            receipt = {"source_record_id": str(source_record_id), "state": state,
                       "observed_at": timestamp.isoformat(), "attempt_key": attempt_key,
                       "verified": state in {"submitted", "returned", "graded"}}
            commitment.data = {**commitment.data, "completion_verification": receipt, "completion_history": history}
            if receipt["verified"] and commitment.status != "cancelled":
                commitment.status, commitment.completed_at = "completed", timestamp
                commitment.data = {**commitment.data, "fulfillment_pending": False, "work_state": "finished"}
            elif state == "missing" and commitment.status == "completed":
                commitment.status, commitment.completed_at = "planned", None
            commitment.updated_at = _utcnow()
            session.add(commitment)
            await ensure_due_reminder(session, commitment)
            from app.services.planning import regenerate_current_plan

            await regenerate_current_plan(session, owner_user_id)
    await session.flush()
    return submission


async def record_user_outcome(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    academic_work_id: uuid.UUID,
    state: str,
    minutes: int | None = None,
    note: str | None = None,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    """Record a user-reported start, finish, or submission without claiming verification."""
    if state not in {"worked", "finished", "submitted"}:
        raise ValueError("Outcome must be worked, finished, or submitted")
    work = await owned_work(session, academic_work_id, owner_user_id)
    if work is None:
        raise ValueError("Schoolwork not found")
    commitment = await session.get(Commitment, work.commitment_id)
    if commitment is None or commitment.owner_user_id != owner_user_id:
        raise ValueError("Schoolwork commitment not found")
    timestamp = normalize_datetime(observed_at) or _utcnow()
    if state == "worked" and commitment.status in {"completed", "cancelled"}:
        raise ValueError("This schoolwork is already resolved")
    if commitment.status == "cancelled":
        raise ValueError("This schoolwork is cancelled")
    if state == "worked":
        if minutes is None or not 1 <= minutes <= 240:
            raise ValueError("Log between 1 and 240 minutes of work")
        from app.models.files import CommitmentProgress

        progress = CommitmentProgress(
            owner_user_id=owner_user_id,
            commitment_id=commitment.id,
            origin="user",
            confirmation_state="confirmed",
            source_type="school_work",
            source_id=work.id,
            amount=float(minutes),
            unit="minutes",
            note=note,
            observed_at=timestamp,
        )
        session.add(progress)
        if commitment.status == "planned":
            commitment.status = "in_progress"
        commitment.data = {
            **commitment.data,
            "last_user_progress_at": timestamp.isoformat(),
            "completion_verification": None,
        }
        commitment.updated_at = _utcnow()
        session.add(commitment)
        await session.flush()
        from app.services.planning import regenerate_current_plan

        await regenerate_current_plan(session, owner_user_id, changed_at=timestamp)
        return {"commitment": commitment, "progress": progress, "verification": None}

    existing_verification = (commitment.data or {}).get("completion_verification") or {}
    if existing_verification.get("verified"):
        return {
            "commitment": commitment,
            "progress": None,
            "verification": existing_verification,
            "submission": None,
        }
    if state == "submitted":
        submission = await record_submission_state(
            session,
            owner_user_id=owner_user_id,
            academic_work_id=work.id,
            state="submitted",
            attempt_key="user-reported",
            observed_at=timestamp,
            is_inferred=True,
            data={"reported_by": "user", "source_verified": False},
        )
    else:
        submission = None
    verification = {
        "state": state,
        "verified": False,
        "reported_by": "user",
        "observed_at": timestamp.isoformat(),
        "submission_id": str(submission.id) if submission is not None else None,
    }
    from app.services.commitments import record_outcome

    commitment.data = {**commitment.data, "fulfillment_action": "submit"}
    record_outcome(commitment, state, timestamp)
    commitment.data = {
        **commitment.data,
        "completion_verification": verification,
        "completion_history": [
            *(commitment.data.get("completion_history") or [])[:-1], verification,
        ],
    }
    commitment.updated_at = _utcnow()
    session.add(commitment)
    await ensure_due_reminder(session, commitment)
    from app.services.planning import regenerate_current_plan

    await regenerate_current_plan(session, owner_user_id, changed_at=timestamp)
    await session.flush()
    return {"commitment": commitment, "progress": None, "verification": verification, "submission": submission}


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
            "is_overdue": bool(deadline_boundary(commitment) and deadline_boundary(commitment) < current),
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
