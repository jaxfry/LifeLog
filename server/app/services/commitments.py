from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.files import Commitment, Notification, PlanBlock
from app.models.planning import PlanningProfile


def reminder_time(commitment: Commitment) -> datetime | None:
    """Apply the base reminder policy while respecting an action's availability."""
    if commitment.due_at is None:
        return None
    scheduled = commitment.due_at - timedelta(minutes=settings.DEFAULT_REMINDER_LEAD_MINUTES)
    if commitment.not_before is not None:
        scheduled = max(scheduled, commitment.not_before)
    return scheduled


async def record_schedule_change(
    session: AsyncSession, commitment: Commitment,
    previous_due_at: datetime | None, previous_not_before: datetime | None,
) -> None:
    """An explicit schedule edit retains the old schedule and invalidates future work blocks."""
    if (commitment.due_at, commitment.not_before) == (previous_due_at, previous_not_before):
        return
    now = datetime.now(UTC).replace(tzinfo=None)
    history = list((commitment.data or {}).get("due_history", []))
    history.append({"due_at": previous_due_at.isoformat() if previous_due_at else None,
                    "not_before": previous_not_before.isoformat() if previous_not_before else None,
                    "changed_at": now.isoformat(), "source": "explicit_edit"})
    commitment.data = {**commitment.data, "due_history": history, "deadline_observed_at": now.isoformat()}
    session.add(commitment)
    await session.execute(update(PlanBlock).where(
        PlanBlock.commitment_id == commitment.id, PlanBlock.status.in_(["suggested", "accepted"]),
        PlanBlock.end_at > now,
    ).values(status="cancelled", updated_at=now))


async def ensure_due_reminder(
    session: AsyncSession, commitment: Commitment, *, kind: str = "commitment_due",
    deep_link: str | None = None, payload: dict | None = None,
) -> Notification | None:
    """One current deadline reminder, adjusted before quiet hours instead of after the deadline."""
    await session.flush()
    fresh = (await session.execute(select(Commitment).where(Commitment.id == commitment.id)
                                   .with_for_update(key_share=True)
                                   .execution_options(populate_existing=True))).scalars().first()
    if fresh is None:
        return None
    commitment = fresh
    scheduled = reminder_time(commitment)
    terminal = commitment.status in {"completed", "cancelled"}
    if scheduled is None or terminal or (commitment.data or {}).get("requires_review"):
        await session.execute(update(Notification).where(
            Notification.commitment_id == commitment.id, Notification.status == "pending",
        ).values(status="cancelled"))
        if terminal:
            now = datetime.now(UTC).replace(tzinfo=None)
            await session.execute(update(PlanBlock).where(
                PlanBlock.commitment_id == commitment.id, PlanBlock.status.in_(["suggested", "accepted"]),
                PlanBlock.end_at > now,
            ).values(status="cancelled", updated_at=now))
        return None
    key = f"due:{commitment.id}:{commitment.due_at.isoformat()}"
    legacy_keys = [key, f"commitment:{commitment.id}:due:{commitment.due_at.isoformat()}",
                   f"schoolwork:{commitment.id}:due:{commitment.due_at.isoformat()}"]
    reminders = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitment.id,
        Notification.kind.in_(["reminder", "commitment_due", "schoolwork_due"]),
    ).order_by(Notification.created_at, Notification.id))).scalars())
    matching = [item for item in reminders if item.idempotency_key in legacy_keys or (
        item.idempotency_key is None and item.scheduled_for == scheduled
    )]
    previous = next((item for item in matching if item.status in {"delivered", "dismissed"}), None) or next(
        (item for item in matching if item.idempotency_key == key), None
    ) or next(iter(matching), None)
    for item in reminders:
        if item.id != (previous.id if previous else None) and item.status == "pending":
            item.status = "cancelled"
            session.add(item)
    if previous is not None and previous.status in {"delivered", "dismissed"}:
        await session.flush()
        return previous
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == commitment.owner_user_id,
    ))).scalars().first()
    quiet = profile.quiet_hours if profile else {}
    if quiet.get("start") and quiet.get("end"):
        zone = ZoneInfo(profile.timezone)
        local = scheduled.replace(tzinfo=UTC).astimezone(zone)
        start, end = time.fromisoformat(quiet["start"]), time.fromisoformat(quiet["end"])
        current = local.time()
        in_quiet = current >= start or current < end if start > end else start <= current < end
        if in_quiet:
            day = local.date() - timedelta(days=1 if start > end and current < end else 0)
            scheduled = (datetime.combine(day, start, tzinfo=zone) - timedelta(minutes=1))
            scheduled = scheduled.astimezone(UTC).replace(tzinfo=None)
    if commitment.not_before and scheduled < commitment.not_before:
        if previous is not None and previous.status == "pending":
            previous.status = "cancelled"
            session.add(previous)
        await session.flush()
        return None
    notification = previous or Notification(
        owner_user_id=commitment.owner_user_id, commitment_id=commitment.id, kind=kind,
        idempotency_key=key, throttle_key=f"commitment:{commitment.id}", scheduled_for=scheduled,
        title=commitment.title, body=commitment.description, deep_link=deep_link, payload=payload or {},
    )
    notification.status = "pending"
    if previous is not None and previous.idempotency_key != key and not any(
        item.idempotency_key == key for item in reminders
    ):
        notification.idempotency_key = key
    notification.scheduled_for = scheduled
    notification.title, notification.body = commitment.title, commitment.description
    notification.kind = kind
    notification.deep_link = deep_link or notification.deep_link
    notification.payload = {**notification.payload, **(payload or {})}
    session.add(notification)
    await session.flush()
    return notification
