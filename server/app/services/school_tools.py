"""Optional School read tools over the shared assistant services."""
from __future__ import annotations

import json
import uuid
from datetime import UTC
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, CommitmentProgress, FileAttachment
from app.models.school import (
    AcademicWork,
    ClassMeeting,
    CourseSection,
    LearningObjective,
    MasteryObservation,
)
from app.services.context import scoped_target_ids, target_visible
from app.services.tools import (
    CalculateSchoolWorkloadArgs,
    GroundedPracticeArgs,
    InspectClassMeetingArgs,
    InspectCourseEvidenceArgs,
    InspectMasteryArgs,
    InspectProgressCandidatesArgs,
    InspectSchoolworkArgs,
    ListCoursesArgs,
    SchoolTodayArgs,
    _generate_plan,
    _iso,
)


async def _school_today(session, args: SchoolTodayArgs, *, user_id, area_id=None) -> dict:
    from app.services.school import dashboard

    value = await dashboard(session, user_id, now=args.now, area_id=area_id)
    return {
        "generated_at": _iso(value["generated_at"]),
        "next_meeting": (
            {
                "id": str(value["next_meeting"].id),
                "course_section_id": str(value["next_meeting"].course_section_id),
                "start_at": _iso(value["next_meeting"].scheduled_start_at),
                "end_at": _iso(value["next_meeting"].scheduled_end_at),
                "status": value["next_meeting"].status,
            }
            if value["next_meeting"]
            else None
        ),
        "open_work": [
            {
                "academic_work_id": str(item["academic_work"].id),
                "commitment_id": str(item["commitment"].id),
                "course": item["course"].display_name,
                "title": item["commitment"].title,
                "kind": item["academic_work"].kind,
                "due_at": _iso(item["commitment"].due_at),
                "status": item["commitment"].status,
                "is_overdue": item["is_overdue"],
            }
            for item in value["open_work"]
        ],
        "overdue_count": value["overdue_count"],
    }


async def _owned_course_by_name(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    course_name: str,
) -> CourseSection | None:
    return (
        await session.execute(
            select(CourseSection)
            .where(
                CourseSection.owner_user_id == user_id,
                CourseSection.display_name.ilike(f"%{course_name}%"),
                CourseSection.is_active == True,
            )
            .order_by(CourseSection.display_name)
            .limit(1)
        )
    ).scalars().first()


async def _inspect_course_evidence(
    session, args: InspectCourseEvidenceArgs, *, user_id, area_id, **_
) -> dict:
    course = await _owned_course_by_name(
        session,
        user_id=user_id,
        course_name=args.course_name,
    )
    if course is None:
        return {"error": f"No current course matching {args.course_name!r}."}
    rows = (
        await session.execute(
            select(EvidenceSpan, EvidenceDocument, FileAttachment)
            .join(EvidenceDocument, EvidenceDocument.id == EvidenceSpan.document_id)
            .join(FileAttachment, FileAttachment.id == EvidenceDocument.source_file_id)
            .where(
                EvidenceDocument.owner_user_id == user_id,
                EvidenceDocument.is_superseded == False,
                FileAttachment.owner_user_id == user_id,
            )
            .order_by(EvidenceDocument.created_at.desc(), EvidenceSpan.sequence)
            .limit(300)
        )
    ).all()
    course_key = str(course.id)
    query_tokens = set((args.query or "").casefold().split())
    candidates = []
    for span, document, attachment in rows:
        metadata_text = json.dumps(attachment.user_metadata or {}, sort_keys=True)
        if course_key not in metadata_text and course.display_name.casefold() not in metadata_text.casefold():
            continue
        if area_id is not None and not await target_visible(
            session,
            user_id=user_id,
            target_type="evidence_span",
            target_id=span.id,
            area_id=area_id,
        ):
            continue
        token_score = sum(token in span.text.casefold() for token in query_tokens)
        candidates.append((token_score, span, document))
    candidates.sort(key=lambda item: (item[0], item[1].created_at), reverse=True)
    selected = candidates[: args.limit]
    return {
        "course": {"id": str(course.id), "name": course.display_name, "code": course.code},
        "query": args.query,
        "evidence": [
            {
                "span_id": str(span.id),
                "document_id": str(document.id),
                "text": span.text[:4000],
                "page_number": span.page_number,
                "start_seconds": span.start_seconds,
                "end_seconds": span.end_seconds,
                "speaker": span.speaker_label,
                "locator": span.locator,
            }
            for _, span, document in selected
        ],
        "coverage_warning": (
            None
            if selected
            else "No course-linked evidence spans were found. Do not infer what was taught."
        ),
    }


async def _inspect_schoolwork(
    session, args: InspectSchoolworkArgs, *, user_id, area_id=None
) -> dict:
    try:
        zone = ZoneInfo(args.timezone)
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    statement = (
        select(AcademicWork, Commitment, CourseSection)
        .join(Commitment, Commitment.id == AcademicWork.commitment_id)
        .join(CourseSection, CourseSection.id == AcademicWork.course_section_id)
        .where(AcademicWork.owner_user_id == user_id)
    )
    if args.course_name:
        statement = statement.where(CourseSection.display_name.ilike(f"%{args.course_name}%"))
    if area_id is not None:
        ids = await scoped_target_ids(session, area_id=area_id, user_id=user_id, target_type="commitment")
        statement = statement.where(Commitment.id.in_(ids))
    if not args.include_completed:
        statement = statement.where(Commitment.status.notin_(["completed", "cancelled"]))
    rows = (
        await session.execute(
            statement.order_by(col(Commitment.due_at).asc().nulls_last()).limit(args.limit)
        )
    ).all()
    return {
        "course_filter": args.course_name,
        "empty_result_hint": (
            "No matching course-filtered work. Retry without course_name or list_school_courses; "
            "course_name is not an assignment title. This does not establish that the assignment is absent."
            if not rows and args.course_name else None
        ),
        "schoolwork": [
            {
                "academic_work_id": str(work.id),
                "commitment_id": str(commitment.id),
                "course": course.display_name,
                "title": commitment.title,
                "description": commitment.description,
                "kind": work.kind,
                "status": commitment.status,
                "due_at": _iso(commitment.due_at),
                "due_at_local": (
                    commitment.due_at.replace(tzinfo=UTC).astimezone(zone).isoformat()
                    if commitment.due_at is not None else None
                ),
                "timezone": str(zone),
                "estimate_min_minutes": work.estimate_min_minutes,
                "estimate_max_minutes": work.estimate_max_minutes,
            }
            for work, commitment, course in rows
        ]
    }


async def _inspect_mastery(session, args: InspectMasteryArgs, *, user_id, area_id=None) -> dict:
    course = await _owned_course_by_name(
        session,
        user_id=user_id,
        course_name=args.course_name,
    )
    if course is None:
        return {"error": f"No current course matching {args.course_name!r}."}
    if area_id is not None and not await target_visible(
        session, user_id=user_id, target_type="course_section", target_id=course.id, area_id=area_id,
    ):
        return {"error": "Course is not visible in this context"}
    objectives = (
        await session.execute(
            select(LearningObjective)
            .where(
                LearningObjective.owner_user_id == user_id,
                LearningObjective.course_section_id == course.id,
            )
            .order_by(LearningObjective.created_at)
            .limit(args.limit)
        )
    ).scalars().all()
    if area_id is not None:
        ids = await scoped_target_ids(session, area_id=area_id, user_id=user_id, target_type="learning_objective")
        spans = await scoped_target_ids(session, area_id=area_id, user_id=user_id, target_type="evidence_span")
        objectives = [item for item in objectives if item.id in ids
                      and (item.evidence_span_id is None or item.evidence_span_id in spans)]
    observations = (
        await session.execute(
            select(MasteryObservation)
            .where(
                MasteryObservation.owner_user_id == user_id,
                MasteryObservation.learning_objective_id.in_([item.id for item in objectives]),
            )
            .order_by(MasteryObservation.observed_at.desc())
        )
    ).scalars().all() if objectives else []
    if area_id is not None:
        observations = [item for item in observations
                        if item.evidence_span_id is None or item.evidence_span_id in spans]
    by_objective: dict[uuid.UUID, list[MasteryObservation]] = {}
    for observation in observations:
        by_objective.setdefault(observation.learning_objective_id, []).append(observation)
    return {
        "course": course.display_name,
        "objectives": [
            {
                "id": str(objective.id),
                "description": objective.description,
                "evidence_span_id": str(objective.evidence_span_id) if objective.evidence_span_id else None,
                "observations": [
                    {
                        "method": observation.method,
                        "value": observation.value,
                        "value_text": observation.value_text,
                        "confidence": observation.confidence,
                        "evidence_span_id": (
                            str(observation.evidence_span_id) if observation.evidence_span_id else None
                        ),
                        "observed_at": _iso(observation.observed_at),
                    }
                    for observation in by_objective.get(objective.id, [])
                ],
                "coverage": "observed" if by_objective.get(objective.id) else "unknown",
            }
            for objective in objectives
        ],
        "interpretation": "Unknown coverage is not evidence of low mastery.",
    }


async def _list_courses(session, args: ListCoursesArgs, *, user_id, area_id=None) -> dict:
    statement = select(CourseSection).where(CourseSection.owner_user_id == user_id)
    if area_id is not None:
        ids = await scoped_target_ids(session, area_id=area_id, user_id=user_id, target_type="course_section")
        statement = statement.where(CourseSection.id.in_(ids))
    if not args.include_inactive:
        statement = statement.where(CourseSection.is_active == True)
    courses = (
        await session.execute(statement.order_by(CourseSection.display_name))
    ).scalars().all()
    return {
        "courses": [
            {
                "id": str(course.id),
                "name": course.display_name,
                "code": course.code,
                "section": course.section,
                "room": course.room,
                "active": course.is_active,
            }
            for course in courses
        ]
    }


async def _inspect_class_meeting(
    session, args: InspectClassMeetingArgs, *, user_id, area_id, **_
) -> dict:
    meeting = await session.get(ClassMeeting, args.meeting_id)
    if meeting is None or meeting.owner_user_id != user_id:
        return {"error": "Class meeting not found."}
    if area_id is not None and not await target_visible(
        session,
        user_id=user_id,
        target_type="class_meeting",
        target_id=meeting.id,
        area_id=area_id,
    ):
        return {"error": "Class meeting is not visible in this context."}
    course = await session.get(CourseSection, meeting.course_section_id)
    documents = []
    if meeting.capture_id is not None:
        documents = (
            await session.execute(
                select(EvidenceDocument).where(
                    EvidenceDocument.owner_user_id == user_id,
                    EvidenceDocument.capture_id == meeting.capture_id,
                    EvidenceDocument.is_superseded == False,
                )
            )
        ).scalars().all()
    spans = []
    if documents:
        spans = (
            await session.execute(
                select(EvidenceSpan)
                .where(EvidenceSpan.document_id.in_([item.id for item in documents]))
                .order_by(EvidenceSpan.start_seconds, EvidenceSpan.page_number, EvidenceSpan.sequence)
                .limit(100)
            )
        ).scalars().all()
    return {
        "meeting": {
            "id": str(meeting.id),
            "course": course.display_name if course else None,
            "scheduled_start_at": _iso(meeting.scheduled_start_at),
            "scheduled_end_at": _iso(meeting.scheduled_end_at),
            "actual_start_at": _iso(meeting.actual_start_at),
            "actual_end_at": _iso(meeting.actual_end_at),
            "status": meeting.status,
            "capture_id": str(meeting.capture_id) if meeting.capture_id else None,
        },
        "evidence": [
            {
                "span_id": str(span.id),
                "text": span.text[:4000],
                "page_number": span.page_number,
                "start_seconds": span.start_seconds,
                "end_seconds": span.end_seconds,
                "speaker": span.speaker_label,
                "locator": span.locator,
            }
            for span in spans
        ],
        "coverage_warning": None if spans else "No processed class evidence is available yet.",
    }


async def _calculate_school_workload(
    session, args: CalculateSchoolWorkloadArgs, *, user_id, area_id=None
) -> dict:
    statement = (
        select(AcademicWork, Commitment, CourseSection)
        .join(Commitment, Commitment.id == AcademicWork.commitment_id)
        .join(CourseSection, CourseSection.id == AcademicWork.course_section_id)
        .where(
            AcademicWork.owner_user_id == user_id,
            Commitment.status.in_(["suggested", "planned", "in_progress"]),
        )
    )
    if args.due_until is not None:
        statement = statement.where(Commitment.due_at <= args.due_until)
    if area_id is not None:
        ids = await scoped_target_ids(session, area_id=area_id, user_id=user_id, target_type="commitment")
        statement = statement.where(Commitment.id.in_(ids))
    rows = (await session.execute(statement)).all()
    items = []
    total_remaining = 0
    unknown_estimates = 0
    for work, commitment, course in rows:
        confirmed = (
            await session.execute(
                select(func.coalesce(func.sum(CommitmentProgress.amount), 0.0)).where(
                    CommitmentProgress.commitment_id == commitment.id,
                    CommitmentProgress.unit == "minutes",
                    CommitmentProgress.confirmation_state == "confirmed",
                )
            )
        ).scalar_one()
        estimate = work.estimate_max_minutes or work.estimate_min_minutes
        remaining = max(estimate - int(confirmed), 0) if estimate is not None else None
        if remaining is None:
            unknown_estimates += 1
        else:
            total_remaining += remaining
        items.append(
            {
                "commitment_id": str(commitment.id),
                "course": course.display_name,
                "title": commitment.title,
                "due_at": _iso(commitment.due_at),
                "estimate_minutes": estimate,
                "confirmed_minutes": int(confirmed),
                "remaining_minutes": remaining,
            }
        )
    return {
        "total_known_remaining_minutes": total_remaining,
        "unknown_estimate_count": unknown_estimates,
        "items": items,
        "interpretation": "The total excludes work whose effort is unknown.",
    }


async def _inspect_progress_candidates(
    session, args: InspectProgressCandidatesArgs, *, user_id, area_id=None
) -> dict:
    statement = (
        select(CommitmentProgress, Commitment)
        .join(Commitment, Commitment.id == CommitmentProgress.commitment_id)
        .join(AcademicWork, AcademicWork.commitment_id == Commitment.id)
        .where(
            CommitmentProgress.owner_user_id == user_id,
            CommitmentProgress.confirmation_state == "pending",
        )
    )
    if args.commitment_title:
        statement = statement.where(Commitment.title.ilike(f"%{args.commitment_title}%"))
    if area_id is not None:
        ids = await scoped_target_ids(session, area_id=area_id, user_id=user_id, target_type="commitment")
        statement = statement.where(Commitment.id.in_(ids))
    rows = (await session.execute(statement.limit(args.limit))).all()
    return {
        "candidates": [
            {
                "id": str(progress.id),
                "commitment_id": str(commitment.id),
                "title": commitment.title,
                "amount": progress.amount,
                "unit": progress.unit,
                "origin": progress.origin,
                "confidence": progress.confidence,
                "evidence_span_id": str(progress.evidence_span_id) if progress.evidence_span_id else None,
                "note": progress.note,
            }
            for progress, commitment in rows
        ],
        "policy": "Pending candidates do not count as completion or confirmed effort.",
    }


async def _generate_grounded_practice(
    session, args: GroundedPracticeArgs, *, user_id, area_id, **_
) -> dict:
    evidence = await _inspect_course_evidence(
        session,
        InspectCourseEvidenceArgs(
            course_name=args.course_name,
            query=args.topic,
            limit=min(args.question_count * 2, 30),
        ),
        user_id=user_id,
        area_id=area_id,
    )
    if evidence.get("error") or not evidence.get("evidence"):
        return {
            **evidence,
            "questions": [],
            "instruction": "Do not create practice questions without lesson evidence.",
        }
    return {
        **evidence,
        "question_count": args.question_count,
        "instruction": (
            "Create questions only from these spans, attach supporting span_id values to every "
            "question and answer, and keep answers hidden until requested. Clearly label any "
            "reasoning step that is not stated verbatim in the evidence."
        ),
    }



HANDLERS = {
    "school_today": _school_today,
    "inspect_course_evidence": _inspect_course_evidence,
    "inspect_schoolwork": _inspect_schoolwork,
    "inspect_mastery": _inspect_mastery,
    "list_courses": _list_courses,
    "inspect_class_meeting": _inspect_class_meeting,
    "calculate_school_workload": _calculate_school_workload,
    "simulate_school_plan": _generate_plan,
    "inspect_progress_candidates": _inspect_progress_candidates,
    "generate_grounded_practice": _generate_grounded_practice,
}
