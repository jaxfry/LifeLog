"""One current-work contract over shared commitments, independent of the UI."""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.utils.intervals import naive_utc
from app.models.context import ReviewItem
from app.models.files import Commitment, PlanBlock
from app.models.planning import AvailabilityWindow, PlanningProfile
from app.models.school import AcademicTerm, AcademicWork, ClassMeeting, CourseSection
from app.services.context import get_owned_area, scoped_target_ids
from app.services.school import current_schoolwork_clause


async def current_workload(
    session: AsyncSession, *, owner_user_id: uuid.UUID, area_id: uuid.UUID | None = None,
    now: datetime | None = None, available_minutes: int = 15,
) -> dict:
    """Recommend a bounded start from accepted work, never infer that an empty list is complete."""
    current = naive_utc(now) if now else datetime.now(UTC).replace(tzinfo=None)
    if not 1 <= available_minutes <= 240:
        raise ValueError("available_minutes must be between 1 and 240")
    statement = select(Commitment).where(Commitment.owner_user_id == owner_user_id,
                                        Commitment.status.in_(["planned", "in_progress"]))
    archived = select(AcademicWork.commitment_id).join(Commitment, Commitment.id == AcademicWork.commitment_id).join(
        CourseSection, CourseSection.id == AcademicWork.course_section_id
    ).join(AcademicTerm, AcademicTerm.id == CourseSection.term_id).where(
        AcademicWork.owner_user_id == owner_user_id,
        ~current_schoolwork_clause(current),
    )
    statement = statement.where(Commitment.id.notin_(archived))
    if area_id is not None:
        if await get_owned_area(session, area_id, owner_user_id) is None:
            raise ValueError("Unknown Life Area")
        visible = await scoped_target_ids(session, area_id=area_id, user_id=owner_user_id, target_type="commitment")
        statement = statement.where(Commitment.id.in_(visible))
    rows = list((await session.execute(statement.order_by(Commitment.due_at.asc().nulls_last(),
                                                        Commitment.created_at, Commitment.id).limit(501))).scalars())
    truncated = len(rows) > 500
    rows = rows[:500]
    states = select(Commitment.id, Commitment.status).where(
        Commitment.owner_user_id == owner_user_id,
    )
    if area_id is not None:
        states = states.where(Commitment.id.in_(visible))
    all_states = dict((await session.execute(states)).all())
    items, eligible = [], []
    for record in rows:
        data = record.data or {}
        blockers = []
        if data.get("requires_review"):
            blockers.append("Consequential details need confirmation")
        if record.not_before and record.not_before > current:
            blockers.append("Not available yet")
        dependencies = data.get("depends_on_commitment_ids", [])
        if not isinstance(dependencies, list):
            blockers.append("Invalid prerequisites need correction")
            dependencies = []
        for dependency in dependencies:
            try:
                dependency_id = uuid.UUID(str(dependency))
            except (ValueError, TypeError):
                blockers.append("An invalid prerequisite needs correction")
                continue
            if all_states.get(dependency_id) != "completed":
                blockers.append("A prerequisite is not completed")
        item = {"id": str(record.id), "title": record.title, "status": record.status,
                "due_at": record.due_at.isoformat() if record.due_at else None,
                "date_precision": data.get("date_precision", "specified" if record.due_at else "unknown"),
                "is_overdue": bool(record.due_at and record.due_at < current), "blockers": sorted(set(blockers)),
                "source_capture_ids": data.get("capture_ids", []),
                "evidence_span_id": data.get("evidence_span_id"), "remaining_effort_known": False}
        items.append(item)
        if not blockers:
            eligible.append(item)
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == owner_user_id,
    ))).scalars().first()
    zone = ZoneInfo(profile.timezone if profile else "UTC")
    local = current.replace(tzinfo=UTC).astimezone(zone)
    windows = list((await session.execute(select(AvailabilityWindow).where(
        AvailabilityWindow.owner_user_id == owner_user_id,
    ))).scalars())
    weekday_windows = [window for window in windows if window.weekday == local.weekday()]
    unavailable = any(window.kind == "blocked" and window.starts_at <= local.time() < window.ends_at
                      for window in weekday_windows)
    if any(window.kind in {"available", "preferred"} for window in windows):
        allowed = [window for window in weekday_windows if window.kind in {"available", "preferred"}
                   and window.starts_at <= local.time() < window.ends_at]
        if not allowed:
            unavailable = True
        elif allowed:
            allowed_end = max(datetime.combine(local.date(), window.ends_at, tzinfo=zone)
                              .astimezone(UTC).replace(tzinfo=None) for window in allowed)
            available_minutes = min(available_minutes, max(int((allowed_end - current).total_seconds() // 60), 0))
    fixed_statement = select(PlanBlock).where(
        PlanBlock.owner_user_id == owner_user_id, PlanBlock.status == "accepted",
        PlanBlock.start_at < current + timedelta(hours=4), PlanBlock.end_at > current,
    )
    meetings_statement = select(ClassMeeting).where(
        ClassMeeting.owner_user_id == owner_user_id, ClassMeeting.status.notin_(["cancelled", "missed"]),
        ClassMeeting.scheduled_end_at > current,
        ClassMeeting.scheduled_start_at < current + timedelta(hours=4),
    )
    if area_id is not None:
        fixed_statement = fixed_statement.where(PlanBlock.commitment_id.in_(visible))
        meeting_ids = await scoped_target_ids(
            session, area_id=area_id, user_id=owner_user_id, target_type="class_meeting"
        )
        meetings_statement = meetings_statement.where(ClassMeeting.id.in_(meeting_ids))
    fixed = [(block.start_at, block.end_at) for block in (await session.execute(fixed_statement)).scalars()]
    fixed += [(meeting.scheduled_start_at, meeting.scheduled_end_at)
              for meeting in (await session.execute(meetings_statement)).scalars()]
    for start, end in fixed:
        if start <= current < end:
            unavailable = True
        elif start > current:
            available_minutes = min(available_minutes, max(int((start - current).total_seconds() // 60), 0))
    for window in weekday_windows:
        if window.kind == "blocked" and window.starts_at > local.time():
            blocked_at = datetime.combine(local.date(), window.starts_at, tzinfo=zone)
            gap = int((blocked_at.astimezone(UTC).replace(tzinfo=None) - current).total_seconds() // 60)
            available_minutes = min(available_minutes, max(gap, 0))
    next_action = None
    if eligible and not unavailable and available_minutes >= 5:
        item = eligible[0]
        preferred = profile.preferred_block_minutes if profile else [5, 15, 25]
        minutes = max((value for value in preferred if 5 <= value <= available_minutes), default=5)
        next_action = {"commitment_id": item["id"], "title": item["title"], "start_minutes": minutes,
                       "reason": "Earliest accepted deadline with no recorded prerequisite or availability blocker",
                       "is_completion_estimate": False}
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_user_id, ReviewItem.status == "pending",
    ))).scalars())
    if area_id is not None:
        # Scope decisions before reporting their count, including capture-derived intake.
        capture_ids = await scoped_target_ids(session, area_id=area_id, user_id=owner_user_id, target_type="capture")
        file_ids = await scoped_target_ids(session, area_id=area_id, user_id=owner_user_id,
                                           target_type="file_attachment")
        visible_decisions = []
        for item in pending:
            if item.capture_id is not None:
                allowed = item.capture_id in capture_ids
            else:
                source_file = (item.payload.get("action") or {}).get("source_file_id")
                allowed = str(source_file) in {str(value) for value in file_ids} if source_file else (
                    item.life_area_id == area_id
                )
            if allowed:
                visible_decisions.append(item)
        pending = visible_decisions
    return {"generated_at": current.isoformat(), "items": items, "next_action": next_action,
            "pending_decisions": len(pending), "truncated": truncated, "complete_coverage": False,
            "decisions": [{"id": str(item.id), "title": item.title, "summary": item.summary,
                           "choices": item.choices} for item in pending[:20]],
            "availability_warning": (
                "A fixed commitment or availability policy blocks starting now" if unavailable else None
            ),
            "coverage_warning": "This is captured/connected work. Uncaptured class announcements are unknown."}
