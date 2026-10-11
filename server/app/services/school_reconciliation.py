import hashlib
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.evidence import EvidenceDocument
from app.models.files import Commitment
from app.models.ingest import Event, RawLog
from app.models.school import (
    AcademicSourceLink,
    AcademicSubmission,
    AcademicWork,
    ClassMeeting,
    CourseSection,
)
from app.models.sources import SourceConnection
from app.services.inbox import upsert_review_item
from app.services.school import (
    create_academic_work,
    create_class_meeting,
    create_course_section,
    create_term,
    normalize_datetime,
    record_submission_state,
)
from lifelog_sdk.school import SchoolObservation, validate_school_observation


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _parse_datetime(value: object | None) -> datetime | None:
    if value in (None, ""):
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return normalize_datetime(parsed)


def _parse_date(value: object | None) -> date | None:
    if value in (None, ""):
        return None
    return date.fromisoformat(str(value))


def _observation_payload(event: Event) -> dict[str, Any] | None:
    data = dict(event.data or {})
    if "contract" in data:
        return data
    if event.event_type.startswith("school.") and event.event_type.endswith(".v1"):
        return {"contract": event.event_type, **data}
    return None


async def _source_link(
    session: AsyncSession,
    *,
    source_record_id: uuid.UUID,
    object_type: str,
) -> AcademicSourceLink | None:
    return (
        await session.execute(
            select(AcademicSourceLink).where(
                AcademicSourceLink.source_record_id == source_record_id,
                AcademicSourceLink.object_type == object_type,
            )
        )
    ).scalars().first()


async def _external_link(
    session: AsyncSession,
    *,
    connection_id: uuid.UUID,
    external_key: str,
    object_type: str,
) -> AcademicSourceLink | None:
    return (
        await session.execute(
            select(AcademicSourceLink).where(
                AcademicSourceLink.connection_id == connection_id,
                AcademicSourceLink.external_key == external_key,
                AcademicSourceLink.object_type == object_type,
                AcademicSourceLink.is_deleted == False,
            )
        )
    ).scalars().first()


async def _upsert_link(
    session: AsyncSession,
    *,
    connection: SourceConnection,
    raw_log: RawLog,
    observation: SchoolObservation,
    object_type: str,
    object_id: uuid.UUID,
) -> AcademicSourceLink:
    if raw_log.source_record_id is None:
        raise ValueError("School observations require a durable source record")
    link = await _source_link(
        session,
        source_record_id=raw_log.source_record_id,
        object_type=object_type,
    )
    link = link or AcademicSourceLink(
        owner_user_id=connection.user_id,
        connection_id=connection.id,
        source_record_id=raw_log.source_record_id,
        object_type=object_type,
        object_id=object_id,
        external_key=observation.external_key,
    )
    link.object_id = object_id
    link.external_key = observation.external_key
    link.external_revision = observation.external_revision or raw_log.external_revision
    link.field_provenance = {
        **(link.field_provenance or {}),
        **{
            field: {
                "source_record_id": str(raw_log.source_record_id),
                "raw_log_id": str(raw_log.id),
                "revision": observation.external_revision or raw_log.external_revision,
                "observed_at": (
                    observation.source_updated_at
                    or observation.occurred_at
                    or raw_log.source_updated_at
                    or raw_log.received_at
                ).isoformat(),
            }
            for field in observation.present_fields
        },
    }
    link.last_observed_at = normalize_datetime(
        observation.source_updated_at or observation.occurred_at or raw_log.source_updated_at
    ) or raw_log.received_at
    link.is_deleted = observation.deleted
    link.updated_at = _utcnow()
    session.add(link)
    await session.flush()
    return link


async def _active_term(session: AsyncSession, owner_user_id: uuid.UUID):
    from app.models.school import AcademicTerm

    return (
        await session.execute(
            select(AcademicTerm)
            .where(AcademicTerm.owner_user_id == owner_user_id, AcademicTerm.is_active == True)
            .order_by(AcademicTerm.starts_on.desc())
            .limit(1)
        )
    ).scalars().first()


async def _reconcile_course(
    session: AsyncSession,
    connection: SourceConnection,
    raw_log: RawLog,
    observation: SchoolObservation,
) -> CourseSection:
    if raw_log.source_record_id is None:
        raise ValueError("School observations require source_record_id")
    data = observation.data
    link = await _source_link(
        session,
        source_record_id=raw_log.source_record_id,
        object_type="course_section",
    )
    course = await session.get(CourseSection, link.object_id) if link else None
    if course is not None and course.owner_user_id != connection.user_id:
        raise ValueError("Cross-owner School source link rejected")
    if course is None:
        term = await _active_term(session, connection.user_id)
        if term is None:
            today = (observation.occurred_at or datetime.now(UTC)).date()
            starts_on = _parse_date(data.get("term_starts_on")) or today
            ends_on = _parse_date(data.get("term_ends_on")) or starts_on + timedelta(days=300)
            term = await create_term(
                session,
                owner_user_id=connection.user_id,
                name=str(data.get("term_name") or "Imported school year"),
                starts_on=starts_on,
                ends_on=ends_on,
                timezone=str(data.get("timezone") or connection.config.get("timezone") or "UTC"),
                slug=str(data.get("term_external_key") or "imported-school-year"),
                data={"source_connection_id": str(connection.id)},
            )
        course = await create_course_section(
            session,
            owner_user_id=connection.user_id,
            term_id=term.id,
            display_name=str(data.get("display_name") or data.get("name") or observation.external_key),
            code=str(data["code"]) if data.get("code") is not None else None,
            section=str(data["section"]) if data.get("section") is not None else None,
            room=str(data["room"]) if data.get("room") is not None else None,
            data={"source_connection_id": str(connection.id)},
        )
    else:
        field_map = {
            "display_name": "display_name",
            "name": "display_name",
            "code": "code",
            "section": "section",
            "room": "room",
            "color": "color",
        }
        for source_field, model_field in field_map.items():
            if source_field in observation.present_fields:
                setattr(course, model_field, data.get(source_field))
        course.updated_at = _utcnow()
        course.is_active = not observation.deleted
        session.add(course)
    await _upsert_link(
        session,
        connection=connection,
        raw_log=raw_log,
        observation=observation,
        object_type="course_section",
        object_id=course.id,
    )
    return course


async def _reconcile_work(
    session: AsyncSession,
    connection: SourceConnection,
    raw_log: RawLog,
    observation: SchoolObservation,
) -> AcademicWork:
    if raw_log.source_record_id is None:
        raise ValueError("School observations require source_record_id")
    data = observation.data
    course_key = str(data.get("course_external_key") or "")
    course_link = await _external_link(
        session,
        connection_id=connection.id,
        external_key=course_key,
        object_type="course_section",
    )
    if course_link is None:
        raise ValueError(f"Schoolwork references unknown course {course_key!r}")
    link = await _source_link(
        session,
        source_record_id=raw_log.source_record_id,
        object_type="academic_work",
    )
    current_work = await session.get(AcademicWork, link.object_id) if link else None
    current_commitment = (
        await session.get(Commitment, current_work.commitment_id) if current_work is not None else None
    )
    if current_work is not None and current_work.owner_user_id != connection.user_id:
        raise ValueError("Cross-owner School source link rejected")
    if observation.deleted:
        if current_commitment is None or current_work is None:
            raise ValueError("Cannot delete unknown schoolwork")
        current_commitment.status = "cancelled"
        current_commitment.updated_at = _utcnow()
        session.add(current_commitment)
        await _upsert_link(
            session,
            connection=connection,
            raw_log=raw_log,
            observation=observation,
            object_type="academic_work",
            object_id=current_work.id,
        )
        return current_work

    title = str(data.get("title") or (current_commitment.title if current_commitment else observation.external_key))
    description = data.get("description") if "description" in observation.present_fields else (
        current_commitment.description if current_commitment else None
    )
    due_at = _parse_datetime(data.get("due_at")) if "due_at" in observation.present_fields else (
        current_commitment.due_at if current_commitment else None
    )
    not_before = _parse_datetime(data.get("not_before")) if "not_before" in observation.present_fields else (
        current_commitment.not_before if current_commitment else None
    )
    consequential_change = current_commitment is not None and (
        ("title" in observation.present_fields and title != current_commitment.title)
        or ("due_at" in observation.present_fields and due_at != current_commitment.due_at)
        or (
            "not_before" in observation.present_fields
            and not_before != current_commitment.not_before
        )
    )
    if current_work is None or consequential_change:
        work, commitment = await create_academic_work(
            session,
            owner_user_id=connection.user_id,
            course_section_id=course_link.object_id,
            title=title,
            description=str(description) if description is not None else None,
            kind=str(data.get("kind") or (current_work.kind if current_work else "assignment")),
            due_at=due_at,
            not_before=not_before,
            submission_method=data.get("submission_method"),
            weighting_percent=data.get("weighting_percent"),
            estimate_min_minutes=data.get("estimate_min_minutes"),
            estimate_max_minutes=data.get("estimate_max_minutes"),
            estimate_source="source",
            data={"source_connection_id": str(connection.id), "external_key": observation.external_key},
        )
        commitment.source_record_id = raw_log.source_record_id
        commitment.source_event_id = None
        commitment.mapping_key = f"school:{observation.contract}"
        commitment.status = "suggested"
        session.add(commitment)
        source_link = await _upsert_link(
            session,
            connection=connection,
            raw_log=raw_log,
            observation=observation,
            object_type="academic_work",
            object_id=work.id,
        )
        if consequential_change and current_commitment is not None and current_work is not None:
            previous_status = current_commitment.status
            current_commitment.status = "cancelled"
            current_commitment.superseded_by = commitment.id
            current_commitment.updated_at = _utcnow()
            commitment.data = {**commitment.data, "requires_review": True}
            session.add(current_commitment)
            session.add(commitment)
            await upsert_review_item(
                session,
                user_id=connection.user_id,
                kind="commitment_revision",
                source_type="school_work_revision",
                source_id=commitment.id,
                title=f"Review changed schoolwork: {title}",
                summary="A connected school source changed the title or timing.",
                payload={
                    "previous_commitment_id": str(current_commitment.id),
                    "previous_status": previous_status,
                    "previous_academic_work_id": str(current_work.id),
                    "replacement_academic_work_id": str(work.id),
                    "academic_source_link_id": str(source_link.id),
                    "previous_due_at": current_commitment.due_at.isoformat() if current_commitment.due_at else None,
                    "new_due_at": commitment.due_at.isoformat() if commitment.due_at else None,
                },
                consequential=True,
                priority="high",
            )
        return work

    if current_commitment is None:
        raise ValueError("Schoolwork commitment no longer exists")
    if "description" in observation.present_fields:
        current_commitment.description = str(description) if description is not None else None
    for field in (
        "kind",
        "submission_method",
        "weighting_percent",
        "estimate_min_minutes",
        "estimate_max_minutes",
        "difficulty",
    ):
        if field in observation.present_fields:
            setattr(current_work, field, data.get(field))
    current_work.updated_at = _utcnow()
    current_commitment.updated_at = _utcnow()
    session.add(current_work)
    session.add(current_commitment)
    await _upsert_link(
        session,
        connection=connection,
        raw_log=raw_log,
        observation=observation,
        object_type="academic_work",
        object_id=current_work.id,
    )
    return current_work


async def _reconcile_submission(
    session: AsyncSession,
    connection: SourceConnection,
    raw_log: RawLog,
    observation: SchoolObservation,
) -> AcademicSubmission:
    data = observation.data
    work_key = str(data.get("work_external_key") or "")
    work_link = await _external_link(
        session,
        connection_id=connection.id,
        external_key=work_key,
        object_type="academic_work",
    )
    if work_link is None:
        raise ValueError(f"Submission references unknown schoolwork {work_key!r}")
    submission = await record_submission_state(
        session,
        owner_user_id=connection.user_id,
        academic_work_id=work_link.object_id,
        state=str(data.get("state") or "unknown"),
        attempt_key=str(data.get("attempt_key") or "default"),
        observed_at=observation.occurred_at or observation.source_updated_at,
        source_record_id=raw_log.source_record_id,
        is_inferred=False,
        data={"external_key": observation.external_key},
    )
    await _upsert_link(
        session,
        connection=connection,
        raw_log=raw_log,
        observation=observation,
        object_type="academic_submission",
        object_id=submission.id,
    )
    return submission


async def _reconcile_meeting(
    session: AsyncSession,
    connection: SourceConnection,
    raw_log: RawLog,
    observation: SchoolObservation,
) -> ClassMeeting:
    data = observation.data
    course_link = await _external_link(
        session,
        connection_id=connection.id,
        external_key=str(data.get("course_external_key") or ""),
        object_type="course_section",
    )
    if course_link is None:
        raise ValueError("School meeting references an unknown course")
    link = await _source_link(
        session,
        source_record_id=raw_log.source_record_id,
        object_type="class_meeting",
    )
    meeting = await session.get(ClassMeeting, link.object_id) if link else None
    if meeting is not None and meeting.owner_user_id != connection.user_id:
        raise ValueError("Cross-owner School source link rejected")
    if meeting is None:
        starts_at = _parse_datetime(data.get("scheduled_start_at") or data.get("starts_at"))
        if starts_at is None:
            raise ValueError("A new School meeting requires scheduled_start_at")
        meeting = await create_class_meeting(
            session,
            owner_user_id=connection.user_id,
            course_section_id=course_link.object_id,
            scheduled_start_at=starts_at,
            scheduled_end_at=_parse_datetime(data.get("scheduled_end_at") or data.get("ends_at")),
            status="cancelled" if observation.deleted else str(data.get("status") or "scheduled"),
            data={"source_connection_id": str(connection.id), "external_key": observation.external_key},
        )
    else:
        field_map = {
            "scheduled_start_at": "scheduled_start_at",
            "scheduled_end_at": "scheduled_end_at",
            "actual_start_at": "actual_start_at",
            "actual_end_at": "actual_end_at",
            "status": "status",
        }
        for source_field, model_field in field_map.items():
            if source_field not in observation.present_fields:
                continue
            value = data.get(source_field)
            setattr(meeting, model_field, _parse_datetime(value) if source_field.endswith("_at") else value)
        if observation.deleted:
            meeting.status = "cancelled"
        meeting.updated_at = _utcnow()
        session.add(meeting)
    await _upsert_link(
        session,
        connection=connection,
        raw_log=raw_log,
        observation=observation,
        object_type="class_meeting",
        object_id=meeting.id,
    )
    return meeting


async def _reconcile_result(
    session: AsyncSession,
    connection: SourceConnection,
    raw_log: RawLog,
    observation: SchoolObservation,
) -> AcademicSubmission:
    data = observation.data
    work_link = await _external_link(
        session,
        connection_id=connection.id,
        external_key=str(data.get("work_external_key") or ""),
        object_type="academic_work",
    )
    if work_link is None:
        raise ValueError("School result references unknown schoolwork")
    submission = await record_submission_state(
        session,
        owner_user_id=connection.user_id,
        academic_work_id=work_link.object_id,
        state="graded",
        attempt_key=str(data.get("attempt_key") or "default"),
        observed_at=observation.occurred_at or observation.source_updated_at,
        source_record_id=raw_log.source_record_id,
        is_inferred=False,
        data={
            "result_external_key": observation.external_key,
            "score": data.get("score"),
            "points_possible": data.get("points_possible"),
            "percentage": data.get("percentage"),
            "grade": data.get("grade"),
            "feedback": data.get("feedback"),
        },
    )
    await _upsert_link(
        session,
        connection=connection,
        raw_log=raw_log,
        observation=observation,
        object_type="academic_result",
        object_id=submission.id,
    )
    await upsert_review_item(
        session,
        user_id=connection.user_id,
        kind="academic_result",
        source_type="school_result",
        source_id=submission.id,
        title="Review a new school result",
        summary="A connected school source reported a grade or result.",
        payload={
            "academic_work_id": str(work_link.object_id),
            "submission_id": str(submission.id),
            "result": submission.data,
        },
        consequential=True,
        priority="high",
    )
    return submission


async def _reconcile_material(
    session: AsyncSession,
    connection: SourceConnection,
    raw_log: RawLog,
    observation: SchoolObservation,
) -> EvidenceDocument:
    data = observation.data
    course_key = str(data.get("course_external_key") or "")
    course_link = await _external_link(
        session,
        connection_id=connection.id,
        external_key=course_key,
        object_type="course_section",
    )
    if course_link is None:
        raise ValueError("School material references an unknown course")
    previous_link = await _source_link(
        session,
        source_record_id=raw_log.source_record_id,
        object_type="evidence_document",
    )
    previous = await session.get(EvidenceDocument, previous_link.object_id) if previous_link else None
    revision = observation.external_revision or raw_log.external_revision or raw_log.payload_hash
    derivation_key = f"school-material:{connection.id}:{observation.external_key}:{revision}"
    existing = (
        await session.execute(
            select(EvidenceDocument).where(
                EvidenceDocument.owner_user_id == connection.user_id,
                EvidenceDocument.derivation_key == derivation_key,
            )
        )
    ).scalars().first()
    if existing is None:
        full_text = "\n".join(
            str(value).strip()
            for value in (data.get("title"), data.get("description"), data.get("text"), data.get("url"))
            if value not in (None, "")
        )
        source_hash = hashlib.sha256(
            json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()
        ).hexdigest()
        existing = EvidenceDocument(
            owner_user_id=connection.user_id,
            kind="structured",
            full_text=full_text,
            structure={
                "contract": observation.contract,
                "course_section_id": str(course_link.object_id),
                "external_key": observation.external_key,
                "source_record_id": str(raw_log.source_record_id),
                "data": data,
            },
            source_content_hash=source_hash,
            parser="school-source-material",
            parser_version="1",
            derivation_key=derivation_key,
            is_superseded=observation.deleted,
        )
        session.add(existing)
        await session.flush()
    if previous is not None and previous.id != existing.id:
        previous.is_superseded = True
        previous.superseded_by = existing.id
        session.add(previous)
    await _upsert_link(
        session,
        connection=connection,
        raw_log=raw_log,
        observation=observation,
        object_type="evidence_document",
        object_id=existing.id,
    )
    return existing


async def reconcile_school_observation(
    session: AsyncSession,
    event: Event,
    raw_log: RawLog,
) -> bool:
    payload = _observation_payload(event)
    if payload is None and event.event_type == "calendar":
        return await _reconcile_calendar_event(session, event)
    if payload is None:
        return False
    if raw_log.source_connection_id is None or raw_log.source_record_id is None:
        raise ValueError("School observations must originate from a source connection")
    connection = await session.get(SourceConnection, raw_log.source_connection_id)
    if connection is None or connection.user_id != event.owner_user_id:
        raise ValueError("School observation owner does not match its source connection")
    observation = validate_school_observation(payload)
    if observation.contract == "school.course_section.observed.v1":
        await _reconcile_course(session, connection, raw_log, observation)
    elif observation.contract == "school.work.observed.v1":
        await _reconcile_work(session, connection, raw_log, observation)
    elif observation.contract == "school.submission.observed.v1":
        await _reconcile_submission(session, connection, raw_log, observation)
    elif observation.contract == "school.meeting.observed.v1":
        await _reconcile_meeting(session, connection, raw_log, observation)
    elif observation.contract == "school.result.observed.v1":
        await _reconcile_result(session, connection, raw_log, observation)
    elif observation.contract == "school.material.observed.v1":
        await _reconcile_material(session, connection, raw_log, observation)
    else:
        return False
    await session.flush()
    return True


async def _reconcile_calendar_event(session: AsyncSession, event: Event) -> bool:
    """Conservatively project an unambiguous course calendar event into a class meeting."""
    if event.owner_user_id is None:
        return False
    existing = (
        await session.execute(
            select(ClassMeeting).where(ClassMeeting.source_event_id == event.id)
        )
    ).scalars().first()
    if existing is not None:
        return True
    title = str((event.data or {}).get("title") or "").strip()
    if not title:
        return False
    courses = (
        await session.execute(
            select(CourseSection).where(
                CourseSection.owner_user_id == event.owner_user_id,
                CourseSection.is_active == True,
            )
        )
    ).scalars().all()
    normalized_title = title.casefold()
    matches = [
        course
        for course in courses
        if course.display_name.casefold() in normalized_title
        or (course.code and course.code.casefold() in normalized_title)
    ]
    if len(matches) != 1:
        if len(matches) > 1:
            await upsert_review_item(
                session,
                user_id=event.owner_user_id,
                kind="calendar_course_resolution",
                source_type="calendar_event",
                source_id=event.id,
                title=f"Which course is {title}?",
                summary="This calendar event matches more than one current course.",
                payload={"event_id": str(event.id)},
                choices=[
                    {"id": str(course.id), "label": course.display_name}
                    for course in matches
                ],
            )
        return False
    await create_class_meeting(
        session,
        owner_user_id=event.owner_user_id,
        course_section_id=matches[0].id,
        scheduled_start_at=event.start_time,
        scheduled_end_at=event.end_time,
        source_event_id=event.id,
        data={"calendar_title": title, "matching_method": "exact_course_name_or_code"},
    )
    return True
