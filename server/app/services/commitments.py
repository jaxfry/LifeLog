from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile


def reminder_time(commitment: Commitment) -> datetime | None:
    """Apply the base reminder policy while respecting an action's availability."""
    if commitment.due_at is None:
        return None
    scheduled = commitment.due_at - timedelta(minutes=settings.DEFAULT_REMINDER_LEAD_MINUTES)
    if commitment.not_before is not None:
        scheduled = max(scheduled, commitment.not_before)
    return scheduled


async def ensure_due_reminder(
    session: AsyncSession, commitment: Commitment, *, kind: str = "commitment_due",
    deep_link: str | None = None, payload: dict | None = None,
) -> Notification | None:
    """One current deadline reminder, adjusted before quiet hours instead of after the deadline."""
    scheduled = reminder_time(commitment)
    if scheduled is None or commitment.status in {"completed", "cancelled"}:
        return None
    key = f"due:{commitment.id}:{commitment.due_at.isoformat()}"
    previous = (await session.execute(
        select(Notification).where(Notification.idempotency_key == key)
    )).scalars().first()
    if previous is not None and previous.status != "cancelled":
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
        return None
    notification = previous or Notification(
        owner_user_id=commitment.owner_user_id, commitment_id=commitment.id, kind=kind,
        idempotency_key=key, throttle_key=f"commitment:{commitment.id}", scheduled_for=scheduled,
        title=commitment.title, body=commitment.description, deep_link=deep_link, payload=payload or {},
    )
    notification.status = "pending"
    notification.scheduled_for = scheduled
    notification.title, notification.body = commitment.title, commitment.description
    notification.kind = kind
    notification.deep_link = deep_link or notification.deep_link
    notification.payload = {**notification.payload, **(payload or {})}
    session.add(notification)
    await session.flush()
    return notification
