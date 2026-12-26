import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.files import Commitment, Notification, PlanBlock
from app.models.planning import PlannerRun, PlanningProfile


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def cancel_suppressed_class_reminders(
    session: AsyncSession, *, owner_user_id: uuid.UUID | None = None,
) -> None:
    """Opt-out applies to already queued prompts as well as future scheduling."""
    from app.services.commitments import outstanding_notifications

    opted_in = select(PlanningProfile.owner_user_id).where(
        PlanningProfile.data["class_capture_reminders"].as_boolean() == True,
    )
    statement = update(Notification).where(
        Notification.kind == "class_recording_suggestion", outstanding_notifications(),
        Notification.owner_user_id.notin_(opted_in),
    )
    if owner_user_id is not None:
        statement = statement.where(Notification.owner_user_id == owner_user_id)
    await session.execute(statement.values(status="cancelled"))


async def _put_notification(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    idempotency_key: str,
    kind: str,
    title: str,
    body: str | None,
    scheduled_for: datetime,
    deep_link: str,
    throttle_key: str | None = None,
    commitment_id: uuid.UUID | None = None,
    payload: dict | None = None,
) -> tuple[Notification, bool]:
    existing = (
        await session.execute(
            select(Notification).where(Notification.idempotency_key == idempotency_key)
        )
    ).scalars().first()
    if existing is not None:
        return existing, False
    notification = Notification(
        owner_user_id=owner_user_id,
        commitment_id=commitment_id,
        kind=kind,
        idempotency_key=idempotency_key,
        throttle_key=throttle_key,
        channel="local",
        title=title,
        body=body,
        scheduled_for=scheduled_for,
        deep_link=deep_link,
        payload=payload or {},
    )
    session.add(notification)
    await session.flush()
    return notification, True


def _after_quiet_hours(
    scheduled: datetime,
    *,
    timezone_name: str,
    quiet_hours: dict[str, str],
) -> datetime:
    start_value = quiet_hours.get("start")
    end_value = quiet_hours.get("end")
    if not start_value or not end_value:
        return scheduled
    zone = ZoneInfo(timezone_name)
    local = scheduled.replace(tzinfo=UTC).astimezone(zone)
    quiet_start = time.fromisoformat(start_value)
    quiet_end = time.fromisoformat(end_value)
    local_time = local.timetz().replace(tzinfo=None)
    wraps = quiet_start > quiet_end
    in_quiet = (
        local_time >= quiet_start or local_time < quiet_end
        if wraps
        else quiet_start <= local_time < quiet_end
    )
    if not in_quiet:
        return scheduled
    target_date = local.date()
    if wraps and local_time >= quiet_start:
        target_date += timedelta(days=1)
    adjusted = datetime.combine(target_date, quiet_end, tzinfo=zone)
    return adjusted.astimezone(UTC).replace(tzinfo=None)


async def schedule_school_notifications(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    """Create quiet, idempotent local-delivery requests from canonical School state."""
    from app.models.school import AcademicTerm, AcademicWork, ClassMeeting, CourseSection
    from app.services.school import current_schoolwork_clause

    current = now or _utcnow()
    await cancel_suppressed_class_reminders(session)
    owner_ids = list(
        (
            await session.execute(
                select(AcademicTerm.owner_user_id)
                .where(AcademicTerm.is_active == True)
                .distinct()
            )
        ).scalars().all()
    )
    from app.models.context import LifeArea
    paused = set((await session.execute(select(LifeArea.user_id).where(
        LifeArea.slug == "school", LifeArea.is_active == False,
    ))).scalars().all())
    owner_ids = [o for o in owner_ids if o not in paused]
    created = 0
    for owner_id in owner_ids:
        profile = (
            await session.execute(
                select(PlanningProfile).where(PlanningProfile.owner_user_id == owner_id)
            )
        ).scalars().first()
        term = (
            await session.execute(
                select(AcademicTerm)
                .where(AcademicTerm.owner_user_id == owner_id, AcademicTerm.is_active == True)
                .order_by(AcademicTerm.starts_on.desc())
                .limit(1)
            )
        ).scalars().first()
        timezone_name = profile.timezone if profile else (term.timezone if term else "UTC")
        quiet_hours = profile.quiet_hours if profile else {}
        meetings = (
            await session.execute(
                select(ClassMeeting, CourseSection)
                .join(CourseSection, CourseSection.id == ClassMeeting.course_section_id)
                .where(
                    ClassMeeting.owner_user_id == owner_id,
                    ClassMeeting.status == "scheduled",
                    ClassMeeting.scheduled_start_at >= current,
                    ClassMeeting.scheduled_start_at < current + timedelta(hours=24),
                )
            )
        ).all()
        for meeting, course in meetings:
            if not profile or (profile.data or {}).get("class_capture_reminders") is not True:
                continue
            scheduled = max(meeting.scheduled_start_at - timedelta(minutes=10), current)
            scheduled = _after_quiet_hours(
                scheduled,
                timezone_name=timezone_name,
                quiet_hours=quiet_hours,
            )
            if scheduled >= meeting.scheduled_start_at:
                # A quiet-hours policy may consume the useful lead window. In
                # that case silence is better than a stale post-class nudge.
                continue
            _, was_created = await _put_notification(
                session,
                owner_user_id=owner_id,
                idempotency_key=f"class-recording:{meeting.id}:{meeting.scheduled_start_at.isoformat()}",
                kind="class_recording_suggestion",
                title=f"{course.display_name} starts soon",
                body="Start class capture when you are ready. LifeLog never records automatically.",
                scheduled_for=scheduled,
                deep_link=f"lifelog://school/classes/{meeting.id}/capture",
                throttle_key=f"class:{meeting.id}",
                payload={"class_meeting_id": str(meeting.id), "course_section_id": str(course.id)},
            )
            created += int(was_created)

        zone = ZoneInfo(timezone_name)
        local_now = current.replace(tzinfo=UTC).astimezone(zone)
        preview_text = (profile.data or {}).get("daily_preview_time", "07:00") if profile else "07:00"
        preview_time = time.fromisoformat(str(preview_text))
        preview_local = datetime.combine(local_now.date(), preview_time, tzinfo=zone)
        if preview_local <= local_now:
            preview_local += timedelta(days=1)
        preview_utc = preview_local.astimezone(UTC).replace(tzinfo=None)
        open_count = await session.scalar(
            select(func.count(AcademicWork.id))
            .join(Commitment, Commitment.id == AcademicWork.commitment_id)
            .join(CourseSection, CourseSection.id == AcademicWork.course_section_id)
            .join(AcademicTerm, AcademicTerm.id == CourseSection.term_id)
            .where(
                AcademicWork.owner_user_id == owner_id,
                Commitment.status.notin_(["completed", "cancelled"]),
                current_schoolwork_clause(current),
            )
        )
        if open_count:
            _, was_created = await _put_notification(
                session,
                owner_user_id=owner_id,
                idempotency_key=f"school-daily-preview:{owner_id}:{preview_local.date().isoformat()}",
                kind="school_daily_preview",
                title="Your school day, ready when you are",
                body=f"{int(open_count)} open school item(s). Tap for the next step.",
                scheduled_for=_after_quiet_hours(
                    preview_utc, timezone_name=timezone_name, quiet_hours=quiet_hours,
                ),
                deep_link="lifelog://school/today",
                throttle_key=f"school-daily-preview:{owner_id}",
            )
            created += int(was_created)
        else:
            notices = (await session.execute(select(Notification).where(
                Notification.owner_user_id == owner_id, Notification.kind == "school_daily_preview",
                Notification.status == "pending",
            ))).scalars().all()
            for notice in notices:
                notice.status = "cancelled"
                session.add(notice)

        next_block = (
            await session.execute(
                select(PlanBlock, Commitment, AcademicWork)
                .join(Commitment, Commitment.id == PlanBlock.commitment_id)
                .join(AcademicWork, AcademicWork.commitment_id == Commitment.id)
                .where(
                    PlanBlock.owner_user_id == owner_id,
                    PlanBlock.status == "accepted",
                    PlanBlock.start_at >= current,
                    PlanBlock.start_at < current + timedelta(hours=24),
                    Commitment.status.notin_(["completed", "cancelled"]),
                )
                .order_by(PlanBlock.start_at)
                .limit(1)
            )
        ).first()
        if next_block is not None:
            block, commitment, work = next_block
            scheduled = _after_quiet_hours(
                max(block.start_at - timedelta(minutes=5), current),
                timezone_name=timezone_name,
                quiet_hours=quiet_hours,
            )
            if scheduled < block.end_at:
                _, was_created = await _put_notification(
                    session,
                    owner_user_id=owner_id,
                    idempotency_key=f"school-study-window:{block.id}:{block.start_at.isoformat()}",
                    kind="school_study_window",
                    title=f"Ready for {commitment.title}?",
                    body="Your planned study window is starting. You can begin, skip, or choose a smaller step.",
                    scheduled_for=scheduled,
                    deep_link=f"lifelog://school/work/{work.id}/focus",
                    throttle_key=f"school-study:{commitment.id}",
                    commitment_id=commitment.id,
                    payload={"plan_block_id": str(block.id)},
                )
                created += int(was_created)

        latest_run = (
            await session.execute(
                select(PlannerRun)
                .where(
                    PlannerRun.owner_user_id == owner_id,
                    PlannerRun.status == "completed",
                )
                .order_by(PlannerRun.completed_at.desc())
                .limit(1)
            )
        ).scalars().first()
        infeasible = (latest_run.output or {}).get("infeasible", []) if latest_run else []
        if latest_run is not None and infeasible:
            scheduled = _after_quiet_hours(
                current,
                timezone_name=timezone_name,
                quiet_hours=quiet_hours,
            )
            _, was_created = await _put_notification(
                session,
                owner_user_id=owner_id,
                idempotency_key=f"school-plan-risk:{latest_run.id}",
                kind="school_plan_risk",
                title="Your school plan needs a choice",
                body=f"{len(infeasible)} item(s) do not fit before their protected deadline.",
                scheduled_for=scheduled,
                deep_link="lifelog://school/today",
                throttle_key=f"school-plan-risk:{owner_id}",
                payload={"planner_run_id": str(latest_run.id)},
            )
            created += int(was_created)
    return created
