"""Reminder delivery reliability: sync visibility, ledger, missed catch-up.

Delivery is an iOS local notification: the server scheduling a reminder does
not mean any phone has it. The phone must fetch ``GET /notifications/schedule``
and ack each alert it actually scheduled (``POST /notifications/{id}/delivered``,
kept for client compatibility; it means "synced to phone", not "seen").

This module makes that gap explicit instead of silent:

- Every reminder carries a delivery ledger in its ``payload["delivery"]``
  (scheduled / synced / fired / cancelled / dismissed events). Storing it on
  the notification row means forget/delete propagation and owner scoping come
  for free and no migration is needed; legacy rows without a ledger get one
  synthesized from their columns at read time.
- Per-client sync state (last schedule fetch vs last ack — a fetch alone does
  not prove the phone scheduled anything, e.g. permission denied) lives in
  ``PlanningProfile.data["notification_sync"]``.
- A reminder whose time passes (plus a small grace) without ever being acked
  is ``missed``: it definitely did not fire. One that was acked is
  ``presumed_fired`` until a client reports ``fired``. Missed reminders are
  surfaced in the brief and as a high-priority Inbox catch-up item.

There is still no APNs/web push: nothing here can wake a phone that never
opens the app. What changes is that the system now *says so* — "reminder set,
phone hasn't synced since accept" — instead of believing its own schedule.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile

# A reminder a few minutes past its time may still be about to sync and fire
# late (the phone fires past-due alerts ~1s after scheduling them). Only call
# it missed once that window has clearly closed.
MISSED_GRACE = timedelta(minutes=15)
REMINDER_KINDS = ("reminder", "commitment_due", "schoolwork_due")
_MAX_CLIENTS = 8
_MAX_EVENTS = 50


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _parse(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed


def delivery(notification: Notification) -> dict:
    return dict((notification.payload or {}).get("delivery") or {})


def record_event(
    notification: Notification, event: str, *, at: datetime | None = None, **details: object,
) -> None:
    """Append one lifecycle event to the reminder's ledger (in place)."""
    moment = at or utcnow()
    ledger = delivery(notification)
    events = list(ledger.get("events") or [])
    events.append({"event": event, "at": moment.isoformat(),
                   **{k: v for k, v in details.items() if v is not None}})
    ledger["events"] = events[-_MAX_EVENTS:]
    if event == "synced":
        ledger.setdefault("synced_at", moment.isoformat())
        ledger["last_synced_at"] = moment.isoformat()
        if details.get("client_id"):
            ledger["synced_client_id"] = details["client_id"]
    elif event == "fired":
        ledger["fired_at"] = moment.isoformat()
        if details.get("client_id"):
            ledger["fired_client_id"] = details["client_id"]
    elif event in {"rescheduled", "resync_required"}:
        # The phone holds a stale copy (or none): it must ack again before
        # anyone claims this reminder is on the phone.
        ledger.pop("synced_at", None)
        ledger.pop("last_synced_at", None)
        ledger.pop("synced_client_id", None)
        ledger.pop("fired_at", None)
    notification.payload = {**(notification.payload or {}), "delivery": ledger}


def mark_scheduled(
    notification: Notification, *, catch_up: bool = False, overdue: bool = False,
    original_scheduled_for: datetime | None = None, at: datetime | None = None,
) -> None:
    ledger = delivery(notification)
    ledger["catch_up"] = catch_up
    ledger["overdue"] = overdue
    if original_scheduled_for is not None:
        ledger["original_scheduled_for"] = original_scheduled_for.isoformat()
    notification.payload = {**(notification.payload or {}), "delivery": ledger}
    record_event(notification, "scheduled", at=at,
                 scheduled_for=notification.scheduled_for.isoformat(),
                 catch_up=catch_up or None, overdue=overdue or None)


def synced_at(notification: Notification) -> datetime | None:
    """When a phone acked scheduling this alert, if ever.

    Legacy rows: the old ack set status=delivered + delivered_at at scheduling
    time, which is exactly a sync ack.
    """
    ledger = delivery(notification)
    parsed = _parse(ledger.get("synced_at"))
    if parsed:
        return parsed
    if notification.status == "delivered" and notification.delivered_at:
        return notification.delivered_at
    return None


def reminder_state(notification: Notification, *, now: datetime | None = None) -> str:
    moment = now or utcnow()
    if notification.status in {"cancelled", "dismissed", "failed"}:
        return notification.status
    ledger = delivery(notification)
    if ledger.get("fired_at"):
        return "fired"
    synced = synced_at(notification) is not None
    if notification.scheduled_for + MISSED_GRACE <= moment:
        return "presumed_fired" if synced else "missed"
    return "synced_to_phone" if synced else "awaiting_phone_sync"


_STATE_MESSAGES = {
    "awaiting_phone_sync": "Reminder set, but your phone hasn't synced since it was created — "
                           "open LifeLog on your phone so the alert is scheduled there.",
    "synced_to_phone": "Reminder synced to your phone.",
    "missed": "Missed reminder: its time passed and your phone never synced it, so it did not fire.",
    "presumed_fired": "Reminder was on your phone when its time came; no fired report received.",
    "fired": "Reminder fired on your phone.",
    "cancelled": "Reminder cancelled.",
    "dismissed": "Reminder dismissed.",
    "failed": "Reminder failed.",
    "none": "No reminder scheduled.",
}


def ledger_entry(notification: Notification, *, now: datetime | None = None) -> dict:
    moment = now or utcnow()
    ledger = delivery(notification)
    events = list(ledger.get("events") or [])
    if not events:
        # Legacy row: synthesize the honest minimum from its columns.
        events = [{"event": "scheduled", "at": _iso(notification.created_at),
                   "scheduled_for": _iso(notification.scheduled_for)}]
        ack = synced_at(notification)
        if ack:
            events.append({"event": "synced", "at": _iso(ack)})
        if notification.status in {"cancelled", "dismissed", "failed"}:
            events.append({"event": notification.status, "at": _iso(notification.dismissed_at)})
    state = reminder_state(notification, now=moment)
    return {
        "id": str(notification.id),
        "commitment_id": str(notification.commitment_id) if notification.commitment_id else None,
        "kind": notification.kind,
        "title": notification.title,
        "status": notification.status,
        "state": state,
        "message": _STATE_MESSAGES.get(state, state),
        "scheduled_for": _iso(notification.scheduled_for),
        "original_scheduled_for": ledger.get("original_scheduled_for"),
        "created_at": _iso(notification.created_at),
        "synced_at": _iso(synced_at(notification)),
        "synced_client_id": ledger.get("synced_client_id"),
        "fired_at": ledger.get("fired_at"),
        "dismissed_at": _iso(notification.dismissed_at),
        "catch_up": bool(ledger.get("catch_up")),
        "overdue": bool(ledger.get("overdue")),
        "events": events,
    }


def commitment_reminder_summary(
    notifications: list[Notification], *, now: datetime | None = None,
) -> dict:
    """Current reminder state for one commitment from its reminder rows."""
    moment = now or utcnow()
    if not notifications:
        return {"state": "none", "message": _STATE_MESSAGES["none"], "scheduled_for": None,
                "synced_at": None, "synced_client_id": None, "fired_at": None,
                "catch_up": False, "overdue": False, "notification_id": None}
    outstanding = [n for n in notifications if n.status in {"pending", "delivered"}]
    current = max(outstanding or notifications, key=lambda n: (n.scheduled_for, n.created_at))
    entry = ledger_entry(current, now=moment)
    return {"state": entry["state"], "message": entry["message"],
            "scheduled_for": entry["scheduled_for"], "synced_at": entry["synced_at"],
            "synced_client_id": entry["synced_client_id"], "fired_at": entry["fired_at"],
            "catch_up": entry["catch_up"], "overdue": entry["overdue"],
            "notification_id": entry["id"]}


# --- Per-client sync registry -------------------------------------------------

async def _profile(session: AsyncSession, owner: uuid.UUID) -> PlanningProfile:
    profile = await session.scalar(
        select(PlanningProfile).where(PlanningProfile.owner_user_id == owner)
    )
    if profile is None:
        # UTC matches the fallback every other reader uses when no profile
        # exists; creating the row only to remember sync state must not invent
        # a timezone the user never chose beyond that existing default.
        profile = PlanningProfile(owner_user_id=owner, timezone="UTC")
        session.add(profile)
        await session.flush()
    return profile


async def record_client_sync(
    session: AsyncSession, owner: uuid.UUID, *, client_id: str | None,
    fetched: bool = False, acked: bool = False, pending_count: int | None = None,
    at: datetime | None = None,
) -> None:
    """Remember when each client last fetched the schedule / acked an alert."""
    moment = at or utcnow()
    profile = await _profile(session, owner)
    registry = dict((profile.data or {}).get("notification_sync") or {})
    key = (client_id or "unknown-client")[:120]
    entry = dict(registry.get(key) or {})
    if fetched:
        entry["last_schedule_fetch_at"] = moment.isoformat()
        if pending_count is not None:
            entry["last_schedule_count"] = pending_count
    if acked:
        entry["last_ack_at"] = moment.isoformat()
    entry["last_seen_at"] = moment.isoformat()
    registry[key] = entry
    if len(registry) > _MAX_CLIENTS:
        oldest = sorted(registry, key=lambda k: registry[k].get("last_seen_at") or "")
        for stale in oldest[: len(registry) - _MAX_CLIENTS]:
            registry.pop(stale, None)
    profile.data = {**(profile.data or {}), "notification_sync": registry}
    profile.updated_at = moment
    session.add(profile)


async def client_sync_state(session: AsyncSession, owner: uuid.UUID) -> dict:
    profile = await session.scalar(
        select(PlanningProfile).where(PlanningProfile.owner_user_id == owner)
    )
    registry = dict((profile.data or {}).get("notification_sync") or {}) if profile else {}
    clients = [
        {"client_id": key,
         "last_schedule_fetch_at": entry.get("last_schedule_fetch_at"),
         "last_ack_at": entry.get("last_ack_at"),
         "last_seen_at": entry.get("last_seen_at")}
        for key, entry in sorted(registry.items())
    ]
    acks = [c["last_ack_at"] for c in clients if c["last_ack_at"]]
    fetches = [c["last_schedule_fetch_at"] for c in clients if c["last_schedule_fetch_at"]]
    return {"clients": clients,
            "last_phone_sync_at": max(acks) if acks else None,
            "last_schedule_fetch_at": max(fetches) if fetches else None}


# --- Missed catch-up ----------------------------------------------------------

async def missed_notifications(
    session: AsyncSession, owner: uuid.UUID, *, now: datetime | None = None, limit: int = 50,
) -> list[Notification]:
    moment = now or utcnow()
    rows = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner,
        Notification.status == "pending",
        Notification.kind.in_(REMINDER_KINDS),
        Notification.scheduled_for <= moment - MISSED_GRACE,
    ).order_by(col(Notification.scheduled_for).asc()).limit(limit))).scalars())
    return [row for row in rows if reminder_state(row, now=moment) == "missed"]


async def sweep_missed_reminders(
    session: AsyncSession, owner: uuid.UUID, *, now: datetime | None = None,
) -> int:
    """Surface each missed reminder once as a high-priority Inbox item.

    Idempotent per notification (unique source), and a decided item is never
    resurrected. Returns how many items are newly pending.
    """
    from app.models.context import ReviewItem
    from app.services.inbox import upsert_review_item

    moment = now or utcnow()
    created = 0
    for notice in await missed_notifications(session, owner, now=moment):
        existing = await session.scalar(select(ReviewItem).where(
            ReviewItem.user_id == owner, ReviewItem.source_type == "missed_reminder",
            ReviewItem.source_id == notice.id,
        ))
        if existing is not None:
            # Already surfaced (pending) or decided: never duplicate/resurrect.
            continue
        commitment = (
            await session.get(Commitment, notice.commitment_id) if notice.commitment_id else None
        )
        if commitment is not None and commitment.status in {"completed", "cancelled"}:
            continue
        due = ""
        if commitment is not None:
            due_date = (commitment.data or {}).get("due_date")
            if due_date:
                due = f" It was due {due_date}."
            elif commitment.due_at:
                due = f" It was due {commitment.due_at.isoformat()}Z."
        item = await upsert_review_item(
            session, user_id=owner, kind="missed_reminder", source_type="missed_reminder",
            source_id=notice.id, title=f"Missed reminder: {notice.title}",
            summary=(
                f"Missed reminder: {notice.title} was due to remind you at "
                f"{notice.scheduled_for.isoformat()}Z, but your phone never synced it, "
                f"so it did not fire.{due}"
            ),
            payload={"notification_id": str(notice.id),
                     "commitment_id": str(notice.commitment_id) if notice.commitment_id else None,
                     "scheduled_for": notice.scheduled_for.isoformat()},
            consequential=True, priority="high",
            choices=[{"id": "accept", "label": "Got it"}, {"id": "dismiss", "label": "Dismiss"}],
        )
        created += 1
        session.add(item)
    return created
