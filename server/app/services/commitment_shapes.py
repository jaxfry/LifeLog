"""Typed commitment shapes beyond due-date obligations (any-life P0-3).

Shapes ride the existing commitment spine (``Commitment.data["shape"]``)
so reminders, brief, forget, export and visibility keep working. The
spine columns keep their meaning: ``due_at`` is the hard end (window
close / owed-to-me chase date), ``not_before`` the window open.

- ``interval``: every ~N minutes, state = time since last done. An
  observed rhythm, never a prescription: state is labelled inferred
  when the interval came from observation, and unknown last-done stays
  unknown instead of inventing a schedule.
- ``window``: sometime between open and close ("while awake this week").
- ``threshold``: act when a metric crosses a value ("service in ~800km",
  "refill < 7 days left"). No reminder instant is invented before the
  crossing is observed.
- ``owed_to_me``: sent -> due -> late -> chased -> paid, mirroring
  preparation != delivery (sent != paid).
- ``due``: the classic obligation (default; absence of shape means due).

Typed time semantics (``data["time_semantics"]``): ``instant``,
``wall_clock_in_place``, ``wall_clock_follows_me``, ``date_only``,
``interval``. Derived from shape/due fields when not stated.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

SHAPE_TYPES = {"due", "interval", "window", "threshold", "owed_to_me"}
TIME_SEMANTICS = {
    "instant", "wall_clock_in_place", "wall_clock_follows_me",
    "date_only", "interval",
}
OWED_STATES = {"sent", "due", "late", "chased", "paid"}


def _parse_dt(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def validate_shape(raw: object) -> dict[str, Any]:
    """Normalize a shape payload or raise ValueError with the reason."""
    if not isinstance(raw, dict):
        raise ValueError("shape must be an object")
    kind = str(raw.get("type") or "due")
    if kind not in SHAPE_TYPES:
        raise ValueError(f"unknown commitment shape: {kind}")
    shape: dict[str, Any] = {"type": kind}
    if raw.get("inferred") is not None:
        shape["inferred"] = bool(raw["inferred"])
    if raw.get("evidence"):
        shape["evidence"] = str(raw["evidence"])[:500]

    if kind == "interval":
        every = _number(raw.get("every_minutes"))
        # Up to ~20 years: annual/decadal rhythms (passport, reunion,
        # licence) are interval commitments too, not due-date one-offs
        # re-invented every cycle. Slow cadences get phase-shaped
        # salience and a scaled lead window (app.services.cadence).
        if every is None or not 1 <= every <= 60 * 24 * 365 * 20:
            raise ValueError("interval shape needs every_minutes (1..10512000)")
        shape["every_minutes"] = int(every)
        tolerance = _number(raw.get("tolerance_minutes"))
        # Default tolerance scales and caps: a sixth of a decade is
        # not a "due window", and a 30-day tolerance would swallow an
        # annual item's whole approaching phase into "due".
        if tolerance is not None and tolerance >= 0:
            shape["tolerance_minutes"] = int(tolerance)
        elif every >= 90 * 1440:  # slow cadence
            shape["tolerance_minutes"] = min(
                60 * 24 * 30, max(1440, int(every * 0.02)))
        else:
            shape["tolerance_minutes"] = max(5, int(every) // 6)
        for key in ("last_done_at",):
            parsed = _parse_dt(raw.get(key))
            if raw.get(key) is not None and parsed is None:
                raise ValueError(f"interval {key} must be an ISO datetime")
            shape[key] = parsed.isoformat() if parsed else None
        occurrences = raw.get("occurrences")
        if occurrences is not None:
            if not isinstance(occurrences, list) or len(occurrences) > 100:
                raise ValueError("interval occurrences must be a list of <=100 dates")
            parsed_occurrences = []
            for item in occurrences:
                parsed_item = _parse_dt(item)
                if parsed_item is None:
                    raise ValueError("interval occurrences must be ISO datetimes")
                parsed_occurrences.append(parsed_item.isoformat())
            shape["occurrences"] = sorted(set(parsed_occurrences))
    elif kind == "window":
        for key in ("window_start", "window_end"):
            parsed = _parse_dt(raw.get(key))
            if raw.get(key) is not None and parsed is None:
                raise ValueError(f"window {key} must be an ISO datetime")
            shape[key] = parsed.isoformat() if parsed else None
        if shape["window_start"] and shape["window_end"] and (
            shape["window_end"] <= shape["window_start"]
        ):
            raise ValueError("window_end must be after window_start")
        if not shape["window_start"] and not shape["window_end"]:
            raise ValueError("window shape needs window_start and/or window_end")
    elif kind == "threshold":
        metric = str(raw.get("metric") or "").strip()
        if not metric:
            raise ValueError("threshold shape needs a metric name")
        shape["metric"] = metric[:120]
        comparator = str(raw.get("comparator") or "gte")
        if comparator not in {"gte", "lte"}:
            raise ValueError("threshold comparator must be gte or lte")
        shape["comparator"] = comparator
        threshold = _number(raw.get("threshold_value"))
        if threshold is None:
            raise ValueError("threshold shape needs threshold_value")
        shape["threshold_value"] = threshold
        current = _number(raw.get("current_value"))
        shape["current_value"] = current
        warn = _number(raw.get("warn_within"))
        shape["warn_within"] = warn if warn is not None and warn >= 0 else None
        shape["unit"] = str(raw.get("unit") or "")[:40] or None
        crossed = _parse_dt(raw.get("crossed_at"))
        if raw.get("crossed_at") is not None and crossed is None:
            raise ValueError("threshold crossed_at must be an ISO datetime")
        shape["crossed_at"] = crossed.isoformat() if crossed else None
    elif kind == "owed_to_me":
        counterparty = str(raw.get("counterparty") or "").strip()
        if not counterparty:
            raise ValueError("owed_to_me shape needs a counterparty")
        shape["counterparty"] = counterparty[:200]
        amount = _number(raw.get("amount"))
        if amount is not None and amount < 0:
            raise ValueError("owed_to_me amount must not be negative")
        shape["amount"] = amount
        shape["currency"] = str(raw.get("currency") or "")[:8].upper() or None
        state = str(raw.get("state") or "sent")
        if state not in OWED_STATES:
            raise ValueError(f"owed_to_me state must be one of {sorted(OWED_STATES)}")
        shape["state"] = state
        for key in ("sent_at", "due_at", "last_chased_at", "paid_at"):
            parsed = _parse_dt(raw.get(key))
            if raw.get(key) is not None and parsed is None:
                raise ValueError(f"owed_to_me {key} must be an ISO datetime")
            shape[key] = parsed.isoformat() if parsed else None
        chase_count = raw.get("chase_count")
        shape["chase_count"] = (
            int(chase_count)
            if isinstance(chase_count, int) and not isinstance(chase_count, bool)
            and chase_count >= 0 else 0
        )
    return shape


def shape_of(data: dict | None) -> dict[str, Any] | None:
    raw = (data or {}).get("shape")
    if not isinstance(raw, dict) or raw.get("type") not in SHAPE_TYPES:
        return None
    return raw


def validate_time_semantics(value: object) -> str:
    semantics = str(value or "")
    if semantics not in TIME_SEMANTICS:
        raise ValueError(f"time_semantics must be one of {sorted(TIME_SEMANTICS)}")
    return semantics


def time_semantics_of(data: dict | None, due_at: datetime | None) -> str:
    stated = (data or {}).get("time_semantics")
    if stated in TIME_SEMANTICS:
        return str(stated)
    shape = shape_of(data)
    if shape and shape["type"] == "interval":
        return "interval"
    if (data or {}).get("due_date") and due_at is None:
        return "date_only"
    if (data or {}).get("deadline_timezone"):
        return "wall_clock_in_place"
    return "instant"


def threshold_crossed(shape: dict) -> bool | None:
    current, threshold = shape.get("current_value"), shape.get("threshold_value")
    if current is None or threshold is None:
        return None
    if shape.get("comparator") == "lte":
        return float(current) <= float(threshold)
    return float(current) >= float(threshold)


def shape_state(
    data: dict | None,
    *,
    due_at: datetime | None,
    not_before: datetime | None,
    now: datetime,
) -> dict[str, Any] | None:
    """Derived state for a shaped commitment; None for plain due shape.

    States: unknown / upcoming / open / due_soon / due / overdue / late /
    awaiting / settled / closing. Facts carry the numbers; nothing here
    invents a time or value that was not observed/stated.
    """
    shape = shape_of(data)
    if shape is None or shape["type"] == "due":
        return None
    kind = shape["type"]
    state: dict[str, Any] = {
        "shape": kind,
        "inferred": bool(shape.get("inferred")),
        "time_semantics": time_semantics_of(data, due_at),
    }
    if kind == "interval":
        every = int(shape["every_minutes"])
        tolerance = int(shape.get("tolerance_minutes") or 0)
        last_done = _parse_dt(shape.get("last_done_at"))
        state.update({"every_minutes": every, "tolerance_minutes": tolerance})
        if last_done is None:
            state.update({"state": "unknown", "next_due_at": None,
                          "minutes_since_last": None})
            return state
        next_due = last_done + timedelta(minutes=every)
        elapsed = int((now - last_done).total_seconds() // 60)
        from app.services.cadence import cadence_info, is_slow, lead_days

        period_days = every / 1440.0
        # Slow cadences surface inside a period-scaled lead window
        # (annual ~29d, decadal capped 180d), not a quarter of the
        # period — a quarter of a decade of "due soon" is just noise.
        soon_minutes = (
            int(lead_days(period_days) * 1440)
            if is_slow(period_days)
            else max(tolerance, every // 4)
        )
        if now > next_due + timedelta(minutes=tolerance):
            label = "overdue"
        elif now >= next_due - timedelta(minutes=tolerance):
            label = "due"
        elif now >= next_due - timedelta(minutes=soon_minutes):
            label = "due_soon"
        else:
            label = "upcoming"
        occurrences = [
            parsed for item in (shape.get("occurrences") or [])
            if (parsed := _parse_dt(item)) is not None
        ]
        state.update({
            "state": label,
            "last_done_at": last_done.isoformat(),
            "minutes_since_last": elapsed,
            "next_due_at": next_due.isoformat(),
        })
        info = cadence_info(
            period_days=period_days, last_done=last_done, now=now,
            occurrence_count=len(occurrences) or None,
        )
        if info is not None:
            state["cadence"] = info
            if len(occurrences) >= 3:
                from app.services.cadence import infer_cadence

                inferred = infer_cadence([item.date() for item in occurrences])
                if inferred is not None:
                    state["cadence"]["inferred"] = inferred.as_dict()
        return state
    if kind == "window":
        start = _parse_dt(shape.get("window_start")) or not_before
        end = _parse_dt(shape.get("window_end")) or due_at
        if end is not None and now > end:
            label = "overdue"
        elif start is not None and now < start:
            label = "upcoming"
        elif end is not None and end - now <= timedelta(hours=24):
            label = "closing"
        else:
            label = "open"
        state.update({
            "state": label,
            "window_start": start.isoformat() if start else None,
            "window_end": end.isoformat() if end else None,
        })
        return state
    if kind == "threshold":
        crossed = threshold_crossed(shape)
        current, threshold = shape.get("current_value"), shape.get("threshold_value")
        warn = shape.get("warn_within")
        if crossed is None:
            label = "unknown"
        elif crossed:
            label = "due"
        elif warn is not None and abs(float(threshold) - float(current)) <= float(warn):
            label = "due_soon"
        else:
            label = "upcoming"
        state.update({
            "state": label,
            "metric": shape.get("metric"),
            "comparator": shape.get("comparator"),
            "threshold_value": threshold,
            "current_value": current,
            "unit": shape.get("unit"),
            "crossed_at": shape.get("crossed_at"),
        })
        return state
    # owed_to_me
    owed_due = _parse_dt(shape.get("due_at")) or due_at
    stored = str(shape.get("state") or "sent")
    if stored == "paid":
        label = "settled"
    elif owed_due is not None and now > owed_due:
        label = "late"
    elif owed_due is not None and owed_due - now <= timedelta(days=3):
        label = "due_soon"
    else:
        label = "awaiting"
    state.update({
        "state": label,
        "stored_state": stored,
        "counterparty": shape.get("counterparty"),
        "amount": shape.get("amount"),
        "currency": shape.get("currency"),
        "sent_at": shape.get("sent_at"),
        "due_at": owed_due.isoformat() if owed_due else None,
        "days_late": (
            max(0, (now - owed_due).days) if label == "late" and owed_due else 0
        ),
        "chase_count": int(shape.get("chase_count") or 0),
        "last_chased_at": shape.get("last_chased_at"),
    })
    return state


def shape_reminder_instant(
    data: dict | None,
    *,
    due_at: datetime | None,
    not_before: datetime | None,
) -> datetime | None:
    """Reminder instant implied by the shape alone, or None to fall through.

    Returns the sentinel-free contract: ``(handled, instant)`` via
    :func:`shape_reminder` below; this helper is the instant part.
    """
    handled, instant = shape_reminder(data, due_at=due_at, not_before=not_before)
    return instant if handled else None


def shape_reminder(
    data: dict | None,
    *,
    due_at: datetime | None,
    not_before: datetime | None,
) -> tuple[bool, datetime | None]:
    """(handled, instant): handled shapes never fall into due-date logic.

    Interval with no last-done and threshold not yet crossed are handled
    with instant None: no reminder is invented from missing evidence.
    Owed-to-me falls through (chase on the due date like a deadline).
    """
    shape = shape_of(data)
    if shape is None:
        return False, None
    kind = shape["type"]
    if kind == "interval":
        last_done = _parse_dt(shape.get("last_done_at"))
        if last_done is None:
            return True, None
        lead = (data or {}).get("reminder_lead_minutes")
        instant = last_done + timedelta(minutes=int(shape["every_minutes"]))
        if isinstance(lead, int) and lead > 0:
            instant -= timedelta(minutes=lead)
        else:
            # Slow cadences buzz ahead of the date (annual ~15d,
            # decadal capped 60d): reminding on expiry day is a
            # notification that it is already too late. An explicit
            # lead above always wins.
            from app.services.cadence import is_slow, reminder_lead_days

            period_days = int(shape["every_minutes"]) / 1440.0
            if is_slow(period_days):
                instant -= timedelta(days=reminder_lead_days(period_days))
        return True, instant
    if kind == "window":
        start = _parse_dt(shape.get("window_start")) or not_before
        return True, start
    if kind == "threshold":
        if threshold_crossed(shape):
            return True, _parse_dt(shape.get("crossed_at"))
        return True, None
    return False, None


def apply_progress(data: dict, observed_at: datetime) -> dict:
    """Fold a progress observation into shape state (interval reset)."""
    shape = shape_of(data)
    if shape is None:
        return data
    updated = dict(shape)
    if shape["type"] == "interval":
        last_done = _parse_dt(shape.get("last_done_at"))
        if last_done is None or observed_at > last_done:
            updated["last_done_at"] = observed_at.isoformat()
        # Occurrence history is the evidence cadence inference reads;
        # keep it bounded and deduplicated.
        occurrences = [
            item for item in (shape.get("occurrences") or [])
            if _parse_dt(item) is not None
        ]
        stamp = observed_at.isoformat()
        if stamp not in occurrences:
            occurrences.append(stamp)
        updated["occurrences"] = sorted(set(occurrences))[-100:]
    return {**data, "shape": updated}


def normalize_shape_columns(
    shape: dict, *, due_at: datetime | None, not_before: datetime | None,
    now: datetime,
) -> tuple[datetime | None, datetime | None, dict]:
    """Map shape fields onto spine columns at create/update time.

    Window close and owed-to-me due date become ``due_at`` (so brief /
    workload / escalation see the hard end); window open becomes
    ``not_before``. A threshold already crossed at write time is stamped
    with the observation instant so its reminder can exist honestly.
    """
    updated = dict(shape)
    if shape["type"] == "window":
        end = _parse_dt(shape.get("window_end"))
        start = _parse_dt(shape.get("window_start"))
        if end is not None:
            due_at = end
        if start is not None:
            not_before = start
    elif shape["type"] == "owed_to_me":
        owed_due = _parse_dt(shape.get("due_at"))
        if owed_due is not None:
            due_at = owed_due
        elif due_at is not None:
            updated["due_at"] = due_at.isoformat()
    elif shape["type"] == "threshold":
        if threshold_crossed(shape) and not shape.get("crossed_at"):
            updated["crossed_at"] = now.isoformat()
        elif not threshold_crossed(shape):
            updated["crossed_at"] = None
    return due_at, not_before, updated


__all__ = [
    "OWED_STATES",
    "SHAPE_TYPES",
    "TIME_SEMANTICS",
    "apply_progress",
    "normalize_shape_columns",
    "shape_of",
    "shape_reminder",
    "shape_reminder_instant",
    "shape_state",
    "threshold_crossed",
    "time_semantics_of",
    "validate_shape",
    "validate_time_semantics",
]
