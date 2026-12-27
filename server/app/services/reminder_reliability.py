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
  ``presumed_fired`` until a client reports ``fired`` — but only for
  ``PRESUMED_FIRED_EXPIRY``: an acked phone that dies before firing would
  otherwise read presumed-fired forever (silent loss), so with no fired
  report inside the window it expires to ``missed`` and gets a catch-up.
  Missed reminders are surfaced in the brief and as a high-priority Inbox
  catch-up item.
- Acks are tracked per client (``delivery.client_acks``). The schedule
  re-offers a delivered, past-due, never-fired alert to a phone client that
  never acked it (bounded by ``REOFFER_WINDOW``), so a second phone — or a
  reinstall — late-fires it instead of the acking phone taking it to the
  grave. A fired report from any client stops re-offering (no duplicates).
- Alert routing is primary-device (c4): only the primary registered
  phone receives schedule alerts by default; a secondary phone must
  opt in per device (``alerts_opt_in``) or be made primary. Two phones
  both scheduling every alert fired 52 duplicates in the c3 scale run.
  A fired report from any phone suppresses the alert everywhere: it is
  never re-offered and leaves the schedule entirely.
- Phone provenance is device-bound: ``client_kind=phone`` alone proves
  nothing (any web session can claim it). An ack counts as phone only when
  bound to a registered ``Device`` record for the owner — strongest with
  the device's API key presented (``device_bound``), weaker when the
  claimed ``client_id`` merely matches a registered device (``registered``).
  Self-declared phone claims are recorded as ``client_ack`` and never move
  the ledger. Phones register via ``POST /notifications/clients/register``.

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
# How long an acked-but-unreported reminder may read presumed_fired. A
# phone that fired offline reports on its next reconcile; 48h covers a
# weekend away from the app, after which "presumed" is no longer honest —
# the acking phone may be lost/dead and the alert may never have fired.
PRESUMED_FIRED_EXPIRY = timedelta(hours=48)
# How long a delivered, past-due, never-fired alert is re-offered to a
# phone client that never acked it. Bounded so a phone returning after a
# month does not buzz a week of stale alerts; the missed catch-up in the
# Inbox/brief carries anything older.
REOFFER_WINDOW = timedelta(days=7)
REMINDER_KINDS = ("reminder", "commitment_due", "schoolwork_due")
_MAX_CLIENTS = 8
_MAX_EVENTS = 50
# Ack provenance: only a device-bound phone client may prove an alert is
# on the phone. A web, unidentified, or merely self-declared-phone ack is
# recorded as itself and never sets synced_to_phone / last_phone_sync_at —
# otherwise any browser ack falsifies the ledger into presumed_fired and
# the phone can never fetch the alert. ``classify_client`` below only
# classifies the *claim*; ``resolve_ack_provenance`` decides what counts.
_PHONE_KINDS = {"phone", "iphone", "ios", "android", "mobile", "device"}
_PHONE_ID_PREFIXES = ("ios-", "ios_", "iphone", "android-", "android_",
                      "phone-", "phone_", "mobile-", "mobile_")
_WEB_KINDS = {"web", "browser", "web-browser", "desktop", "macos", "windows", "linux"}
REMINDER_STATES = ("awaiting_phone_sync", "synced_to_phone", "missed",
                   "presumed_fired", "fired", "cancelled", "dismissed", "failed")
# A fired report whose claimed time diverges from server receipt by more
# than this is clock skew: recorded and flagged, never dropped.
CLOCK_SKEW_FLAG = timedelta(minutes=5)
# A fired report claiming a time more than this far in the FUTURE does
# not close the ledger (c3 disprover): fired_at=now+3d for an alert due
# in 2h read "fired" before its time and would have suppressed missed
# catch-up if the phone then died. The claim is recorded flagged
# (``fired_future_claim``) and the reminder stays open; a later honest
# report (iOS re-reports delivered alerts every reconcile) still closes
# it. Skew within the hour still closes, flagged as clock skew.
FUTURE_FIRED_LIMIT = timedelta(hours=1)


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


def effective_observed_at(
    captured_at: datetime, created_at: datetime | None,
    context_hints: dict | None = None,
) -> tuple[datetime, int | None]:
    """Date-resolution basis for a capture: (basis, skew_seconds|None).

    A future ``captured_at`` (client clock ahead, c3 gap 4) must not
    silently re-date relative obligations: "due tomorrow" captured at
    23:00 server time by a phone claiming 01:00 next day resolved two
    days out. The capture keeps its claimed time as evidence; relative
    dates resolve against server receipt instead, and the skew seconds
    travel with the obligation so the flag is visible where the date
    is. Past captured_at is ordinary offline/backfill and is untouched.
    """
    # Only the server-stamped hint counts: it is written at API receipt
    # when claimed captured_at was ahead of the server clock. Deriving
    # skew from created_at would also clamp legitimately future-dated
    # captures (imports, source sync, simulated restatements) whose
    # claimed time is their real observation basis.
    stamped = (context_hints or {}).get("clock_skew") or {}
    if isinstance(stamped, dict) and stamped.get("seconds") is not None:
        received = _parse(stamped.get("received_at")) or created_at
        if received is not None:
            return received, int(stamped["seconds"])
    return captured_at, None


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


def _record_client_ack(
    ledger: dict, moment: datetime, details: dict, *, fired: bool = False,
) -> None:
    client_id = details.get("client_id")
    if not client_id:
        return
    acks = dict(ledger.get("client_acks") or {})
    entry = dict(acks.get(str(client_id)) or {})
    entry.setdefault("acked_at", moment.isoformat())
    entry["last_acked_at"] = moment.isoformat()
    entry["client_kind"] = details.get("client_kind") or "phone"
    if details.get("provenance"):
        entry["provenance"] = details["provenance"]
    if fired:
        entry["fired_at"] = moment.isoformat()
    acks[str(client_id)] = entry
    ledger["client_acks"] = acks


def client_acks(notification: Notification) -> dict[str, dict]:
    """Per-client ack map: which installs provably hold/held this alert.

    Legacy rows predate per-client tracking; their single recorded
    ``synced_client_id`` counts as that client's ack.
    """
    ledger = delivery(notification)
    acks = {str(k): dict(v or {}) for k, v in (ledger.get("client_acks") or {}).items()}
    legacy_client = ledger.get("synced_client_id")
    if legacy_client and str(legacy_client) not in acks:
        acks[str(legacy_client)] = {
            "acked_at": ledger.get("synced_at"),
            "client_kind": ledger.get("synced_client_kind") or "phone",
            "provenance": ledger.get("synced_provenance") or "legacy",
        }
    return acks


def client_has_acked(notification: Notification, client_id: str | None) -> bool:
    return bool(client_id) and str(client_id) in client_acks(notification)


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
        if details.get("provenance"):
            ledger["synced_provenance"] = details["provenance"]
        _record_client_ack(ledger, moment, details)
    elif event in {"client_ack", "client_fired_claim"}:
        # A non-phone ack/claim: visible in the ledger as itself, but it
        # must never move synced_at/fired_at or the reminder state.
        ledger["last_client_ack"] = {
            "event": event, "at": moment.isoformat(),
            "client_id": details.get("client_id"),
            "client_kind": details.get("client_kind") or "unknown",
            "provenance": details.get("provenance"),
            "claimed_client_kind": details.get("claimed_client_kind"),
        }
    elif event == "fired":
        # First fire wins the summary fields; a second phone's duplicate
        # fire is in events/client_acks without rewriting when it fired.
        ledger.setdefault("fired_at", moment.isoformat())
        if details.get("client_id"):
            ledger.setdefault("fired_client_id", details["client_id"])
        ledger["fired_client_kind"] = details.get("client_kind") or "phone"
        if details.get("provenance"):
            ledger["fired_provenance"] = details["provenance"]
        for key in ("fired_received_at", "fired_clock_skew_seconds", "clock_skew"):
            if details.get(key) is not None:
                ledger[key] = details[key]
        # Firing implies this client held the alert: per-client ack too,
        # so re-offer never sends it back to the phone that fired it.
        _record_client_ack(ledger, moment, details, fired=True)
    elif event == "fired_after_cancel":
        # The phone fired a stale copy after the reminder was cancelled/
        # dismissed (edited, cleared, or completed while it was offline).
        # The fire was real and user-visible; record it instead of
        # 409-erasing it. State stays cancelled/dismissed.
        prior = dict(ledger.get("fired_after_cancel") or {})
        clients = list(prior.get("client_ids") or [])
        if details.get("client_id") and details["client_id"] not in clients:
            clients.append(details["client_id"])
        ledger["fired_after_cancel"] = {
            "at": moment.isoformat(),
            "client_id": details.get("client_id"),
            "client_ids": clients,
            "client_kind": details.get("client_kind") or "phone",
            "provenance": details.get("provenance"),
            "status_at_report": details.get("status_at_report"),
            "received_at": details.get("fired_received_at"),
            "clock_skew": bool(details.get("clock_skew")),
        }
        _record_client_ack(ledger, moment, details, fired=True)
    elif event == "fired_future_claim":
        # Claimed fire time implausibly far ahead of receipt: evidence
        # kept, ledger NOT closed — no fired_at, no per-client fired ack,
        # state unchanged so missed/presumed logic still applies.
        ledger["future_fired_claim"] = {
            "at": moment.isoformat(),
            "client_id": details.get("client_id"),
            "client_kind": details.get("client_kind") or "phone",
            "provenance": details.get("provenance"),
            "received_at": details.get("fired_received_at"),
            "clock_skew_seconds": details.get("fired_clock_skew_seconds"),
            "clock_skew": True,
        }
    elif event in {"rescheduled", "resync_required"}:
        # The phone holds a stale copy (or none): it must ack again before
        # anyone claims this reminder is on the phone. Per-client acks
        # reset too — every phone must re-ack the new copy.
        for key in ("synced_at", "last_synced_at", "synced_client_id",
                    "synced_client_kind", "synced_provenance", "fired_at",
                    "fired_client_id", "fired_client_kind", "fired_provenance",
                    "fired_received_at", "fired_clock_skew_seconds",
                    "clock_skew", "client_acks", "future_fired_claim"):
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
        if not synced:
            return "missed"
        # Presumed-fired expires: acked, past due, and still no fired
        # report after the window means the acking phone may have died
        # before firing. Calling it missed (catch-up + re-offer to other
        # phones) beats silent permanent loss; a late fired report from
        # the original phone still closes it as fired.
        if notification.scheduled_for + PRESUMED_FIRED_EXPIRY <= moment:
            return "missed"
        return "presumed_fired"
    return "synced_to_phone" if synced else "awaiting_phone_sync"


def missed_reason(
    notification: Notification, *, now: datetime | None = None,
) -> str | None:
    """Why a reminder reads missed: never synced, or presumed expired."""
    if reminder_state(notification, now=now) != "missed":
        return None
    return "presumed_expired" if synced_at(notification) is not None else "never_synced"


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
    reason = missed_reason(notification, now=moment)
    message = _STATE_MESSAGES.get(state, state)
    if reason == "presumed_expired":
        message = (
            "Missed reminder: it was synced to a phone, but no fired report "
            f"arrived within {int(PRESUMED_FIRED_EXPIRY.total_seconds() // 3600)}h "
            "of its time, so it may never have fired."
        )
    return {
        "id": str(notification.id),
        "commitment_id": str(notification.commitment_id) if notification.commitment_id else None,
        "kind": notification.kind,
        "title": notification.title,
        "status": notification.status,
        "state": state,
        "missed_reason": reason,
        "message": message,
        "scheduled_for": _iso(notification.scheduled_for),
        "original_scheduled_for": ledger.get("original_scheduled_for"),
        "created_at": _iso(notification.created_at),
        "synced_at": _iso(synced_at(notification)),
        "synced_client_id": ledger.get("synced_client_id"),
        "synced_client_kind": ledger.get("synced_client_kind"),
        "synced_provenance": ledger.get("synced_provenance"),
        "client_acks": client_acks(notification),
        "last_client_ack": ledger.get("last_client_ack"),
        "fired_at": _iso(fired_at(notification)),
        "future_fired_claim": ledger.get("future_fired_claim"),
        "fired_after_cancel": ledger.get("fired_after_cancel"),
        "snooze_of": ledger.get("snooze_of"),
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
    # Presumed-fired expiry, mirrored from reminder_state: acked + past
    # due + no fired report for PRESUMED_FIRED_EXPIRY reads missed.
    presumed_expired = Notification.scheduled_for <= moment - PRESUMED_FIRED_EXPIRY
    if state == "fired":
        return and_(live, _fired_sql())
    if state == "missed":
        return and_(live, not_(_fired_sql()), past_grace,
                    or_(not_(_synced_sql()), presumed_expired))
    if state == "presumed_fired":
        return and_(live, not_(_fired_sql()), _synced_sql(), past_grace,
                    not_(presumed_expired))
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
    provenance: str | None = None,
    at: datetime | None = None,
) -> None:
    """Remember when each client last fetched / acked, by provenance.

    ``acked`` is a device-bound phone ack (the only kind that may move
    ``last_phone_sync_at``); ``client_acked`` is a web/unknown/self-declared
    ack, recorded distinctly so it is visible but never falsifies phone
    sync. Callers pass the *resolved* kind/provenance (see
    ``resolve_ack_provenance``), not the client's claim.

    Registry eviction never drops an install that has acked: fetch-only
    churn (reinstalls that never ack) used to evict the one acking phone,
    rewriting ``last_phone_sync_at`` to None while reminders still read
    synced_to_phone. ``last_phone_sync_at`` is also persisted outside the
    evictable registry as a belt-and-braces record.
    """
    moment = at or utcnow()
    profile = await _profile(session, owner)
    registry = dict((profile.data or {}).get("notification_sync") or {})
    key = (client_id or "unknown-client")[:120]
    entry = dict(registry.get(key) or {})
    entry["client_kind"] = classify_client(client_id, client_kind)
    if provenance:
        entry["provenance"] = provenance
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
        # Pin every install that ever acked as a phone; evict only
        # fetch/claim-only entries, oldest first. If pinned installs alone
        # exceed the cap the registry grows past it — real acking phones
        # are few, and forgetting one rewrites sync history.
        evictable = sorted(
            (k for k in registry if not registry[k].get("last_ack_at")),
            key=lambda k: registry[k].get("last_seen_at") or "",
        )
        for stale in evictable[: len(registry) - _MAX_CLIENTS]:
            registry.pop(stale, None)
    data = {**(profile.data or {}), "notification_sync": registry}
    if acked:
        meta = dict(data.get("notification_sync_meta") or {})
        if moment.isoformat() >= str(meta.get("last_phone_sync_at") or ""):
            meta["last_phone_sync_at"] = moment.isoformat()
            meta["last_phone_client_id"] = key
            meta["last_phone_provenance"] = provenance
        data["notification_sync_meta"] = meta
    profile.data = data
    profile.updated_at = moment
    session.add(profile)


async def client_sync_state(session: AsyncSession, owner: uuid.UUID) -> dict:
    profile = await session.scalar(
        select(PlanningProfile).where(PlanningProfile.owner_user_id == owner)
    )
    registry = dict((profile.data or {}).get("notification_sync") or {}) if profile else {}
    meta = dict((profile.data or {}).get("notification_sync_meta") or {}) if profile else {}
    clients = [
        {"client_id": key,
         "client_kind": classify_client(key, entry.get("client_kind")),
         "is_phone": classify_client(key, entry.get("client_kind")) == "phone",
         "provenance": entry.get("provenance"),
         "last_schedule_fetch_at": entry.get("last_schedule_fetch_at"),
         "last_ack_at": entry.get("last_ack_at"),
         "last_client_ack_at": entry.get("last_client_ack_at"),
         "last_seen_at": entry.get("last_seen_at")}
        for key, entry in sorted(registry.items())
    ]
    # Only a phone client's ack is a phone sync; a web ack recorded under
    # last_ack_at by older code must not keep falsifying this either. The
    # persisted meta record survives registry eviction/churn.
    acks = [c["last_ack_at"] for c in clients if c["last_ack_at"] and c["is_phone"]]
    if meta.get("last_phone_sync_at"):
        acks.append(str(meta["last_phone_sync_at"]))
    fetches = [c["last_schedule_fetch_at"] for c in clients if c["last_schedule_fetch_at"]]
    alert_devices = await alert_device_state(session, owner)
    return {"clients": clients,
            "last_phone_sync_at": max(acks) if acks else None,
            "last_phone_client_id": meta.get("last_phone_client_id"),
            "last_schedule_fetch_at": max(fetches) if fetches else None,
            **alert_devices}


# --- Device-bound provenance --------------------------------------------------

# Device.device_type values that can hold a phone alert. ``None``/empty is
# a legacy registration that never said; a device-bound key still proves
# which registered device acked, so it counts — an explicit web/desktop
# type does not.
_PHONE_DEVICE_TYPES = _PHONE_KINDS | {"", "smartphone", "cellphone"}


def _device_is_phone_capable(device_type: str | None) -> bool:
    return (device_type or "").strip().casefold() in _PHONE_DEVICE_TYPES


async def resolve_ack_provenance(
    session: AsyncSession, owner: uuid.UUID, *,
    client_id: str | None, client_kind: str | None = None,
    device_api_key: str | None = None,
) -> dict:
    """Decide what an ack/fired claim actually proves.

    Returns ``kind`` (phone/web/unknown — what may move the ledger),
    ``provenance`` (device_bound / registered / self_declared / web /
    unknown / invalid_device_key), the effective ``client_id`` (the
    registered device id when bound), and the raw claim for the ledger.

    ``client_kind=phone`` alone is insufficient: any authenticated web
    session can claim it, and did (c2 spoof). Phone credit requires a
    registered ``Device`` record for this owner — presented API key
    (``device_bound``, the key only that install holds) or, weaker, a
    claimed ``client_id`` matching a registered phone device
    (``registered``; anyone who learns the id could claim it, so it is
    recorded distinctly). Registration itself is an authenticated-owner
    act (``POST /notifications/clients/register``), so the trust boundary
    is explicit device enrollment, not a self-declared string.
    """
    from app.core.security import hash_api_key
    from app.models.auth import Device

    claimed_kind = classify_client(client_id, client_kind)
    result = {
        "kind": "unknown",
        "provenance": "unknown",
        "client_id": client_id,
        "claimed_client_id": client_id,
        "claimed_client_kind": claimed_kind,
        "device_id": None,
    }
    if device_api_key:
        device = await session.scalar(select(Device).where(
            Device.api_key_hash == hash_api_key(device_api_key),
        ))
        if device is None or not device.is_active or device.user_id != owner:
            # A presented-but-wrong key proves nothing by itself (it may
            # be a stale collector key the client sends on every request).
            # Fall through to the registered-id check — that tier is
            # available without any key, so this weakens nothing — but
            # never credit the self-declared claim on the key's behalf.
            result["invalid_device_key"] = True
            device = None
        if device is not None:
            result["device_id"] = device.id
            result["client_id"] = device.id
            result["provenance"] = "device_bound"
            result["kind"] = "phone" if _device_is_phone_capable(device.device_type) else "web"
            return result
    if claimed_kind == "web":
        result.update(kind="web", provenance="web")
        return result
    if client_id:
        device = await session.get(Device, str(client_id)[:120])
        if (
            device is not None and device.is_active and device.user_id == owner
            and _device_is_phone_capable(device.device_type)
        ):
            result.update(kind="phone", provenance="registered",
                          device_id=device.id, client_id=device.id)
            return result
    if claimed_kind == "phone":
        # Self-declared phone with no registered device behind it: the
        # c2 spoof shape. Recorded as a claim, credited as nothing.
        result["provenance"] = "self_declared"
    return result


async def register_notification_client(
    session: AsyncSession, owner: uuid.UUID, *,
    client_id: str, client_kind: str | None = None, name: str | None = None,
    rotate_key: bool = False, make_primary: bool = False,
    alerts_opt_in: bool | None = None,
    push_token: str | None = None, push_environment: str | None = None,
    push_bundle_id: str | None = None,
) -> dict:
    """Bind a phone install id to a registered Device record for the owner.

    Idempotent for the same owner: re-registering returns the existing
    record without a key (the install already holds it); ``rotate_key``
    mints a fresh key and invalidates the old one. A client_id registered
    to someone else is a conflict, never silently adopted.

    Primary election (c4): the first phone to register while no primary
    exists becomes primary; later phones are secondary and receive no
    schedule alerts until they opt in (``alerts_opt_in``) or explicitly
    claim primary (``make_primary`` — the reinstall / new-phone path,
    a user-visible act, never a silent steal). The response always
    names the primary so a suppressed phone can say where alerts go.
    """
    import secrets

    from app.core.security import hash_api_key
    from app.models.auth import Device

    device_id = str(client_id).strip()[:120]
    if not device_id:
        raise ValueError("client_id is required")
    kind = classify_client(device_id, client_kind)
    device_type = "phone" if kind == "phone" else kind
    existing = await session.get(Device, device_id)
    created = existing is None
    if existing is not None and existing.user_id != owner:
        raise ValueError("client_id is already registered to another account")
    api_key = None
    if existing is None:
        api_key = secrets.token_urlsafe(32)
        device = Device(
            id=device_id, user_id=owner, name=(name or "Phone")[:200],
            device_type=device_type, api_key_hash=hash_api_key(api_key),
        )
        session.add(device)
        await session.flush()
    else:
        device = existing
        if rotate_key or not device.is_active:
            api_key = secrets.token_urlsafe(32)
            device.api_key_hash = hash_api_key(api_key)
            device.is_active = True
        if name:
            device.name = name[:200]
        device.device_type = device.device_type or device_type
    if alerts_opt_in is not None:
        device.alerts_opt_in = alerts_opt_in
    # APNs token (CH2): validated, stored, never echoed. Empty string
    # clears (sign-out / push revoked); omitted leaves it untouched so
    # older clients re-registering cannot wipe a fresh token.
    if push_token is not None or push_environment is not None \
            or push_bundle_id is not None:
        from app.services.apns import (
            normalize_push_environment,
            validate_push_token,
        )

        token = validate_push_token(push_token)
        if token is not None:
            device.push_token = token or None
        environment = normalize_push_environment(push_environment)
        if environment is not None:
            device.push_environment = environment
        if push_bundle_id is not None:
            device.push_bundle_id = push_bundle_id.strip()[:200] or None
        device.push_updated_at = utcnow()
    device.updated_at = utcnow()
    session.add(device)
    await session.flush()
    if _device_is_phone_capable(device.device_type):
        primary = await primary_alert_device(session, owner)
        if make_primary or primary is None:
            await _set_primary_alert_device(session, owner, device)
    state = await alert_device_state(session, owner)
    return {"client_id": device.id, "device_type": device.device_type,
            "registered": True, "created": created, "api_key": api_key,
            "is_primary_alert_device": bool(device.is_primary_alert_device),
            "alerts_opt_in": bool(device.alerts_opt_in),
            "alerts_enabled": bool(device.is_primary_alert_device
                                   or device.alerts_opt_in),
            # Presence only: the token itself is never returned.
            "push_registered": bool(device.push_token),
            "primary_alert_device": state["primary_alert_device"]}


# --- Primary alert device -----------------------------------------------------

async def primary_alert_device(session: AsyncSession, owner: uuid.UUID):
    """The owner's primary alert phone, or None if none elected yet."""
    from app.models.auth import Device

    return await session.scalar(select(Device).where(
        Device.user_id == owner,
        Device.is_primary_alert_device.is_(True),
        Device.is_active.is_(True),
    ))


async def _set_primary_alert_device(session: AsyncSession, owner: uuid.UUID, device) -> None:
    """Make ``device`` the sole primary; demote any previous primary.

    Demote-then-promote with a flush between keeps the partial unique
    index satisfied at every statement, not just at commit.
    """
    from app.models.auth import Device

    others = list((await session.execute(select(Device).where(
        Device.user_id == owner,
        Device.is_primary_alert_device.is_(True),
        Device.id != device.id,
    ))).scalars())
    for other in others:
        other.is_primary_alert_device = False
        other.updated_at = utcnow()
        session.add(other)
    if others:
        await session.flush()
    if not device.is_primary_alert_device:
        device.is_primary_alert_device = True
        device.updated_at = utcnow()
        session.add(device)
        await session.flush()


async def set_alert_device_preferences(
    session: AsyncSession, owner: uuid.UUID, client_id: str, *,
    make_primary: bool = False, alerts_opt_in: bool | None = None,
) -> dict | None:
    """Explicit per-device alert routing change; None if not owned."""
    from app.models.auth import Device

    device = await session.get(Device, str(client_id)[:120])
    if device is None or device.user_id != owner or not device.is_active:
        return None
    if alerts_opt_in is not None:
        device.alerts_opt_in = alerts_opt_in
        device.updated_at = utcnow()
        session.add(device)
        await session.flush()
    if make_primary:
        if not _device_is_phone_capable(device.device_type):
            raise ValueError("Only a phone device can be the primary alert device")
        await _set_primary_alert_device(session, owner, device)
    state = await alert_device_state(session, owner)
    return {"client_id": device.id,
            "is_primary_alert_device": bool(device.is_primary_alert_device),
            "alerts_opt_in": bool(device.alerts_opt_in),
            "alerts_enabled": bool(device.is_primary_alert_device
                                   or device.alerts_opt_in),
            "primary_alert_device": state["primary_alert_device"]}


async def alert_device_state(session: AsyncSession, owner: uuid.UUID) -> dict:
    """Primary/opted-in alert phones, for brief + ledger visibility."""
    from app.models.auth import Device

    rows = list((await session.execute(select(Device).where(
        Device.user_id == owner, Device.is_active.is_(True),
    ).order_by(col(Device.created_at).asc(), col(Device.id).asc()))).scalars())
    phones = [d for d in rows if _device_is_phone_capable(d.device_type)
              and (d.is_primary_alert_device or d.alerts_opt_in)]
    primary = next((d for d in rows if d.is_primary_alert_device), None)
    return {
        "primary_alert_device": (
            {"client_id": primary.id, "name": primary.name}
            if primary is not None else None),
        "alert_devices": [
            {"client_id": d.id, "name": d.name,
             "is_primary_alert_device": bool(d.is_primary_alert_device),
             "alerts_opt_in": bool(d.alerts_opt_in)}
            for d in phones
        ],
    }


async def schedule_alert_eligibility(
    session: AsyncSession, owner: uuid.UUID, device_id: str | None,
    claimed_client_id: str | None = None,
) -> dict:
    """Whether this schedule fetch may receive alerts, and why not.

    No primary elected yet = legacy behaviour (everyone eligible) so an
    existing single phone is never cut off by the upgrade; registration
    elects a primary from then on. Once a primary exists, only it and
    opted-in secondaries receive alerts — an unregistered or secondary
    fetch gets an empty schedule plus the primary's identity, never a
    silent duplicate queue.
    """
    primary = await primary_alert_device(session, owner)
    if primary is None:
        return {"eligible": True, "reason": "no_primary_elected",
                "primary_alert_device": None}
    if not device_id and not claimed_client_id:
        # No identity claimed at all: legacy/debug fetch, not a phone
        # install. Routing governs identified installs; a bare fetch
        # cannot ack as a phone, so it cannot falsify sync either.
        return {"eligible": True, "reason": "no_client_identity",
                "primary_alert_device": {"client_id": primary.id,
                                         "name": primary.name}}
    primary_info = {"client_id": primary.id, "name": primary.name}
    if device_id and str(device_id) == primary.id:
        return {"eligible": True, "reason": "primary",
                "primary_alert_device": primary_info}
    if device_id:
        from app.models.auth import Device

        device = await session.get(Device, str(device_id)[:120])
        if (device is not None and device.user_id == owner
                and device.is_active and device.alerts_opt_in
                and _device_is_phone_capable(device.device_type)):
            return {"eligible": True, "reason": "secondary_opted_in",
                    "primary_alert_device": primary_info}
    return {"eligible": False, "reason": "secondary_not_opted_in",
            "primary_alert_device": primary_info}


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
    reason = missed_reason(notice)
    why = (
        "it was synced to a phone but no fired report arrived, so it may "
        "never have fired"
        if reason == "presumed_expired"
        else "your phone never synced it, so it did not fire"
    )
    item = await upsert_review_item(
        session, user_id=owner, kind="missed_reminder", source_type="missed_reminder",
        source_id=notice.id, title=f"Missed reminder: {notice.title}",
        summary=(
            f"Missed reminder: {notice.title} was due to remind you at "
            f"{notice.scheduled_for.isoformat()}Z, but {why}.{due} "
            # Surface the coupling instead of hiding it: acknowledging
            # this catch-up keeps the late phone alert; only the explicit
            # dismiss choice cancels the reminder itself.
            "\"Got it\" keeps the late alert — your phone will still fire it "
            "when it next syncs. \"Dismiss reminder too\" cancels that late "
            "alert as well."
        ),
        payload={"notification_id": str(notice.id),
                 "commitment_id": str(notice.commitment_id) if notice.commitment_id else None,
                 "scheduled_for": notice.scheduled_for.isoformat(),
                 "missed_reason": reason,
                 "accept_keeps_late_alert": True,
                 "dismiss_also_dismisses_reminder": True},
        consequential=True, priority="high",
        choices=[{"id": "accept", "label": "Got it (keep late phone alert)"},
                 {"id": "dismiss", "label": "Dismiss reminder too"}],
    )
    session.add(item)
    await session.flush()
    return 1
