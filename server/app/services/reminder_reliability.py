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

from sqlalchemy import and_, case, func, not_, or_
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
# Ack provenance: only a phone/device client may prove an alert is on the
# phone. A web (or unidentified) ack is recorded as itself and never sets
# synced_to_phone / last_phone_sync_at — otherwise any browser ack falsifies
# the ledger into presumed_fired and the phone can never fetch the alert.
_PHONE_KINDS = {"phone", "iphone", "ios", "android", "mobile", "device"}
_PHONE_ID_PREFIXES = ("ios-", "ios_", "iphone", "android-", "android_",
                      "phone-", "phone_", "mobile-", "mobile_")
_WEB_KINDS = {"web", "browser", "web-browser", "desktop", "macos", "windows", "linux"}
REMINDER_STATES = ("awaiting_phone_sync", "synced_to_phone", "missed",
                   "presumed_fired", "fired", "cancelled", "dismissed", "failed")
# A fired report whose claimed time diverges from server receipt by more
# than this is clock skew: recorded and flagged, never dropped.
CLOCK_SKEW_FLAG = timedelta(minutes=5)


def clock_skew(claimed: datetime | None, received_at: datetime) -> tuple[bool, int | None]:
    """(flagged, signed seconds) for a client-claimed time vs server receipt.

    Same contract as fired reports, applied to capture/ingest timestamps:
    skew is recorded and flagged, never rejected — a phone clock running
    ahead must not lose the capture, but a future ``captured_at`` silently
    re-dating obligations is exactly the failure the flag exists to name.
    """
    if claimed is None:
        return False, None
    seconds = int((claimed - received_at).total_seconds())
    return abs(seconds) > CLOCK_SKEW_FLAG.total_seconds(), seconds


def classify_client(client_id: str | None, client_kind: str | None = None) -> str:
    """Provenance of an acking client: ``phone``, ``web`` or ``unknown``.

    An explicit ``client_kind`` wins; otherwise the stable per-install id
    the iOS client mints (``ios-<uuid>``) and similar phone prefixes count
    as phone, web/browser ids as web, and anything else — including no
    identity at all — is unknown and cannot prove phone sync.
    """
    kind = (client_kind or "").strip().casefold()
    if kind in _PHONE_KINDS:
        return "phone"
    if kind in _WEB_KINDS:
        return "web"
    if kind:
        return "unknown"
    identifier = (client_id or "").strip().casefold()
    if identifier.startswith(_PHONE_ID_PREFIXES):
        return "phone"
    if identifier.startswith(("web", "browser")):
        return "web"
    return "unknown"


def is_phone_client(client_id: str | None, client_kind: str | None = None) -> bool:
    return classify_client(client_id, client_kind) == "phone"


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
        ledger["synced_client_kind"] = details.get("client_kind") or "phone"
    elif event in {"client_ack", "client_fired_claim"}:
        # A non-phone ack/claim: visible in the ledger as itself, but it
        # must never move synced_at/fired_at or the reminder state.
        ledger["last_client_ack"] = {
            "event": event, "at": moment.isoformat(),
            "client_id": details.get("client_id"),
            "client_kind": details.get("client_kind") or "unknown",
        }
    elif event == "fired":
        ledger["fired_at"] = moment.isoformat()
        if details.get("client_id"):
            ledger["fired_client_id"] = details["client_id"]
        ledger["fired_client_kind"] = details.get("client_kind") or "phone"
        for key in ("fired_received_at", "fired_clock_skew_seconds", "clock_skew"):
            if details.get(key) is not None:
                ledger[key] = details[key]
    elif event in {"rescheduled", "resync_required"}:
        # The phone holds a stale copy (or none): it must ack again before
        # anyone claims this reminder is on the phone.
        for key in ("synced_at", "last_synced_at", "synced_client_id",
                    "synced_client_kind", "fired_at", "fired_client_id",
                    "fired_client_kind", "fired_received_at",
                    "fired_clock_skew_seconds", "clock_skew"):
            ledger.pop(key, None)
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


def _provenance_is_phone(ledger: dict, prefix: str) -> bool:
    """Whether a recorded synced/fired claim came from a phone client.

    Rows recorded before provenance existed carry no client kind; a phone
    id prefix still counts, and a claim with no identity at all keeps its
    legacy trust (it cannot be distinguished from an old phone ack). A
    claim positively identified as web/unknown never counts.
    """
    kind = ledger.get(f"{prefix}_client_kind")
    client_id = ledger.get(f"{prefix}_client_id")
    if kind:
        return classify_client(client_id, str(kind)) == "phone"
    if client_id:
        return classify_client(str(client_id)) == "phone"
    return True


def synced_at(notification: Notification) -> datetime | None:
    """When a phone acked scheduling this alert, if ever.

    Legacy rows: the old ack set status=delivered + delivered_at at scheduling
    time, which is exactly a sync ack — unless the ledger positively
    identifies that ack as a web/unknown client, in which case it never
    proved the phone had anything.
    """
    ledger = delivery(notification)
    if not _provenance_is_phone(ledger, "synced"):
        return None
    parsed = _parse(ledger.get("synced_at"))
    if parsed:
        return parsed
    if notification.status == "delivered" and notification.delivered_at:
        return notification.delivered_at
    return None


def fired_at(notification: Notification) -> datetime | None:
    """Claimed fire time from a phone report, if any (skew included)."""
    ledger = delivery(notification)
    if not _provenance_is_phone(ledger, "fired"):
        return None
    return _parse(ledger.get("fired_at"))


def reminder_state(notification: Notification, *, now: datetime | None = None) -> str:
    moment = now or utcnow()
    if notification.status in {"cancelled", "dismissed", "failed"}:
        return notification.status
    if fired_at(notification) is not None:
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
        "synced_client_kind": ledger.get("synced_client_kind"),
        "last_client_ack": ledger.get("last_client_ack"),
        "fired_at": _iso(fired_at(notification)),
        "fired_received_at": ledger.get("fired_received_at"),
        "fired_clock_skew_seconds": ledger.get("fired_clock_skew_seconds"),
        "clock_skew": bool(ledger.get("clock_skew")),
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
                "last_client_ack": None, "clock_skew": False,
                "catch_up": False, "overdue": False, "notification_id": None}
    outstanding = [n for n in notifications if n.status in {"pending", "delivered"}]
    current = max(outstanding or notifications, key=lambda n: (n.scheduled_for, n.created_at))
    entry = ledger_entry(current, now=moment)
    return {"state": entry["state"], "message": entry["message"],
            "scheduled_for": entry["scheduled_for"], "synced_at": entry["synced_at"],
            "synced_client_id": entry["synced_client_id"], "fired_at": entry["fired_at"],
            "last_client_ack": entry["last_client_ack"], "clock_skew": entry["clock_skew"],
            "catch_up": entry["catch_up"], "overdue": entry["overdue"],
            "notification_id": entry["id"]}


# --- SQL state predicates (counts/filters must not cap-then-count) -----------

def _delivery_text(key: str):
    return Notification.payload["delivery"][key].as_string()


def _phone_provenance_sql(prefix: str):
    kind = func.lower(_delivery_text(f"{prefix}_client_kind"))
    client_id = func.lower(_delivery_text(f"{prefix}_client_id"))
    phone_id = or_(*[
        client_id.like(p.replace("_", r"\_") + "%", escape="\\")
        for p in _PHONE_ID_PREFIXES
    ])
    # Coalesce: ``NULL IN (...)`` is NULL, and NOT NULL would silently
    # drop legacy rows (no recorded kind) from every state count.
    return func.coalesce(or_(
        kind.in_(sorted(_PHONE_KINDS)),
        and_(kind.is_(None), or_(client_id.is_(None), phone_id)),
    ), False)


def _synced_sql():
    claimed = or_(
        _delivery_text("synced_at").is_not(None),
        and_(Notification.status == "delivered", Notification.delivered_at.is_not(None)),
    )
    return and_(claimed, _phone_provenance_sql("synced"))


def _fired_sql():
    return and_(_delivery_text("fired_at").is_not(None), _phone_provenance_sql("fired"))


def state_condition(state: str, *, now: datetime | None = None):
    """SQL predicate equivalent to ``reminder_state(row, now=now) == state``."""
    moment = now or utcnow()
    if state in {"cancelled", "dismissed", "failed"}:
        return Notification.status == state
    live = Notification.status.in_(["pending", "delivered"])
    past_grace = Notification.scheduled_for <= moment - MISSED_GRACE
    if state == "fired":
        return and_(live, _fired_sql())
    if state == "missed":
        return and_(live, not_(_fired_sql()), not_(_synced_sql()), past_grace)
    if state == "presumed_fired":
        return and_(live, not_(_fired_sql()), _synced_sql(), past_grace)
    if state == "synced_to_phone":
        return and_(live, not_(_fired_sql()), _synced_sql(), not_(past_grace))
    if state == "awaiting_phone_sync":
        return and_(live, not_(_fired_sql()), not_(_synced_sql()), not_(past_grace))
    raise ValueError(f"Unknown reminder state: {state}")


async def reminder_state_counts(
    session: AsyncSession, owner: uuid.UUID, *, now: datetime | None = None,
    commitment_id: uuid.UUID | None = None,
) -> dict[str, int]:
    """Real SQL counts per reminder state — never len() of a capped fetch."""
    moment = now or utcnow()
    base = [Notification.owner_user_id == owner,
            Notification.kind.in_(REMINDER_KINDS)]
    if commitment_id is not None:
        base.append(Notification.commitment_id == commitment_id)
    columns = [
        func.sum(case((state_condition(state, now=moment), 1), else_=0)).label(state)
        for state in REMINDER_STATES
    ]
    row = (await session.execute(select(*columns).where(*base))).one()
    return {state: int(getattr(row, state) or 0) for state in REMINDER_STATES}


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
    client_kind: str | None = None,
    fetched: bool = False, acked: bool = False, client_acked: bool = False,
    pending_count: int | None = None,
    at: datetime | None = None,
) -> None:
    """Remember when each client last fetched / acked, by provenance.

    ``acked`` is a phone ack (the only kind that may move
    ``last_phone_sync_at``); ``client_acked`` is a web/unknown ack,
    recorded distinctly so it is visible but never falsifies phone sync.
    """
    moment = at or utcnow()
    profile = await _profile(session, owner)
    registry = dict((profile.data or {}).get("notification_sync") or {})
    key = (client_id or "unknown-client")[:120]
    entry = dict(registry.get(key) or {})
    entry["client_kind"] = classify_client(client_id, client_kind)
    if fetched:
        entry["last_schedule_fetch_at"] = moment.isoformat()
        if pending_count is not None:
            entry["last_schedule_count"] = pending_count
    if acked:
        entry["last_ack_at"] = moment.isoformat()
    if client_acked:
        entry["last_client_ack_at"] = moment.isoformat()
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
         "client_kind": classify_client(key, entry.get("client_kind")),
         "is_phone": classify_client(key, entry.get("client_kind")) == "phone",
         "last_schedule_fetch_at": entry.get("last_schedule_fetch_at"),
         "last_ack_at": entry.get("last_ack_at"),
         "last_client_ack_at": entry.get("last_client_ack_at"),
         "last_seen_at": entry.get("last_seen_at")}
        for key, entry in sorted(registry.items())
    ]
    # Only a phone client's ack is a phone sync; a web ack recorded under
    # last_ack_at by older code must not keep falsifying this either.
    acks = [c["last_ack_at"] for c in clients if c["last_ack_at"] and c["is_phone"]]
    fetches = [c["last_schedule_fetch_at"] for c in clients if c["last_schedule_fetch_at"]]
    return {"clients": clients,
            "last_phone_sync_at": max(acks) if acks else None,
            "last_schedule_fetch_at": max(fetches) if fetches else None}


# --- Missed catch-up ----------------------------------------------------------

async def missed_notifications(
    session: AsyncSession, owner: uuid.UUID, *, now: datetime | None = None,
    limit: int = 50, unsurfaced_only: bool = False,
    exclude_ids: set[uuid.UUID] | None = None,
) -> list[Notification]:
    """Missed reminders, oldest first, state decided in SQL.

    ``unsurfaced_only`` anti-joins the Inbox catch-up items in the query
    itself: fetching the first ``limit`` missed and skipping the ones
    already surfaced in Python would strand every missed reminder past
    the first page forever.
    """
    moment = now or utcnow()
    statement = select(Notification).where(
        Notification.owner_user_id == owner,
        Notification.kind.in_(REMINDER_KINDS),
        state_condition("missed", now=moment),
    )
    if unsurfaced_only:
        from app.models.context import ReviewItem

        surfaced = select(ReviewItem.source_id).where(
            ReviewItem.user_id == owner,
            ReviewItem.source_type == "missed_reminder",
        )
        statement = statement.where(col(Notification.id).not_in(surfaced))
    if exclude_ids:
        statement = statement.where(col(Notification.id).not_in(exclude_ids))
    rows = list((await session.execute(
        statement.order_by(col(Notification.scheduled_for).asc(),
                           col(Notification.id).asc()).limit(limit)
    )).scalars())
    return [row for row in rows if reminder_state(row, now=moment) == "missed"]


async def sweep_missed_reminders(
    session: AsyncSession, owner: uuid.UUID, *, now: datetime | None = None,
) -> int:
    """Surface each missed reminder once as a high-priority Inbox item.

    Idempotent per notification (unique source), and a decided item is never
    resurrected. Returns how many items are newly pending.
    """

    moment = now or utcnow()
    created = 0
    # Page through ALL unsurfaced missed reminders: the anti-join is in
    # SQL, and ids skipped below (closed commitment) are excluded from
    # later pages so the loop always makes progress and terminates.
    seen: set[uuid.UUID] = set()
    while True:
        batch = await missed_notifications(
            session, owner, now=moment, unsurfaced_only=True, exclude_ids=seen,
        )
        if not batch:
            return created
        for notice in batch:
            seen.add(notice.id)
            created += await _surface_missed(session, owner, notice)


async def _surface_missed(
    session: AsyncSession, owner: uuid.UUID, notice: Notification,
) -> int:
    from app.models.context import ReviewItem
    from app.services.inbox import upsert_review_item

    existing = await session.scalar(select(ReviewItem).where(
        ReviewItem.user_id == owner, ReviewItem.source_type == "missed_reminder",
        ReviewItem.source_id == notice.id,
    ))
    if existing is not None:
        # Already surfaced (pending) or decided: never duplicate/resurrect.
        return 0
    commitment = (
        await session.get(Commitment, notice.commitment_id) if notice.commitment_id else None
    )
    if commitment is not None and commitment.status in {"completed", "cancelled"}:
        return 0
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
    session.add(item)
    await session.flush()
    return 1
