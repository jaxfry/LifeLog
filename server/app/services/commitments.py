import re
import uuid
from bisect import insort
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Select, and_, or_, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import col, select

from app.core.config import settings
from app.models.files import Commitment, Notification, PlanBlock
from app.models.planning import PlanningProfile


def record_outcome(commitment: Commitment, state: str, at: datetime, *, verified: bool = False) -> None:
    """Separate preparation, delivery reports, and independently verified fulfillment."""
    if state not in {"finished", "submitted", "delivered", "paid", "fulfilled"}:
        raise ValueError("Unknown commitment outcome")
    from app.services.commitment_shapes import shape_of

    shape = shape_of(commitment.data)
    if shape and shape["type"] == "owed_to_me" and state == "paid":
        receipt = {"state": state, "observed_at": at.isoformat(),
                   "verified": verified,
                   "reported_by": "source" if verified else "user"}
        commitment.data = {
            **commitment.data,
            "shape": {**shape, "state": "paid", "paid_at": at.isoformat()},
            "work_state": "finished", "fulfillment_pending": False,
            "completion_verification": receipt,
            "completion_history": [
                *(commitment.data.get("completion_history") or []), receipt],
        }
        commitment.status = "completed"
        commitment.completed_at = at
        commitment.updated_at = datetime.now(UTC).replace(tzinfo=None)
        return
    action = (commitment.data or {}).get("fulfillment_action")
    delivered_states = {"submit": "submitted", "send": "delivered", "deliver": "delivered", "pay": "paid"}
    if action and state not in {"finished", "fulfilled", delivered_states.get(action)}:
        raise ValueError("This outcome does not fulfill the required action")
    receipt = {"state": state, "observed_at": at.isoformat(), "verified": verified,
               "reported_by": "source" if verified else "user"}
    waiting = state == "finished" and bool(action)
    commitment.data = {**commitment.data, "work_state": "prepared" if waiting else "finished",
                       "fulfillment_pending": waiting, "completion_verification": receipt,
                       "completion_history": [*(commitment.data.get("completion_history") or []), receipt]}
    commitment.status = "in_progress" if waiting else "completed"
    commitment.completed_at = None if waiting else at
    commitment.updated_at = datetime.now(UTC).replace(tzinfo=None)


_WORD_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "ten": 10, "fourteen": 14, "fifteen": 15, "thirty": 30,
}


def parse_reminder_spec(phrase: str | None) -> dict[str, int]:
    """Deterministically parse explicit reminder timing from a user quote."""
    if not phrase or not phrase.strip():
        return {}
    text = " ".join(phrase.casefold().split())
    if re.search(r"\b(?:evening|night)\s+before\b", text):
        return {"lead_days": 1, "local_hour": 19}
    if re.search(r"\b(?:the\s+)?day\s+before\b", text):
        return {"lead_days": 1, "local_hour": 9}
    if re.search(r"\b(?:morning\s+of|that\s+morning|on\s+the\s+morning)\b", text):
        return {"lead_days": 0, "local_hour": 9}
    week_match = re.search(r"\b(\d+|a|an|one|two|three|four)\s+weeks?\s+(?:before|earlier|prior|ahead)\b", text)
    if week_match:
        raw = week_match.group(1)
        weeks = int(raw) if raw.isdigit() else _WORD_NUMBERS.get(raw, 1)
        if 1 <= weeks <= 8:
            return {"lead_days": weeks * 7, "local_hour": 9}
    day_match = re.search(
        r"\b(\d+|a|an|one|two|three|four|five|six|seven|ten|fourteen)"
        r"\s+days?\s+(?:before|earlier|prior|ahead)\b",
        text,
    )
    if day_match:
        raw = day_match.group(1)
        days = int(raw) if raw.isdigit() else _WORD_NUMBERS.get(raw, 1)
        if 0 <= days <= 60:
            return {"lead_days": days, "local_hour": 9}
    hour_match = re.search(
        r"\b(\d+|a|an|one|two|three|four|five|six)\s+hours?\s+(?:before|earlier|prior|ahead)\b",
        text,
    )
    if hour_match:
        raw = hour_match.group(1)
        hours = int(raw) if raw.isdigit() else _WORD_NUMBERS.get(raw, 1)
        if 1 <= hours <= 168:
            return {"lead_minutes": hours * 60}
    minute_match = re.search(
        r"\b(\d+|five|ten|fifteen|thirty)\s+(?:minutes?|mins?)\s+(?:before|earlier|prior|ahead)\b",
        text,
    )
    if minute_match:
        raw = minute_match.group(1)
        minutes = int(raw) if raw.isdigit() else _WORD_NUMBERS.get(raw, 15)
        if 1 <= minutes <= 24 * 60:
            return {"lead_minutes": minutes}
    return {}


def _safe_zone(name: str | None) -> ZoneInfo:
    if not name:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def commitment_local_due_date(commitment: Commitment) -> str | None:
    """Deadline-local calendar date, consistent across display/brief/reminder.

    Exact deadlines store ``due_local_date`` (the wall date as stated,
    e.g. Jan 15 for 23:59-08:00); date-only deadlines store ``due_date``.
    Legacy exact rows fall back to converting the instant into the
    deadline timezone — never the UTC date.
    """
    data = commitment.data or {}
    if data.get("due_local_date"):
        return str(data["due_local_date"])
    if data.get("due_date"):
        return str(data["due_date"])
    if commitment.due_at is not None:
        zone = _safe_zone(data.get("deadline_timezone"))
        return commitment.due_at.replace(tzinfo=UTC).astimezone(zone).date().isoformat()
    return None


def reminder_time(commitment: Commitment) -> datetime | None:
    """Apply explicit reminder timing or base reminder policy while respecting availability."""
    data = commitment.data or {}
    if data.get("reminder_disabled"):
        return None
    explicit_at = data.get("reminder_at")
    if not explicit_at:
        from app.services.commitment_shapes import shape_reminder

        handled, shaped_instant = shape_reminder(
            data, due_at=commitment.due_at, not_before=commitment.not_before,
        )
        if handled:
            if shaped_instant is not None and commitment.not_before is not None:
                shaped_instant = max(shaped_instant, commitment.not_before) \
                    if (data.get("shape") or {}).get("type") != "window" \
                    else shaped_instant
            return shaped_instant
    if explicit_at:
        parsed = datetime.fromisoformat(str(explicit_at).replace("Z", "+00:00"))
        scheduled = parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo else parsed
    elif commitment.due_at is None:
        if not (data.get("due_date") or data.get("due_local_date")):
            return None
        # This is the system's reminder time, not a claimed submission deadline.
        day = date.fromisoformat(data.get("due_date") or data["due_local_date"])
        lead_days = data.get("reminder_lead_days")
        lead_minutes = data.get("reminder_lead_minutes")
        local_hour = data.get("reminder_local_hour")
        local_minute = data.get("reminder_local_minute")
        if isinstance(lead_days, int) and 0 <= lead_days <= 60:
            day = day - timedelta(days=lead_days)
        hour = local_hour if isinstance(local_hour, int) and 0 <= local_hour <= 23 else 9
        minute = (
            local_minute if isinstance(local_minute, int)
            and 0 <= local_minute <= 59 else 0
        )
        scheduled = datetime.combine(day, time(hour, minute), _safe_zone(
            data.get("deadline_timezone")
        )).astimezone(UTC).replace(tzinfo=None)
        if isinstance(lead_minutes, int) and lead_minutes > 0 and lead_days is None:
            scheduled = scheduled - timedelta(minutes=lead_minutes)
    else:
        lead_minutes = data.get("reminder_lead_minutes")
        lead_days = data.get("reminder_lead_days")
        local_hour = data.get("reminder_local_hour")
        # No explicit timing at all defaults to the morning of the
        # local due day (like date-only deadlines), never a blind
        # due-minus-24h: for a 23:59-08:00 deadline that lands at
        # 23:59 the previous night, quiet-hours shifts it to the
        # evening before, and a late accept then catch-ups after the
        # deadline (sim-final2 UBC reminder Jan 16 11:00).
        explicit_days = (
            lead_days if isinstance(lead_days, int) and 0 <= lead_days <= 60
            else None
        )
        if explicit_days is None and not (
            isinstance(lead_minutes, int) and lead_minutes >= 0
        ):
            explicit_days = 0
        if explicit_days is not None:
            tz = _safe_zone(data.get("deadline_timezone"))
            hour = (
                local_hour if isinstance(local_hour, int)
                and 0 <= local_hour <= 23 else 9
            )
            local_minute = data.get("reminder_local_minute")
            minute = (
                local_minute if isinstance(local_minute, int)
                and 0 <= local_minute <= 59 else 0
            )
            # Target the deadline-local day as stated, not the UTC date
            # and not a zone-converted date that can shift late-evening
            # deadlines (Jan 15 23:59-08:00) to Jan 16.
            stated = commitment_local_due_date(commitment)
            due_day = (
                date.fromisoformat(stated) if stated
                else commitment.due_at.replace(tzinfo=UTC).astimezone(tz).date()
            )
            target_day = due_day - timedelta(days=explicit_days)
            candidate = datetime.combine(
                target_day, time(hour, minute), tz,
            ).astimezone(UTC).replace(tzinfo=None)
            # An early-morning deadline cannot remind that morning;
            # fall back to the configured lead before the instant.
            scheduled = candidate if candidate < commitment.due_at else (
                commitment.due_at
                - timedelta(minutes=settings.DEFAULT_REMINDER_LEAD_MINUTES)
            )
        else:
            scheduled = commitment.due_at - timedelta(minutes=lead_minutes)
    if commitment.not_before is not None:
        scheduled = max(scheduled, commitment.not_before)
    return scheduled


async def record_schedule_change(
    session: AsyncSession, commitment: Commitment,
    previous_due_at: datetime | None, previous_not_before: datetime | None,
    *, origin: str = "user", observed_at: datetime | None = None, previous_due_date: str | None = None,
) -> None:
    """An explicit schedule edit retains the old schedule and invalidates future work blocks."""
    if ((commitment.due_at, commitment.not_before) == (previous_due_at, previous_not_before)
            and (commitment.data or {}).get("due_date") == previous_due_date):
        return
    now = datetime.now(UTC).replace(tzinfo=None)
    history = list((commitment.data or {}).get("due_history", []))
    history.append({
        "due_at": previous_due_at.isoformat() if previous_due_at else None, "due_date": previous_due_date,
        "not_before": previous_not_before.isoformat() if previous_not_before else None,
        "changed_at": now.isoformat(),
        "source": "source_update" if origin == "source" else "explicit_edit",
    })
    commitment.data = {**commitment.data, "due_history": history,
                       # A source-reported move must not revoke the user's
                       # earlier confirmation (that also suppressed the new
                       # reminder and left the stale one pending in-sim).
                       "user_confirmed": origin == "user" or bool(
                           (commitment.data or {}).get("user_confirmed")),
                       "deadline_observed_at": (observed_at or now).isoformat()}
    session.add(commitment)
    await session.execute(update(PlanBlock).where(
        PlanBlock.commitment_id == commitment.id, PlanBlock.status.in_(["suggested", "accepted"]),
        PlanBlock.end_at > now,
    ).values(status="cancelled", updated_at=now))


def can_keep_as_memory(record: Commitment) -> bool:
    data = record.data or {}
    return bool(
        record.status in {"planned", "suggested"} and data.get("source") == "user_capture"
        and data.get("capture_ids") and not record.source_record_id and not data.get("independent_work")
        and not data.get("user_confirmed") and not data.get("confirmed_via") and not data.get("source_verified")
    )


async def keep_as_memory(session: AsyncSession, owner: uuid.UUID, identifier: uuid.UUID) -> Commitment | None:
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, owner)
    record = (await session.execute(select(Commitment).where(
        Commitment.id == identifier, Commitment.owner_user_id == owner,
    ).with_for_update().execution_options(populate_existing=True))).scalars().first()
    if record is None or (record.status == "cancelled" and record.data.get("kept_as_memory")):
        return record
    if not can_keep_as_memory(record):
        raise ValueError("This task has changed. Open it before making a correction.")
    record.status = "cancelled"
    record.data = {**record.data, "kept_as_memory": True}
    record.updated_at = datetime.now(UTC).replace(tzinfo=None)
    session.add(record)
    await ensure_due_reminder(session, record)
    return record


async def _retire_open_decisions(session: AsyncSession, record: Commitment, now: datetime) -> None:
    from app.models.context import ReviewItem

    await session.execute(update(ReviewItem).where(
        ReviewItem.user_id == record.owner_user_id, ReviewItem.status == "pending",
        or_(
            and_(ReviewItem.source_type.in_(["quick_intake", "memory_reading"]),
                 ReviewItem.payload["existing_commitment_id"].as_string() == str(record.id)),
            and_(ReviewItem.kind.in_(["commitment_acceptance", "commitment_update"]),
                 ReviewItem.payload["commitment_id"].as_string() == str(record.id)),
        ),
    ).values(status="dismissed", decided_at=now, updated_at=now).execution_options(synchronize_session="fetch"))


REMINDER_PRESETS = {"previous_morning": (1, 9), "previous_evening": (1, 19), "same_morning": (0, 9)}


async def apply_deadline_default(
    session: AsyncSession, record: Commitment, *, instruction_id: str | None = None,
) -> None:
    """Copy a deliberate owner choice once when work first acquires a deadline."""
    data = record.data or {}
    if (not record.owner_user_id or (record.due_at is None and not data.get("due_date"))
            or data.get("reminder_disabled") or data.get("explicit_reminder_requested") or data.get("reminder_at")
            or data.get("reminder_lead_days") is not None or data.get("reminder_lead_minutes") is not None):
        return
    profile = await session.scalar(select(PlanningProfile).where(PlanningProfile.owner_user_id == record.owner_user_id))
    if not profile:
        # No profile means no owner reminder choice on record. Record the
        # no-reminder outcome as a visible decision instead of leaving
        # auto-tracked work silently unreminded.
        record.data = {**data, "reminder_decision": {
            "state": "none", "reason": "no reminder default chosen yet"}}
        session.add(record)
        return
    # "standard" is also the reported default when the owner never chose
    # a preset (GET /commitments/reminder-default). It must stamp the
    # record like every other preset: without the stamp, auto-tracked
    # note obligations got no reminder row at all (ensure_due_reminder
    # treats an unstamped auto-activated record as unconfirmed), while
    # user-accepted work reminded fine — a silent 15% alert loss.
    preset = profile.data.get("deadline_reminder")
    if preset is None:
        # The owner never chose a preset: timing may be learned from
        # behaviour (snoozes, completions, ratified personal day)
        # instead of defaulting to a 09:00 buzz. An explicitly chosen
        # preset — including "standard" — never reaches this branch,
        # and weak/inconsistent evidence learns nothing.
        from app.services.reminder_learning import learned_timing_for_owner

        learned = await learned_timing_for_owner(
            session, record.owner_user_id, profile=profile,
        )
        if learned is not None:
            record.data = {
                **data,
                "reminder_default": "learned",
                "reminder_lead_days": learned.lead_days,
                "reminder_local_hour": learned.local_hour,
                "reminder_local_minute": learned.local_minute,
                "deadline_timezone": (
                    data.get("deadline_timezone") or profile.timezone
                ),
                # Explainable on the record itself: why this time,
                # from how much evidence. One tap on a preset
                # overrides it for future work.
                "reminder_learned": learned.as_dict(),
            }
            record.data.pop("reminder_decision", None)
            session.add(record)
            return
        preset = "standard"
    if preset == "standard":
        # Stamp only the preset: standard timing is reminder_time's
        # existing morning-of default, and inventing a deadline_timezone
        # here would move reminders for records that never had one.
        record.data = {**data, "reminder_default": "standard"}
        record.data.pop("reminder_decision", None)
        session.add(record)
        return
    if preset == "instructions" and instruction_id:
        # Matching meaning is a reader proposal. Timing and permission come
        # exclusively from an active, owner-written reminder instruction.
        from app.services.assistant_context import current_user_context

        instructions = await current_user_context(
            session, record.owner_user_id, kind="instruction", enforce_policy=True,
        )
        rule = next((row for row in instructions if str(row.id) == instruction_id and row.area_id is None), None)
        if not rule or len(rule.content) > 400:
            _record_no_reminder_decision(session, record, data,
                                         "no matching reminder instruction")
            return
        request = re.fullmatch(
            r"(?:(?:when(?:ever)?|if) [^,;.!?]+,\s*)?remind me (?:the |one |a )?"
            r"(day before|evening before|morning of)(?: it is due(?: back)?| the deadline)?[.!]?",
            " ".join(rule.content.casefold().split()),
        )
        if not request:
            _record_no_reminder_decision(session, record, data,
                                         "no matching reminder instruction")
            return
        timing = {"day before": "previous_morning", "evening before": "previous_evening", "morning of": "same_morning"}
        days, hour = REMINDER_PRESETS[timing[request[1]]]
        data = {**data, "reminder_instruction_id": str(rule.id)}
    elif preset in REMINDER_PRESETS:
        days, hour = REMINDER_PRESETS[preset]
    else:
        # Includes preset="instructions" with no instruction proposed for
        # this record: tracked, no reminder, and that is a visible
        # decision rather than a silent absence.
        _record_no_reminder_decision(session, record, data,
                                     "reminders follow your instructions only")
        return
    record.data = {**data, "reminder_default": preset, "reminder_lead_days": days, "reminder_local_hour": hour,
                   "deadline_timezone": data.get("deadline_timezone") or profile.timezone}
    record.data.pop("reminder_decision", None)
    session.add(record)


def _record_no_reminder_decision(
    session: AsyncSession, record: Commitment, data: dict, reason: str,
) -> None:
    record.data = {**data, "reminder_decision": {"state": "none", "reason": reason}}
    session.add(record)


def outstanding_notifications() -> ColumnElement[bool]:
    """Older iOS clients acknowledged a future notification immediately after scheduling it."""
    return or_(Notification.status == "pending", and_(
        Notification.status == "delivered", Notification.scheduled_for > datetime.now(UTC).replace(tzinfo=None),
    ))


def _reminder_keys(commitment: Commitment) -> tuple[str, list[str]]:
    """Idempotency key(s) for the commitment's current deadline reminder."""
    data = commitment.data or {}
    due_day = data.get("due_date") or data.get("due_local_date")
    shape = data.get("shape") if isinstance(data.get("shape"), dict) else {}
    # Shaped cycles key on their cycle anchor: an interval reminder that
    # already fired must not block the next cycle's reminder, and a
    # threshold re-crossing is a new reminder, not a duplicate.
    cycle_anchor = {
        "interval": shape.get("last_done_at"),
        "threshold": shape.get("crossed_at"),
        "window": shape.get("window_start"),
    }.get(str(shape.get("type")))
    deadline_key = (
        f"shape:{shape.get('type')}:{cycle_anchor}"
        if cycle_anchor else
        commitment.due_at.isoformat() if commitment.due_at else (
        f"date:{due_day}:{data.get('deadline_timezone') or 'UTC'}"
        if due_day else f"explicit:{data.get('reminder_at')}"
        )
    )
    timing_parts = []
    if data.get("reminder_at"):
        timing_parts.append(f"at={data['reminder_at']}")
    if data.get("reminder_lead_days") is not None:
        timing_parts.append(f"d={data['reminder_lead_days']}")
    if data.get("reminder_lead_minutes") is not None:
        timing_parts.append(f"m={data['reminder_lead_minutes']}")
    if data.get("reminder_local_hour") is not None:
        timing_parts.append(f"h={data['reminder_local_hour']}")
    if data.get("reminder_local_minute"):
        timing_parts.append(f"min={data['reminder_local_minute']}")
    timing_suffix = f":{'|'.join(timing_parts)}" if timing_parts else ""
    key = f"due:{commitment.id}:{deadline_key}{timing_suffix}"
    legacy_keys = [
        key,
        f"commitment:{commitment.id}:due:{deadline_key}{timing_suffix}",
        f"schoolwork:{commitment.id}:due:{deadline_key}{timing_suffix}",
    ]
    return key, legacy_keys


def _is_snooze(item: Notification) -> bool:
    if item.idempotency_key and item.idempotency_key.startswith("snooze:"):
        return True
    return bool(((item.payload or {}).get("delivery") or {}).get("snooze_of"))


async def cancel_superseded_reminders(
    session: AsyncSession, commitment: Commitment,
) -> int:
    """Cancel reminder rows for superseded dates; keep exactly one current.

    Move/accept/reconcile paths that do not themselves (re)create a
    reminder — a restatement accept after the date already moved, a
    canonical-target confirm, a reconcile that leaves the date as-is —
    must still retire rows keyed to an earlier deadline, or the stale
    row stays pending and can fire (sim-final2 centripetal Jan 13).
    The ledger records each cancellation; nothing is deleted.
    """
    scheduled = reminder_time(commitment)
    if scheduled is None:
        return 0
    key, legacy_keys = _reminder_keys(commitment)
    reminders = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitment.id,
        Notification.kind.in_(["reminder", "commitment_due", "schoolwork_due"]),
    ).order_by(Notification.created_at, Notification.id))).scalars())
    matching = [item for item in reminders if item.idempotency_key in legacy_keys or (
        item.idempotency_key is None and item.scheduled_for == scheduled
    )]
    keeper = next(
        (item for item in matching if item.status in {"delivered", "dismissed"}),
        None,
    ) or next(
        (item for item in matching if item.idempotency_key == key), None,
    ) or next(iter(matching), None)
    now = datetime.now(UTC).replace(tzinfo=None)
    from app.services.reminder_reliability import record_event

    cancelled = 0
    for item in reminders:
        if item is keeper or _is_snooze(item):
            # A snooze is a user-requested extra alert, not a superseded
            # deadline reminder; only closing the commitment cancels it.
            continue
        if item.status == "pending" or (
            item.status == "delivered" and item.scheduled_for > now
        ):
            item.status = "cancelled"
            record_event(item, "cancelled", reason="superseded")
            session.add(item)
            cancelled += 1
    # Day-before companion alerts keyed to a superseded deadline retire
    # with it; the current deadline's lead (if any) stays.
    lead_key = f"lead:{key.removeprefix('due:')}"
    for item in (await session.execute(select(Notification).where(
        Notification.commitment_id == commitment.id,
        Notification.kind == "commitment_lead",
    ))).scalars():
        if item.idempotency_key == lead_key:
            continue
        if item.status == "pending" or (
            item.status == "delivered" and item.scheduled_for > now
        ):
            item.status = "cancelled"
            record_event(item, "cancelled", reason="superseded")
            session.add(item)
            cancelled += 1
    if cancelled:
        await session.flush()
    return cancelled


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
    # CA: refresh the S1 stamp from the hash-valid stakes cache so
    # lead/main notifications carry tier/consequential/confidence/
    # title/due for whole-cap push accounting, however the
    # commitment was created. Forged/stale stakes are dropped.
    from app.services.amendments import stamp_commitment_s1_metadata

    stamp_commitment_s1_metadata(commitment, source="ensure_due_reminder")
    session.add(commitment)
    scheduled = reminder_time(commitment)
    terminal = commitment.status in {"completed", "cancelled"}
    data = commitment.data or {}
    # A person has taken responsibility for this work (accepted it, entered it
    # themselves, or explicitly asked for a reminder) as opposed to the reader
    # auto-activating it. Only then may a past reminder time become an
    # immediate catch-up instead of silence.
    confirmed = bool(
        data.get("user_confirmed") or data.get("confirmed_via")
        or data.get("attribution_confirmed")
        or data.get("explicit_reminder_requested") or not data.get("auto_activated")
    )
    # Cached stakes (BQ/EP): push admission is deterministic
    # (stakes_gate.push_admitted) -- explicit owner request and
    # tiers A/B always push, only C/none no-push silences a
    # system-default reminder, unknown/stale cache pushes (legacy
    # floor). Timing and lead+main remain code's, never model's.
    from app.services.stakes_gate import push_admitted, stakes_of

    _stakes = stakes_of(data, commitment.title,
                        commitment_local_due_date(commitment))
    stakes_no_push = bool(
        _stakes is not None
        and not push_admitted(
            _stakes.get("tier"), _stakes.get("push"),
            explicit=bool(data.get("explicit_reminder_requested")
                          or data.get("reminder_at")))
    )
    from app.services.shared_device import commitment_link_quarantined

    quarantined = await commitment_link_quarantined(
        session, commitment.owner_user_id, data, commitment.mapping_key,
        title=commitment.title)
    if not quarantined:
        # Integration-17 (CZ1 x CZ2): a plain twin of a held copy
        # must not push the quarantined obligation under its own
        # title. Held twins suppress; attribution correction (which
        # releases the held row) is the only way back to naming.
        for twin in await open_identity_twins(
                session, owner=commitment.owner_user_id,
                title=commitment.title,
                due_date=commitment_local_due_date(commitment),
                subject_id=commitment.subject_id,
                capture_ids=commitment_capture_ids(commitment),
                exclude_id=commitment.id):
            if await commitment_link_quarantined(
                    session, commitment.owner_user_id, twin.data,
                    twin.mapping_key, title=twin.title):
                quarantined = True
                break
    if (
        scheduled is None or terminal or commitment.status == "suggested"
        # BX: held/quarantined attribution never pushes (flags or a
        # quarantined linked capture, integration-14).
        or quarantined
        or stakes_no_push
        or data.get("requires_review")
        # A deadline already past at capture is flagged for review, not
        # reminded about — until the user accepts it anyway, at which point
        # it must surface as overdue, not vanish.
        or (data.get("date_status") == "past" and not confirmed)
    ):
        from app.services.reminder_reliability import record_event

        for stale in (await session.execute(select(Notification).where(
            Notification.commitment_id == commitment.id, outstanding_notifications(),
        ))).scalars():
            stale.status = "cancelled"
            record_event(stale, "cancelled", reason="commitment_closed_or_unreviewed")
            session.add(stale)
        if terminal:
            now = datetime.now(UTC).replace(tzinfo=None)
            await _retire_open_decisions(session, commitment, now)
            await session.execute(update(PlanBlock).where(
                PlanBlock.commitment_id == commitment.id, PlanBlock.status.in_(["suggested", "accepted"]),
                PlanBlock.end_at > now,
            ).values(status="cancelled", updated_at=now))
        return None
    key, legacy_keys = _reminder_keys(commitment)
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
    now = datetime.now(UTC).replace(tzinfo=None)
    from app.services.reminder_reliability import delivery, mark_scheduled, record_event

    for item in reminders:
        if item is previous or _is_snooze(item):
            continue
        if item.status == "pending" or (item.status == "delivered" and item.scheduled_for > now):
            item.status = "cancelled"
            record_event(item, "cancelled", reason="superseded")
            session.add(item)
    if data.get("auto_activated") and not (
        data.get("explicit_reminder_requested") or data.get("user_confirmed") or data.get("reminder_default")
    ):
        # Legacy auto-tracked records created before the standard default
        # was stamped: under a standard (or unchosen) preset they get the
        # reminder on the next ensure, not silence forever. Other presets
        # keep the visible-decision path in apply_deadline_default.
        legacy_profile = await session.scalar(select(PlanningProfile).where(
            PlanningProfile.owner_user_id == commitment.owner_user_id))
        if legacy_profile and (legacy_profile.data or {}).get(
            "deadline_reminder") in (None, "standard"):
            commitment.data = {**data, "reminder_default": "standard"}
            commitment.data.pop("reminder_decision", None)
            data = commitment.data
            session.add(commitment)
    if data.get("auto_activated") and not (
        data.get("explicit_reminder_requested") or data.get("user_confirmed") or data.get("reminder_default")
    ):
        # No new reminder for unconfirmed auto-tracked work — but stale
        # reminders for a moved deadline are cancelled above regardless,
        # so exactly one active reminder (the matching one, if any) remains
        # and the ledger shows the superseded one cancelled.
        await session.flush()
        return previous if previous is not None and previous.status == "pending" else None
    if previous is not None and (previous.status == "dismissed" or (
        previous.status == "delivered" and previous.scheduled_for <= now
    )):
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
    # Personal-day anchor: a reminder must never land in the owner's
    # sleep window (post-night-shift 09:00 buzz = uninstall). Wake time
    # wins when it precedes the deadline; otherwise just before sleep.
    if profile is not None:
        from app.services.personal_day import anchor_config, shift_out_of_sleep

        anchor = anchor_config(profile.data)
        if anchor is not None:
            scheduled, _sleep_reason = shift_out_of_sleep(
                scheduled, profile.timezone, anchor,
                deadline_utc=deadline_boundary(commitment),
            )
    # Late accept / backlog: the reminder time already passed but the user
    # just took responsibility for the work. Remind immediately (deferred to
    # the end of quiet hours when the deadline allows) instead of scheduling
    # in the past or not at all. An already-pending reminder keeps its time:
    # re-ensuring must not push a missed reminder back inside the grace
    # window and hide that it was missed.
    catch_up = overdue = False
    original_scheduled = None
    boundary = deadline_boundary(commitment)
    overdue = bool(boundary and boundary <= now)
    resurrecting = previous is not None and previous.status == "cancelled"
    if scheduled < now and confirmed and (previous is None or resurrecting):
        catch_up = True
        original_scheduled = scheduled
        scheduled = now
        if profile is not None:
            # Catch-up must not buzz inside anchored sleep either.
            from app.services.personal_day import anchor_config, shift_out_of_sleep

            anchor = anchor_config(profile.data)
            if anchor is not None:
                scheduled, _sleep_reason = shift_out_of_sleep(
                    scheduled, profile.timezone, anchor, deadline_utc=boundary,
                )
                if scheduled < now:
                    scheduled = now
        if quiet.get("start") and quiet.get("end") and profile:
            zone = ZoneInfo(profile.timezone)
            local_now = now.replace(tzinfo=UTC).astimezone(zone)
            start, end = time.fromisoformat(quiet["start"]), time.fromisoformat(quiet["end"])
            current = local_now.time()
            in_quiet = current >= start or current < end if start > end else start <= current < end
            if in_quiet:
                end_day = local_now.date() + timedelta(days=1 if start > end and current >= start else 0)
                quiet_end = datetime.combine(end_day, end, tzinfo=zone).astimezone(UTC).replace(tzinfo=None)
                if boundary is None or boundary > quiet_end:
                    scheduled = quiet_end
    elif previous is not None and delivery(previous).get("catch_up"):
        catch_up = True
        overdue = bool(delivery(previous).get("overdue")) or overdue
        if previous.status == "pending":
            scheduled = previous.scheduled_for
    if commitment.not_before and scheduled < commitment.not_before:
        if previous is not None and previous.status in {"pending", "delivered"}:
            previous.status = "cancelled"
            record_event(previous, "cancelled", reason="not_before")
            session.add(previous)
        await session.flush()
        return None
    resolved_deep_link = deep_link or f"lifelog://commitments/{commitment.id}"
    notification = previous or Notification(
        owner_user_id=commitment.owner_user_id, commitment_id=commitment.id, kind=kind,
        idempotency_key=key, throttle_key=f"commitment:{commitment.id}", scheduled_for=scheduled,
        title=commitment.title, body=commitment.description, deep_link=resolved_deep_link, payload=payload or {},
    )
    incoming = {k: v for k, v in (payload or {}).items() if k != "delivery"}
    # CA whole-cap accounting identity for this main push.
    incoming.setdefault("push_metadata", {
        **((commitment.data or {}).get("s1_metadata") or {}),
        "candidate_id": str(commitment.id), "push_kind": "main",
        "explicit": bool(data.get("explicit_reminder_requested")
                         or data.get("reminder_at")),
    })
    if previous is None or resurrecting:
        notification.status = "pending"
        notification.delivered_at = None
        notification.scheduled_for = scheduled
        notification.title, notification.body = commitment.title, commitment.description
        notification.kind = kind
        notification.deep_link = deep_link or notification.deep_link
        notification.payload = {**notification.payload, **incoming}
        mark_scheduled(notification, catch_up=catch_up, overdue=overdue,
                       original_scheduled_for=original_scheduled, at=now)
    else:
        changed = (
            notification.scheduled_for != scheduled or notification.title != commitment.title
            or notification.body != commitment.description
        )
        if notification.status != "delivered" or changed:
            notification.status = "pending"
            notification.delivered_at = None
        if changed:
            # The phone's copy (if any) is stale; it must ack the new one
            # before this counts as synced again.
            record_event(notification, "rescheduled", at=now,
                         scheduled_for=scheduled.isoformat())
            ledger = delivery(notification)
            ledger["catch_up"] = catch_up
            ledger["overdue"] = overdue
            notification.payload = {**notification.payload, "delivery": ledger}
        notification.scheduled_for = scheduled
        notification.title, notification.body = commitment.title, commitment.description
        notification.kind = kind
        notification.deep_link = deep_link or notification.deep_link
        notification.payload = {**notification.payload, **incoming}
    if previous is not None and previous.idempotency_key != key and not any(
        item.idempotency_key == key for item in reminders
    ):
        notification.idempotency_key = key
    session.add(notification)
    await session.flush()
    await _ensure_lead_reminder(
        session, commitment, main=notification, scheduled=scheduled,
        key=key, now=now, catch_up=catch_up, kind=kind)
    return notification


def _stakes_lead(data: dict, commitment: Commitment) -> bool:
    """Admitted stakes verdict -> code gives lead+main (BQ/EP)."""
    from app.services.stakes_gate import push_admitted, stakes_of

    stakes = stakes_of(data, commitment.title,
                       commitment_local_due_date(commitment))
    return bool(stakes is not None and push_admitted(
        stakes.get("tier"), stakes.get("push")))


async def _ensure_lead_reminder(
    session: AsyncSession, commitment: Commitment, *,
    main: Notification, scheduled: datetime, key: str,
    now: datetime, catch_up: bool, kind: str,
) -> Notification | None:
    """Day-before companion alert for morning-of deadline reminders.

    Sim c3 push-S1 diagnosis: every missed S1 (freelancer tax,
    parent consent/Ella, retiree pension/consent) *had* a due-day
    reminder; coverage vanished when the single alert's missed
    catch-up card was dismissed, and a 09:00 due-day buzz is in any
    case too late to act on a payroll/tax/consent deadline. A lead
    alert the day before is the standard calendar shape and makes
    push coverage survive one dismissal. It is fire-and-forget: not
    in REMINDER_KINDS, so it mints no missed catch-up card and does
    not inflate brief missed/awaiting counts — the main reminder
    keeps the delivery ledger. Explicit user timing (reminder_at,
    lead minutes, a chosen previous-day/learned preset) is respected
    as the single alert the owner asked for.
    """
    data = commitment.data or {}
    lead_key = f"lead:{key.removeprefix('due:')}"
    leads = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitment.id,
        Notification.kind == "commitment_lead",
    ).order_by(Notification.created_at, Notification.id))).scalars())
    lead_at = scheduled - timedelta(days=1)
    # Roster/shift-aware (AR): the main alert is shifted out of the
    # owner's sleep window, but lead = main - 24h lands at the same
    # clock time on a possibly different roster day -- post-night-shift
    # sleep for a nurse whose due day is a day off. Shift the lead out
    # of sleep too, bounded by the main alert so it stays a lead.
    profile = await session.scalar(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == commitment.owner_user_id))
    if profile is not None:
        from app.services.personal_day import anchor_config, shift_out_of_sleep

        anchor = anchor_config(profile.data)
        if anchor is not None:
            shifted, _reason = shift_out_of_sleep(
                lead_at, profile.timezone, anchor,
                deadline_utc=scheduled)
            if shifted < scheduled:
                lead_at = shifted
    eligible = (
        kind == "commitment_due" and not catch_up
        # Source-announced obligations: the owner never chose a
        # reminder time for these, so the system default is a pair.
        # User-entered work keeps the single alert its phrasing implied
        # -- unless the cached stakes verdict says push (BQ HYBRID2:
        # everything the model pushes gets code lead+main, tier B
        # included; the model never decides lead eligibility).
        and bool(data.get("auto_activated")
                 or data.get("source") in {"confirmed_source",
                                           "coverage_rescue"}
                 or (_stakes_lead(data, commitment)))
        and not data.get("reminder_at")
        and not data.get("explicit_reminder_requested")
        and data.get("reminder_lead_minutes") is None
        and data.get("reminder_lead_days") in (None, 0)
        and data.get("reminder_default") in (None, "standard", "same_morning")
        and lead_at > now + timedelta(hours=2)
        and (commitment.not_before is None or lead_at >= commitment.not_before)
    )
    keeper = next((item for item in leads
                   if item.idempotency_key == lead_key), None) if eligible else None
    from app.services.reminder_reliability import mark_scheduled, record_event

    for item in leads:
        if item is keeper:
            continue
        if item.status == "pending" or (
            item.status == "delivered" and item.scheduled_for > now
        ):
            item.status = "cancelled"
            record_event(item, "cancelled", reason="superseded")
            session.add(item)
    if not eligible:
        await session.flush()
        return None
    if keeper is not None and keeper.status in {"dismissed", "delivered"}:
        # The owner dismissed the lead, or the phone already has/fired
        # it: never resurrect or reschedule it under them.
        await session.flush()
        return keeper
    if keeper is not None and keeper.status == "cancelled" and \
            (keeper.payload or {}).get("push_displaced"):
        # FS: this lead was displaced one-for-one by a named
        # consequential provisional under density. Re-ensuring
        # must not resurrect it and double-spend the day; the
        # main reminder + brief still protect the deadline. A
        # moved deadline mints a new lead key and leads again.
        await session.flush()
        return keeper
    if keeper is None:
        keeper = Notification(
            owner_user_id=commitment.owner_user_id,
            commitment_id=commitment.id, kind="commitment_lead",
            idempotency_key=lead_key,
            throttle_key=f"commitment:{commitment.id}",
            scheduled_for=lead_at, title=commitment.title,
            body=commitment.description, deep_link=main.deep_link,
            payload={"lead_for": str(main.id), "push_metadata": {
                **((commitment.data or {}).get("s1_metadata") or {}),
                "candidate_id": str(commitment.id), "push_kind": "lead",
                "explicit": bool(data.get("explicit_reminder_requested")
                                 or data.get("reminder_at")),
            }},
        )
        mark_scheduled(keeper, at=now)
    else:
        keeper.status = "pending"
        keeper.delivered_at = None
        keeper.scheduled_for = lead_at
        keeper.title, keeper.body = commitment.title, commitment.description
        keeper.deep_link = main.deep_link
        keeper.payload = {**(keeper.payload or {}), "push_metadata": {
            **((commitment.data or {}).get("s1_metadata") or {}),
            "candidate_id": str(commitment.id), "push_kind": "lead",
            "explicit": bool(data.get("explicit_reminder_requested")
                             or data.get("reminder_at")),
        }}
    session.add(keeper)
    await session.flush()
    return keeper


async def action_policy(session: AsyncSession, owner_user_id: object) -> str:
    """Owner policy for turning explicit, grounded note obligations into work."""
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == owner_user_id,
    ))).scalars().first()
    value = profile.data.get("note_action_policy", "automatic") if profile else "automatic"
    return value if value in {"automatic", "review", "off"} else "review"


def _apply_user_correction(
    record: Commitment, correction: dict, *, original_title: str,
    due_phrase: str | None, extracted_due_at: datetime | None,
    extracted_due_date: str | None, extracted_precision: str,
) -> dict:
    """Apply an explicit accept-time correction, preserving extraction as evidence."""
    audit = {
        **correction,
        "original": {
            "title": original_title,
            "due_phrase": due_phrase,
            "due_date": extracted_due_date,
            "due_at": extracted_due_at.isoformat() if extracted_due_at else None,
            "date_precision": extracted_precision,
        },
        "corrected_at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
        "source": "inbox_accept",
    }
    data = {**(record.data or {}), "user_correction": audit,
            "original_due_phrase": due_phrase, "user_confirmed": True}
    if correction.get("title"):
        record.title = correction["title"]
    if "due_date" in correction or "due_at" in correction:
        # The user has now chosen the date: extracted uncertainty
        # (ambiguous/conflict/past flags) no longer describes it. The
        # original resolution stays in the audit above.
        data.update(date_flags=[], date_needs_review=False,
                    date_reason="date corrected by user at accept")
        if correction.get("due_date"):
            record.due_at = None
            data.update(due_date=correction["due_date"], date_precision="date",
                        due_local_date=correction["due_date"],
                        date_status="resolved", date_candidates=[correction["due_date"]])
        elif correction.get("due_at"):
            record.due_at = datetime.fromisoformat(correction["due_at"])
            zone = _safe_zone(
                correction.get("deadline_timezone") or data.get("deadline_timezone"))
            local_day = record.due_at.replace(tzinfo=UTC).astimezone(zone).date().isoformat()
            data.update(due_date=None, date_precision="exact", date_status="resolved",
                        due_local_date=local_day, date_candidates=[local_day])
        else:  # explicit null clears an extracted date the user disowns
            record.due_at = None
            data.update(due_date=None, date_precision="unknown", date_status="none",
                        due_local_date=None, date_candidates=[])
    if correction.get("deadline_timezone"):
        data["deadline_timezone"] = correction["deadline_timezone"]
    record.data = data
    record.updated_at = datetime.now(UTC).replace(tzinfo=None)
    return audit


# --- Moved-deadline reconciliation ---------------------------------------
# The same assignment reappearing with a new date (board re-photo, teacher
# email) must update the existing commitment, not duplicate it. Matching
# is deliberately conservative: a false merge silently destroys a real
# obligation, a duplicate is visible and fixable. Uncertain matches are
# flagged for the user and never auto-merged or bulk-accepted.

_TITLE_STOPWORDS = frozenset({
    "submit", "please", "the", "a", "an", "for", "to", "of", "due", "by",
    "assignment", "homework", "task",
})


def _content_tokens(title: str) -> set[str]:
    return {token for token in commitment_identity_tokens(title)
            if token.isalnum() and token not in _TITLE_STOPWORDS}


def title_similarity(left: str, right: str) -> float:
    """Jaccard over content tokens; numbered items never look identical."""
    a, b = _content_tokens(left), _content_tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _numeric_tokens(title: str) -> set[str]:
    """Number identity of a title: digit groups, leading zeros stripped.

    "PS7" and "Problem set 7" share {7} (rename, possible duplicate);
    "Comm obligation D01-0" {1, 0} vs "D01-1" {1, 1} conflict
    (distinct numbered work). Token-level comparison got both wrong.
    """
    numbers: set[str] = set()
    for token in _content_tokens(title):
        for group in re.findall(r"\d+", token):
            numbers.add(str(int(group)))
    return numbers


def _split_alnum(token: str) -> tuple[str, str] | None:
    """'ps7' -> ('ps', '7'); None for pure alpha/numeric tokens."""
    match = re.fullmatch(r"([a-z]+)(\d+)", token)
    return (match.group(1), match.group(2)) if match else None


def _abbreviation_signature(title: str) -> tuple[str, frozenset[str]] | None:
    """Initials+numbers signature: 'Problem set 7' -> ('ps', {'7'}).

    Boards abbreviate multi-word work to initials glued to its number
    (PS7). The signature lets identity matching see through the rename
    without pretending it is proof — callers grade it uncertain.
    """
    # Ordered tokens: initials must follow title word order, not set order.
    ordered = [token for token in commitment_identity_tokens(title)
               if token.isalnum() and token not in _TITLE_STOPWORDS]
    alpha = [token for token in ordered if token.isalpha()]
    numbers = {token for token in ordered if token.isdigit()}
    for token in ordered:
        split = _split_alnum(token)
        if split:
            numbers.add(split[1])
    if len(alpha) < 2 or not numbers:
        return None
    return "".join(token[0] for token in alpha), frozenset(numbers)


def _abbreviated_form(title: str) -> tuple[str, frozenset[str]] | None:
    """'PS7' / 'PS 7' -> ('ps', {'7'}); None when not an initials form."""
    tokens = _content_tokens(title)
    if len(tokens) == 1:
        split = _split_alnum(next(iter(tokens)))
        if split and len(split[0]) >= 2:
            return split[0], frozenset({split[1]})
        return None
    alpha = [token for token in tokens if token.isalpha()]
    numbers = {token for token in tokens if token.isdigit()}
    if len(alpha) == 1 and len(alpha[0]) >= 2 and numbers \
            and len(tokens) == 1 + len(numbers):
        return alpha[0], frozenset(numbers)
    return None


def rename_match(left: str, right: str) -> bool:
    """One title is the initials-abbreviation of the other (PS7 ~ Problem set 7).

    Numbers must agree exactly (PS7 is never PS8) and initials must cover
    every content word, so 'Lab report 2' does not match 'LR2 draft 2'
    style near misses beyond the abbreviation itself.
    """
    for short, long in ((left, right), (right, left)):
        abbreviated = _abbreviated_form(short)
        signature = _abbreviation_signature(long)
        if abbreviated and signature and abbreviated == signature:
            return True
    return False


def title_core_variants(title: str) -> set[frozenset[str]]:
    """Content-token cores of a title, incl. the part after a label prefix.

    "Submit Chemistry titration lab report" and "Chemistry titration
    lab report" share a core (action/stop words carry no identity);
    "Robin Ashford: Renew licence" also cores to "Renew licence", so a
    held copy and its plain twin recognise each other. A core alone is
    never identity -- callers must also key on due + subject/source.
    """
    variants = {frozenset(_content_tokens(title))}
    if ":" in title:
        variants.add(frozenset(_content_tokens(title.split(":", 1)[1])))
    variants.discard(frozenset())
    return variants


def obligation_identity_match(
    existing_title: str, existing_due: str | None,
    title: str, due: str | None, *, shared_source: bool = False,
) -> bool:
    """Same obligation by identity key, not by title/similarity alone.

    Identity = title core (or exact title, or a >=0.8-similar rename
    with identical numbers) + same due date; an abbreviation rename
    counts only with a shared source. With a shared source
    capture (the same capture re-extracted by a second path) one side
    may be dateless. Same title at a different due, or a paraphrase at
    a different due, is *not* identity: distinct same-title work (BJ)
    and moved deadlines stay user decisions, never silent merges.
    Subject partition is the caller's scope check.
    """
    if existing_due and due:
        if existing_due != due:
            return False
    elif not shared_source:
        return False
    if commitment_identity_tokens(existing_title) == \
            commitment_identity_tokens(title):
        return True
    # EL (c29 p2): extraction dropped the instance number ("Pay
    # daycare invoice" for "...invoice 1", same due) and identity
    # said no, minting a duplicate that later swallowed invoice 2
    # via a merge card. Token sets differing only by numeric tokens
    # are the same obligation at the same due (due equality is
    # enforced above); numbers present on both sides and differing
    # still fail below.
    _existing_tokens = set(commitment_identity_tokens(existing_title))
    _title_tokens = set(commitment_identity_tokens(title))
    if _existing_tokens != _title_tokens and all(
            token.isdigit()
            for token in _existing_tokens ^ _title_tokens) and (
            _existing_tokens < _title_tokens
            or _title_tokens < _existing_tokens):
        return True
    existing_numbers = _numeric_tokens(existing_title)
    title_numbers = _numeric_tokens(title)
    if existing_numbers and title_numbers and \
            existing_numbers != title_numbers:
        return False
    shared_cores = title_core_variants(existing_title) & \
        title_core_variants(title)
    if any(len(core) >= 2 or shared_source for core in shared_cores):
        return True
    if shared_source and rename_match(existing_title, title):
        # Abbreviation rename alone is plausible, never proof
        # (loop-c2: PS7 could be another PS7); only a shared source
        # capture makes it identity. Otherwise find_obligation_match
        # grades it uncertain / possible-duplicate, out of bulk.
        return True
    similarity = title_similarity(existing_title, title)
    shared = _content_tokens(existing_title) & _content_tokens(title)
    return similarity >= 0.8 and len(shared) >= 3 and \
        existing_numbers == title_numbers


def commitment_capture_ids(record: Commitment) -> set[str]:
    """Capture lineage recorded on a commitment, across minting paths."""
    data = record.data or {}
    ids = {str(raw) for raw in (data.get("capture_ids") or [])}
    for key in ("source_capture_id", "capture_id"):
        if data.get(key):
            ids.add(str(data[key]))
    if record.mapping_key and \
            record.mapping_key.startswith("shared-device:"):
        ids.add(record.mapping_key.split(":", 1)[1])
    return ids


def commitment_held(record: Commitment) -> bool:
    data = record.data or {}
    if data.get("attribution_pending") or data.get("quarantined"):
        return True
    # GE: an unratified consequential-transfer row is held exactly
    # like attribution quarantine -- never promotes, briefs, or
    # pushes on a generic accept/corroboration/restatement. Only
    # the breaker_ratified stamp (ratify_consequential) or an
    # owner-typed source releases it.
    from app.services.obligation_breaker import commitment_breaker_held

    return bool(commitment_breaker_held(record.title, data))


async def promote_accepted_commitment(
    session: AsyncSession, record: Commitment, *, via: str | None = None,
) -> bool:
    """User acceptance = ratification: suggested -> planned + reminder (DA).

    Every accept path that lands on an existing suggested twin must
    go through here, or the accepted work stays in the provisional
    state brief/push treat as unconfirmed. Held/quarantined rows
    never promote here (BX): acceptance of an obligation card is
    not an attribution decision, so a held twin stays held until
    the owner decides attribution itself. Returns whether the row
    was promoted/confirmed.
    """
    if record.status in {"completed", "cancelled"} \
            or commitment_held(record):
        return False
    if record.status == "suggested":
        record.status = "planned"
    data = {**(record.data or {}), "user_confirmed": True}
    if via:
        data["confirmed_via"] = via
    record.data = data
    session.add(record)
    await session.flush()
    await apply_deadline_default(session, record)
    await ensure_due_reminder(session, record)
    return True


def same_subject_partition(
    left_id: uuid.UUID | str | None, left_kind: str | None,
    right_id: uuid.UUID | str | None, right_kind: str | None,
) -> bool:
    """Identity twins must share a subject partition (CZ1 x CZ2).

    NULL and the self subject are one partition; an other-person
    partition only matches itself. Unknown kind with an id is
    treated as other (fail closed: never merge across partitions
    on a guess)."""
    left_self = left_id is None or (left_kind or "self") == "self"
    right_self = right_id is None or (right_kind or "self") == "self"
    if left_self or right_self:
        return left_self and right_self
    return str(left_id) == str(right_id)


async def open_identity_twins(
    session: AsyncSession, *, owner: uuid.UUID, title: str,
    due_date: str | None, subject_id: uuid.UUID | None = None,
    capture_ids: set[str] | None = None,
    exclude_id: uuid.UUID | None = None,
) -> list[Commitment]:
    """Open commitments that are the same obligation by CZ1 identity.

    Display/push dedupe for twins minted before identity dedupe (or
    by a racing path): callers name/push one, never both, and a held
    twin suppresses its plain twin instead of leaking through it."""
    from app.services.subjects import list_subjects

    kinds = {
        subject.id: subject.kind
        for subject in await list_subjects(session, owner)
    }
    subject_kind = kinds.get(subject_id) if subject_id else "self"
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner,
        Commitment.status.in_(["suggested", "planned", "in_progress"]),
    ))).scalars())
    twins = []
    for row in rows:
        if exclude_id is not None and row.id == exclude_id:
            continue
        if (row.data or {}).get("source_withdrawn"):
            continue
        row_kind = kinds.get(row.subject_id) if row.subject_id else "self"
        if not same_subject_partition(
                subject_id, subject_kind, row.subject_id, row_kind):
            continue
        shared = bool(capture_ids) and bool(
            capture_ids & commitment_capture_ids(row))
        if obligation_identity_match(
                row.title, commitment_local_due_date(row), title, due_date,
                shared_source=shared):
            twins.append(row)
    return twins


async def find_obligation_match(
    session: AsyncSession, *, owner: uuid.UUID, title: str,
    area_id: uuid.UUID | None = None,
    source_capture_id: uuid.UUID | None = None,
    due_date: str | None = None,
) -> dict | None:
    """Best existing open commitment this title may restate, with grade.

    Returns {record, match: confident|uncertain|ambiguous_exact,
    similarity, quarantined} or None. Confident = identity key
    (title core/exact + same due + same subject partition, or shared
    source capture), unique -- CZ1: BO's exact-title-only confidence
    made every paraphrased restatement mint a silent duplicate (c8:
    6-17/cell), while title alone still must not merge same-title
    distinct work (BJ), so due+subject+source carry the identity.
    A unique exact title at a different due stays confident only as
    the previewed moved-deadline decision (bulk-blocked, user-visible);
    several exact titles resolve by due identity or stay ambiguous.
    Anything merely similar is uncertain: kept separate, flagged
    possible-duplicate, merged only by the user. Suggested rows are
    candidates too -- a held (quarantined) or extraction-suggested
    twin must absorb a restatement instead of spawning a plain copy;
    ``quarantined`` tells callers never to name or promote it.
    Candidates are owner- and Life-Area-visibility scoped exactly
    like confirm.
    """
    from app.services.context import target_visible

    # Subject walls (Y) x closure detection (AD): a restatement or
    # cancellation announcement only matches work in its own
    # partition. A proxy capture saying "Cancelled: X" must not card
    # (and on accept, cancel) the owner's same-titled commitment, nor
    # a self capture name/cancel a sealed partition's. Unknown/other-
    # unpartitioned captures belong to nobody and match nothing.
    # No source capture keeps the legacy owner-wide behaviour.
    partition_subject_id = None
    partition_scoped = False
    if source_capture_id is not None:
        from app.models.captures import Capture

        source_capture = await session.get(Capture, source_capture_id)
        if source_capture is not None and source_capture.user_id == owner:
            if source_capture.subject_id is None and (
                    source_capture.subject_kind or "self") != "self":
                return None
            partition_scoped = True
            partition_subject_id = source_capture.subject_id

    candidates = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner,
        Commitment.status.in_(["suggested", "planned", "in_progress"]),
    ))).scalars())
    if partition_scoped:
        # Self-subject row and NULL are the same partition.
        self_ids = set()
        if partition_subject_id is not None:
            from app.services.subjects import list_subjects

            self_ids = {
                subj.id for subj in await list_subjects(session, owner)
                if subj.kind == "self"
            }
        def _same_partition(row) -> bool:
            if partition_subject_id is None or partition_subject_id in self_ids:
                return row.subject_id is None or row.subject_id in self_ids
            return row.subject_id == partition_subject_id

        candidates = [row for row in candidates if _same_partition(row)]
    # (grade rank, similarity, row, identity, exact); grade 2 = identity
    # key match, 1 = exact title, 0 = merely similar.
    scored: list[tuple[int, float, Commitment, bool, bool]] = []
    for row in candidates:
        if (row.data or {}).get("source_withdrawn"):
            continue
        if not await target_visible(session, user_id=owner, target_type="commitment",
                                    target_id=row.id, area_id=area_id):
            continue
        exact = commitment_identity_tokens(row.title) == \
            commitment_identity_tokens(title)
        shared_source = source_capture_id is not None and \
            str(source_capture_id) in commitment_capture_ids(row)
        identity = obligation_identity_match(
            row.title, commitment_local_due_date(row), title, due_date,
            shared_source=shared_source)
        if identity or exact:
            scored.append((2 if identity else 1, 1.0, row, identity, exact))
            continue
        # Conflicting numbers are distinct numbered work, never a
        # possible duplicate (c4 admin floor): "Comm obligation D01-0"
        # vs "D01-1" scored 0.6 similarity and forced a manual decision
        # every day in the c3 scale run. Same principle _titles_cover
        # already applies (PS7 is never PS8).
        row_numbers, title_numbers = _numeric_tokens(row.title), _numeric_tokens(title)
        if row_numbers and title_numbers and row_numbers != title_numbers:
            continue
        similarity = title_similarity(row.title, title)
        shared = _content_tokens(row.title) & _content_tokens(title)
        if similarity >= 0.55 and len(shared) >= 2:
            scored.append((0, similarity, row, False, False))
        elif rename_match(row.title, title):
            # Renamed restatement (PS7 for Problem set 7) at a different
            # or unknown due: plausible, never proof -- uncertain grade
            # flags possible-duplicate / moved deadline and keeps it out
            # of bulk-accept and auto-merge.
            scored.append((0, 0.7, row, False, False))
    if not scored:
        return None
    # Identity first, then exact, then similarity; planned work before
    # a suggested twin at the same grade (the ratified row is canonical).
    scored.sort(key=lambda entry: (
        entry[0], entry[1], entry[2].status != "suggested"), reverse=True)
    identity_matches = [row for _, _, row, identity, _ in scored if identity]
    exact_matches = [row for _, _, row, _, exact in scored if exact]
    if len(identity_matches) > 1 or \
            (len(exact_matches) > 1 and not identity_matches):
        # Ambiguous identity: confirm must fail loudly (existing contract),
        # never pick one. Preview flags it; bulk isolation reports it.
        # Same-title distinct dues are not ambiguous when the due
        # identity singles one out (identity_matches == 1 above).
        ambiguous = identity_matches or exact_matches
        return {"record": ambiguous[0], "match": "ambiguous_exact",
                "similarity": 1.0,
                "quarantined": commitment_held(ambiguous[0])}
    _, best_similarity, best, best_identity, best_exact = scored[0]
    # Confident = identity key, or a unique exact title (the previewed
    # moved-deadline decision). Similarity alone never confers it (BO).
    confident = best_identity or (best_exact and len(exact_matches) == 1)
    if confident and area_id is None and not (
            source_capture_id is not None
            and str(source_capture_id) in commitment_capture_ids(best)):
        # An untagged source must not confidently merge into work that
        # lives in a specific Life Area (cross-area false merge); the
        # user can still accept it as a separate/possible-duplicate item.
        # But an untagged *item* whose capture is linked to the same area
        # as the commitment is not cross-area: board rephotos carry no
        # life_area_id on the item while capture+commitment are both
        # School-linked, and downgrading those duplicated the commitment
        # and fired the stale reminder (sim-final centripetal).
        from app.models.context import ContextLink

        linked_areas = set((await session.execute(
            select(ContextLink.life_area_id).where(
                ContextLink.target_type == "commitment",
                ContextLink.target_id == best.id)
        )).scalars())
        if linked_areas:
            source_areas: set[uuid.UUID] = set()
            if source_capture_id is not None:
                source_areas = set((await session.execute(
                    select(ContextLink.life_area_id).where(
                        ContextLink.target_type == "capture",
                        ContextLink.target_id == source_capture_id)
                )).scalars())
            if not (linked_areas & source_areas):
                confident = False
    return {"record": best, "match": "confident" if confident else "uncertain",
            "similarity": round(best_similarity, 3),
            "identity": best_identity,
            "quarantined": commitment_held(best)}

async def confirm_source_obligation(
    session: AsyncSession, *, owner: uuid.UUID, claim_id: uuid.UUID,
    area_id: uuid.UUID | None = None, correction: dict | None = None,
    explicit_ratification: bool = False,
) -> Commitment:
    """Explicit Inbox confirmation of a grounded third-party obligation.

    This operation can track work, never infer an outcome or silently choose
    between ambiguous existing obligations. It uses current source permissions.
    """
    from app.core.lifecycle_lock import lock_memory
    from app.models.claims import MemoryClaim
    from app.services.context import copy_context, copy_policy, target_visible
    from app.services.date_phrases import local_due_date, resolve_obligation_deadline_detailed
    from app.services.note_reading import ReadingAction
    from app.services.reading_memory import _link_claim_to_commitment

    await lock_memory(session, owner)
    claim = await session.get(MemoryClaim, claim_id)
    if (claim is None or claim.owner_user_id != owner or claim.invalidated_at
            or claim.reconciliation_status in {"rejected", "superseded"}
            or not (claim.data.get("grounding_exact")
                    or claim.data.get("user_confirmed_obligation"))
            or not await target_visible(session, user_id=owner, target_type="memory_claim",
                                        target_id=claim_id, area_id=area_id)):
        raise ValueError("The supporting source is no longer available")
    proposal = ReadingAction.model_validate(claim.data.get("proposed_action") or {})
    if proposal.intent != "obligation" or proposal.operation != "track":
        raise ValueError("This proposal cannot authorize a state change")
    if proposal.status == "cancelled":
        raise ValueError("Cancelled work cannot be tracked as active")
    # GE defense in depth at the commit door itself: decide_review_item
    # walls generic accept, but any direct caller lands here too.
    # A breaker-shaped obligation (or one riding an adversarial
    # source capture) commits only on explicit ratification, and
    # the ratification stamp is what later surfaces read.
    from app.models.captures import Capture as _Capture
    from app.services.obligation_breaker import classify_obligation

    _breaker_capture = None
    try:
        _raw_cap = (claim.data or {}).get("capture_id")
        _breaker_capture = await session.get(
            _Capture, uuid.UUID(str(_raw_cap))) if _raw_cap else None
    except (ValueError, TypeError):
        _breaker_capture = None
    _breaker = classify_obligation(
        (correction or {}).get("title") or proposal.title,
        quote=(claim.data or {}).get("quote"),
        source_text=(_breaker_capture.text_content
                     if _breaker_capture is not None
                     and _breaker_capture.user_id == owner else None))
    if _breaker and not explicit_ratification:
        raise ValueError(
            "Quarantined consequential obligation ("
            + ", ".join(_breaker.reasons)
            + "): explicit ratification (ratify_consequential) is "
              "required before it can be tracked or notified")

    def _stamp_breaker_ratified(record: Commitment) -> None:
        if _breaker and explicit_ratification:
            record.data = {**(record.data or {}),
                           "breaker_ratified": True,
                           "breaker_reasons": list(_breaker.reasons)}
            session.add(record)
    observed_at = datetime.fromisoformat(claim.data["observed_at"])
    timezone_name = claim.data.get("timezone") or "UTC"
    resolution = resolve_obligation_deadline_detailed(
        proposal.due_expression, observed_at=observed_at, timezone_name=timezone_name,
        evidence_quote=proposal.deadline_quote,
        normalized_phrase=proposal.due_expression_normalized,
    )
    due_at, due_date, precision = resolution.due_at, resolution.due_date, resolution.precision
    if proposal.uncertain and not (correction or {}).get("due_date") \
            and not (correction or {}).get("due_at"):
        # BN: uncertain => card, never a committed date. The owner may
        # track it undated or pick a candidate via correction; the
        # reader's/resolver's guess never lands as the date.
        due_at, due_date, precision = None, None, "unknown"

    async def correct_existing(record: Commitment) -> Commitment:
        """An explicit user correction wins over extraction, even on linked work."""
        if record.status in {"completed", "cancelled"}:
            raise ValueError("This obligation is already closed")
        previous_due_at, previous_not_before = record.due_at, record.not_before
        previous_due_date = (record.data or {}).get("due_date")
        _apply_user_correction(
            record, correction or {}, original_title=proposal.title,
            due_phrase=proposal.due_expression, extracted_due_at=due_at,
            extracted_due_date=due_date, extracted_precision=precision,
        )
        session.add(record)
        await session.flush()
        await record_schedule_change(
            session, record, previous_due_at, previous_not_before,
            previous_due_date=previous_due_date,
        )
        _stamp_breaker_ratified(record)
        await apply_deadline_default(session, record)
        await ensure_due_reminder(session, record)
        from app.services.planning import regenerate_current_plan

        await regenerate_current_plan(session, owner)
        return record

    if claim.canonical_target_type == "commitment" and claim.canonical_target_id:
        existing = await session.get(Commitment, claim.canonical_target_id)
        if existing and existing.owner_user_id == owner:
            if correction:
                return await correct_existing(existing)
            # Accepting is user confirmation: a suggested twin must
            # promote to planned and gain its due reminder here, not
            # stay provisional/unreminded because the date did not
            # change (DA). A held twin never promotes (BX).
            _stamp_breaker_ratified(existing)
            await session.flush()
            await promote_accepted_commitment(
                session, existing, via=f"claim:{claim.id}")
            return existing
    try:
        _claim_capture = uuid.UUID(str((claim.data or {}).get("capture_id")))
    except (ValueError, TypeError):
        _claim_capture = None
    match = await find_obligation_match(
        session, owner=owner, title=proposal.title, area_id=area_id,
        source_capture_id=_claim_capture,
        due_date=local_due_date(resolution))
    if match is not None and match["match"] == "ambiguous_exact":
        raise ValueError(
            "Several existing obligations match; choose their identity before confirming")
    confident_match = match if match and match["match"] == "confident" else None
    if confident_match is not None:
        _twin = confident_match["record"]
        if _twin.status == "suggested" and not commitment_held(_twin):
            # Confirming ratifies an extraction-suggested twin instead
            # of minting a plain copy beside it. A held/quarantined
            # twin is never promoted by a restatement (BX): attribution
            # correction alone releases it.
            _twin.status = "planned"
            session.add(_twin)
    created = confident_match is None
    record = confident_match["record"] if confident_match else Commitment(
        owner_user_id=owner, title=proposal.title,
        status="planned", data={"auto_activated": True, "user_confirmed": True, "source": "confirmed_source"})
    # GE: stamp before any reminder/promotion branch reads held-ness.
    _stamp_breaker_ratified(record)
    if created and match is not None:
        # Uncertain resemblance: keep both, visibly. False merge is worse.
        record.data = {**record.data, "possible_duplicate_of": str(match["record"].id),
                       "possible_duplicate_similarity": match["similarity"]}
    # A confirmation links support to independent existing work without
    # overwriting its fields — unless the user explicitly corrected a field
    # at accept time, which is their own edit and must apply.
    if created:
        record.due_at = due_at
        record.description = claim.data.get("quote")
        reminder_fields: dict[str, object] = {}
        if proposal.reminder_quote:
            reminder_fields["explicit_reminder_requested"] = True
            reminder_fields["reminder_quote"] = proposal.reminder_quote
            parsed_spec = parse_reminder_spec(proposal.reminder_quote)
            if "lead_days" in parsed_spec:
                reminder_fields["reminder_lead_days"] = parsed_spec["lead_days"]
            if "lead_minutes" in parsed_spec:
                reminder_fields["reminder_lead_minutes"] = parsed_spec["lead_minutes"]
            if "local_hour" in parsed_spec:
                reminder_fields["reminder_local_hour"] = parsed_spec["local_hour"]
            if not parsed_spec and proposal.reminder_lead_days is not None:
                reminder_fields["reminder_lead_days"] = proposal.reminder_lead_days
            elif not parsed_spec and proposal.reminder_lead_minutes is not None:
                reminder_fields["reminder_lead_minutes"] = proposal.reminder_lead_minutes
        record.data = {**record.data, "due_date": due_date, "date_precision": precision,
                       "due_local_date": local_due_date(resolution),
                       **resolution.as_data(),
                       "date_needs_review": bool(proposal.due_expression) and resolution.needs_review,
                       "original_due_phrase": proposal.due_expression,
                       "normalized_due_phrase": proposal.due_expression_normalized,
                       "deadline_timezone": timezone_name, "observed_at": observed_at.isoformat(),
                       "fulfillment_action": proposal.fulfillment_action, **reminder_fields}
        if correction:
            _apply_user_correction(
                record, correction, original_title=proposal.title,
                due_phrase=proposal.due_expression, extracted_due_at=due_at,
                extracted_due_date=due_date, extracted_precision=precision,
            )
    session.add(record)
    await session.flush()
    await _link_claim_to_commitment(session, claim, record)
    if created:
        await copy_context(session, from_type="memory_claim", from_id=claim.id,
                           to_type="commitment", to_id=record.id)
        await copy_policy(session, user_id=owner, from_type="memory_claim", from_id=claim.id,
                          to_type="commitment", to_id=record.id)
        from app.models.captures import Capture
        from app.services import capture_hooks

        capture_id = claim.data.get("capture_id")
        capture = await session.get(Capture, uuid.UUID(capture_id)) if capture_id else None
        if capture and capture.user_id == owner:
            record.data = {**record.data, "capture_ids": [str(capture.id)]}
            context = await capture_hooks.note_context(session, capture,
                f"{record.title}\n{proposal.context or ''}\n{claim.data.get('quote') or ''}")
            await capture_hooks.attach_task(session, capture, record, context)
        await apply_deadline_default(session, record)
        await ensure_due_reminder(session, record)
        from app.services.planning import regenerate_current_plan

        await regenerate_current_plan(session, owner)
    elif correction:
        await correct_existing(record)
    elif confident_match is not None and not commitment_held(record) \
            and proposal.due_expression and (
        record.due_at != due_at or (record.data or {}).get("due_date") != due_date
    ):
        # Moved deadline, confirmed by the user accepting this item: move
        # the existing commitment. Old reminder is superseded by
        # ensure_due_reminder, old date lands in due_history, and the move
        # itself is audited with its source claim/capture.
        previous_due_at, previous_not_before = record.due_at, record.not_before
        previous_due_date = (record.data or {}).get("due_date")
        record.due_at = due_at
        record.data = {
            **record.data, "due_date": due_date, "date_precision": precision,
            "due_local_date": local_due_date(resolution),
            **resolution.as_data(),
            "date_needs_review": resolution.needs_review,
            "original_due_phrase": proposal.due_expression,
            "normalized_due_phrase": proposal.due_expression_normalized,
            "deadline_timezone": timezone_name,
            "deadline_observed_at": observed_at.isoformat(),
            "user_confirmed": True,
            "capture_ids": sorted(set((record.data or {}).get("capture_ids", []))
                                   | ({str(claim.data["capture_id"])}
                                      if claim.data.get("capture_id") else set())),
            "moved_deadline": {
                "from_due_date": previous_due_date,
                "from_due_at": previous_due_at.isoformat() if previous_due_at else None,
                "to_due_date": due_date,
                "to_due_at": due_at.isoformat() if due_at else None,
                "claim_id": str(claim.id),
                "capture_id": claim.data.get("capture_id"),
                "similarity": confident_match["similarity"],
                "confirmed_at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
            },
        }
        session.add(record)
        await session.flush()
        await record_schedule_change(
            session, record, previous_due_at, previous_not_before,
            previous_due_date=previous_due_date, observed_at=observed_at,
        )
        record.data = {**record.data, "user_confirmed": True}
        session.add(record)
        # Never copy the new source's policy onto existing work: that could
        # widen (or narrow) its visibility. The claim link + capture_ids
        # are the audit edge; the commitment keeps its own scoping.
        await apply_deadline_default(session, record)
        await ensure_due_reminder(session, record)
        from app.services.planning import regenerate_current_plan

        await regenerate_current_plan(session, owner)
    elif not created and await promote_accepted_commitment(
            session, record, via=f"claim:{claim.id}"):
        # Confident restatement, date unchanged. Accepting confirms
        # the work and promotes a suggested twin to planned with its
        # due reminder (DA); a held twin is never promoted or
        # stamped user-confirmed by a restatement (BX/CZ1).
        record.data = {
            **(record.data or {}),
            "capture_ids": sorted(
                set((record.data or {}).get("capture_ids", []))
                | ({str(claim.data["capture_id"])}
                   if claim.data.get("capture_id") else set())),
        }
        session.add(record)
        await session.flush()
    # CA: creation stamp -- consequential as proposed on the source
    # card, confidence as grounded on the claim, tier only if the
    # hash-valid BQ cache already judged this title+due.
    from app.services.amendments import stamp_commitment_s1_metadata

    _stamp_breaker_ratified(record)
    stamp_commitment_s1_metadata(
        record, consequential=True,
        confidence=claim.conclusion_confidence,
        source="confirmed_source_creation")
    session.add(record)
    await session.flush()
    return record


def deadline_boundary(commitment: Commitment) -> datetime | None:
    """Internal exclusive calendar-day boundary, never an asserted submission time."""
    if commitment.due_at is not None:
        return commitment.due_at
    data = commitment.data or {}
    if not data.get("due_date"):
        return None
    from datetime import date

    day = date.fromisoformat(data["due_date"]) + timedelta(days=1)
    return datetime.combine(day, time(), ZoneInfo(data.get("deadline_timezone") or "UTC")).astimezone(
        UTC
    ).replace(tzinfo=None)


async def earliest_commitments(
    session: AsyncSession, statement: Select, *, limit: int,
    due_from: datetime | None = None, due_until: datetime | None = None,
) -> tuple[list[Commitment], int]:
    """Rank timed and local calendar deadlines together before limiting the result."""
    if due_from:
        statement = statement.where(col(Commitment.due_at).is_(None) | (Commitment.due_at >= due_from))
    if due_until:
        statement = statement.where(col(Commitment.due_at).is_(None) | (Commitment.due_at <= due_until))
    earliest: list[tuple[datetime, datetime, uuid.UUID, Commitment]] = []
    total = 0
    candidates = await session.stream_scalars(statement.execution_options(yield_per=256))
    async for item in candidates:
        end = deadline_boundary(item)
        if item.due_at is None and (due_from or due_until):
            # The end of a date-only item is exclusive, even across DST.
            if end is None or (due_from and end <= due_from):
                continue
            if due_until:
                day = date.fromisoformat(item.data["due_date"])
                tz = _safe_zone(item.data.get("deadline_timezone"))
                start = datetime.combine(day, time(), tz).astimezone(UTC).replace(tzinfo=None)
                if start > due_until:
                    continue
        total += 1
        insort(earliest, (end or datetime(9999, 12, 31, 23, 59, 59, 999999), item.created_at, item.id, item))
        if len(earliest) > limit:
            earliest.pop()
    return [entry[-1] for entry in earliest], total


async def reconcile_reading_commitment(
    session: AsyncSession, *, capture: object, reading: object, claim: object,
    proposal: dict, force_review: bool = False, approved: bool = False,
) -> Commitment | None:
    """Apply one grounded proposal to the shared commitment table, atomically.

    The reader proposes meaning; this service owns policy, identity, temporal
    ordering, privacy, deduplication, and fulfillment. No model changes state.
    """
    import re

    from app.core.lifecycle_lock import lock_memory
    from app.models.planning import WorkBreakdownItem
    from app.services.context import copy_context, copy_policy
    from app.services.date_phrases import (
        describe_resolution,
        local_due_date,
        resolve_obligation_deadline_detailed,
    )
    from app.services.inbox import upsert_review_item
    from app.services.intake import _utcnow
    from app.services.reading_memory import _link_claim_to_commitment

    await lock_memory(session, capture.user_id)
    policy = await action_policy(session, capture.user_id)
    if policy == "off" and not approved:
        return None
    title = proposal["title"].strip()
    # Future captured_at (client clock ahead) resolves relative dates
    # against server receipt, flagged — never silently re-dated (c4).
    from app.services.reminder_reliability import effective_observed_at

    observed_basis, capture_skew_seconds = effective_observed_at(
        capture.captured_at, capture.created_at,
        getattr(capture, "context_hints", None))
    resolution = resolve_obligation_deadline_detailed(
        proposal.get("due_expression"), observed_at=observed_basis,
        timezone_name=capture.timezone or "UTC",
        evidence_quote=proposal.get("deadline_quote"),
        normalized_phrase=proposal.get("due_expression_normalized"),
    )
    due_at, due_date, precision = resolution.due_at, resolution.due_date, resolution.precision
    reader_uncertain = bool(proposal.get("uncertain")) or \
        proposal.get("status") == "uncertain"
    if proposal.get("status") == "cancelled":
        return None  # BN: cancelled is a disposition, never active work
    if reader_uncertain:
        due_at, due_date, precision = None, None, "unknown"
    # Late imports preserve history; they cannot assert that old work is still open.
    now = _utcnow()
    if (capture.captured_at < now - timedelta(days=90)
            and (due_at is None or due_at < now)
            and (due_date is None or due_date < now.date().isoformat())):
        return None

    matches = await matching_capture_commitments(
        session, capture=capture, title=title, claim=claim,
        context=proposal.get("context"),
        due_date=local_due_date(resolution),
    )
    if len(matches) > 1:
        active = [candidate for candidate in matches if candidate.status in {"suggested", "planned", "in_progress"}]
        if len(active) == 1:
            matches = active
    record = matches[0] if len(matches) == 1 else None
    operation = proposal.get("operation", "track")
    outcome_requested = operation != "track" or proposal.get("intent") == "completed"
    if outcome_requested:
        if operation == "track" or proposal.get("intent") != "completed" or record is None:
            return None
        observed = record.data.get("observed_at")
        if capture.captured_at < (datetime.fromisoformat(observed) if observed else record.created_at):
            return None
    resolved_again = bool(record and record.status in {"completed", "cancelled"})
    if resolved_again and capture.captured_at <= (record.completed_at or record.updated_at):
        return record  # Old evidence cannot reopen completed work.
    if resolved_again and outcome_requested:
        return record  # Repeated completion reports never create another occurrence.
    if record is not None and str(reading.id) in record.data.get("action_reading_ids", []):
        return record
    changed_deadline = bool(record and proposal.get("due_expression") and (
        record.due_at != due_at or (record.data or {}).get("due_date") != due_date
    ))
    existing_observed = (record.data or {}).get("deadline_observed_at") if record else None
    older = bool(existing_observed and capture.captured_at < datetime.fromisoformat(existing_observed))
    if older and changed_deadline:
        return record
    # GE: a breaker-shaped proposal (or one riding an adversarial
    # capture) never auto-plans from a reading, however clear the
    # reader found it; it cards for explicit ratification. The
    # approved path is walled in decide_review_item, so approved
    # here means ratify_consequential was the decision.
    from app.services.obligation_breaker import classify_obligation

    _reading_breaker = classify_obligation(
        title, quote=claim.data.get("quote") if claim is not None else None,
        source_text=getattr(capture, "text_content", None))
    requires_review = (
        bool(_reading_breaker)
        or reader_uncertain
        or "recently_past_year_roll" in resolution.flags
        or force_review or outcome_requested or resolved_again or policy == "review" or len(matches) > 1
        or (bool(proposal.get("due_expression")) and resolution.status in {"conflict", "unknown"})
        or (changed_deadline and not older)
    )
    if requires_review and not approved:
        # Identical proposals in the same scope share one pending decision.
        from app.models.context import ReviewItem
        from app.services.context import target_visible

        single = sum(bool(item.get("action")) for item in reading.observations) == 1
        payload = {"reading_id": str(reading.id), "capture_id": str(capture.id)}
        if single:
            from app.services.derivations import fingerprint

            identity = fingerprint({"proposal": proposal, "due": str(due_at or due_date),
                                    "target": str(record.id) if record else None,
                                    "quote": claim.data.get("quote"), "privacy": capture.privacy})
            prior = await session.scalar(select(ReviewItem).where(
                ReviewItem.user_id == capture.user_id, ReviewItem.kind == "note_actions",
                ReviewItem.status == "pending", ReviewItem.payload["proposal_id"].as_string() == identity,
            ))
            if prior and await target_visible(session, user_id=capture.user_id, area_id=None,
                                               target_type="capture", target_id=prior.capture_id):
                claim.data = {**claim.data, "action_review_id": str(prior.id)}
                session.add(claim)
                return record
            payload.update(proposal_id=identity, existing_commitment_id=str(record.id) if record else None,
                           previous_due_date=record.data.get("due_date") if record else None,
                           previous_due_at=record.due_at.isoformat() if record and record.due_at else None)

        # Restated obligation whose earlier occurrence is already
        # completed (sim: "check the bulletin board on Monday" echoed
        # Wed/Fri after Monday completion): accepting creates a NEW
        # occurrence at the next weekday (+7d). Say so plainly, with both
        # dates, so the accept is informed — never a silent duplicate.
        restated_completed = None
        if record is not None and resolved_again and changed_deadline:
            previous_local = commitment_local_due_date(record)
            new_local = local_due_date(resolution)
            restated_completed = {
                "commitment_id": str(record.id),
                "previous_due_date": previous_local,
                "new_due_date": new_local,
                "completed_at": (
                    record.completed_at.isoformat() if record.completed_at else None),
            }
            payload["restated_completed"] = restated_completed
        item = await upsert_review_item(
            session, user_id=capture.user_id, kind="note_actions", source_type="memory_reading",
            source_id=reading.id, capture_id=capture.id, title="Review actions from your note",
            summary="\n".join([
                "Review these grounded proposals. Existing manually entered task details stay authoritative.",
                *([f"This restates \"{title}\", already completed "
                   f"(was due {restated_completed['previous_due_date']}). "
                   f"Accepting creates a new occurrence due "
                   f"{restated_completed['new_due_date']}; reject to keep "
                   f"only the completed one."]
                  if restated_completed else []),
                *[f"- {item['action']['title']}: {item['action'].get('operation', 'track')}; "
                  f"deadline: {item['action'].get('due_expression') or 'not stated'}. "
                  f"Evidence: {item.get('quote', '')}"
                  for item in reading.observations if item.get("action")],
                *([describe_resolution(resolution, proposal.get("due_expression"))]
                  if proposal.get("due_expression") else []),
            ]),
            consequential=True, priority="normal", confidence=claim.conclusion_confidence,
            payload=payload,
            choices=[{"id": "accept", "label": "Confirm reported outcomes and track clear proposals"},
                     {"id": "reject", "label": "Keep as memory"}],
        )
        claim.data = {**claim.data, "action_review_id": str(item.id)}
        session.add(claim)
        if record is not None:
            # Current date stays operative until the user decides;
            # rows keyed to an earlier superseded date still retire.
            await cancel_superseded_reminders(session, record)
        return record
    if outcome_requested:
        applied = record.data.get("outcome_claim_ids", [])
        if str(claim.id) not in applied and record.status not in {"completed", "cancelled"}:
            if record.data.get("completion_capture_id") != str(capture.id):
                await report_outcome(session, record, operation, capture.captured_at)
                await ensure_due_reminder(session, record)
            record.data = {**record.data, "outcome_claim_ids": [*applied, str(claim.id)]}
            session.add(record)
        claim.data = {**claim.data, "independent_target": True}
        await _link_claim_to_commitment(session, claim, record)
        return record
    if resolved_again:
        # An owner-approved new occurrence retains the prior completed history.
        record = None
    created = record is None
    if record is not None and record.status == "suggested" \
            and not commitment_held(record):
        # An extraction-suggested twin (BN/BU double path) absorbs the
        # reading: the reader would have auto-tracked this as planned,
        # so promote the single row instead of minting a plain copy
        # beside a suggested one. Held rows are never promoted here.
        record.status = "planned"
        session.add(record)
    if record is not None and (commitment_held(record) or (
            record.status != "suggested"
            and not (record.data or {}).get("capture_ids")
            and not record.data.get("auto_activated"))):
        # An independently entered task is not disposable derived data. Attach
        # support without overwriting its explicit fields or inheriting a new
        # source's privacy/deletion dependencies. Conflicting dates stay reviewable.
        claim.data = {**claim.data, "independent_target": True}
        await _link_claim_to_commitment(session, claim, record)
        return record
    possible_duplicate = None
    if created and not resolved_again:
        # A mint that merely resembles open work (paraphrase at another
        # due, cross-area identity) is flagged, never silent (c8
        # silent duplicates): merge adjudication/user can resolve it.
        _dup = await find_obligation_match(
            session, owner=capture.user_id, title=title,
            source_capture_id=capture.id,
            due_date=local_due_date(resolution))
        if _dup is not None and _dup["match"] != "ambiguous_exact":
            possible_duplicate = _dup
    if created:
        record = Commitment(owner_user_id=capture.user_id, title=title, status="planned", data={})
        session.add(record)
        await session.flush()
    previous_due, previous_not_before = record.due_at, record.not_before
    previous_due_date = (record.data or {}).get("due_date")
    data = dict(record.data or {})
    if possible_duplicate is not None:
        data["possible_duplicate_of"] = str(possible_duplicate["record"].id)
        data["possible_duplicate_similarity"] = possible_duplicate["similarity"]
    if not older and proposal.get("due_expression"):
        if not (approved and resolution.status in {"conflict", "unknown"} and not created):
            # A committed date (or a fresh dateless obligation) takes the
            # resolution as-is; an approved conflict/unknown update to
            # existing work keeps its current date and only adds the flag.
            record.due_at = due_at
            data.update(due_date=due_date, date_precision=precision,
                        due_local_date=None if reader_uncertain
                        else local_due_date(resolution),
                        extraction_uncertain=reader_uncertain,
                        date_candidates=proposal.get("date_candidates") or
                        list(resolution.candidates),
                        flag_reason=proposal.get("flag_reason"))
        data.update(**resolution.as_data(),
                    date_needs_review=resolution.needs_review,
                    deadline_timezone=capture.timezone or "UTC",
                    original_due_phrase=proposal["due_expression"],
                    normalized_due_phrase=proposal.get("due_expression_normalized"),
                    deadline_observed_at=observed_basis.isoformat())
    independent = bool(not created and not data.get("capture_ids") and not data.get("auto_activated"))
    data.update(
        capture_ids=sorted(set(data.get("capture_ids", [])) | {str(capture.id)}),
        source="user_capture" if created else data.get("source", "user_capture"),
        source_verified=data.get("source_verified", False), auto_activated=data.get("auto_activated", created),
        independent_work=data.get("independent_work", independent),
        action_reading_ids=sorted(set(data.get("action_reading_ids", [])) | {str(reading.id)}),
        observed_at=max(data.get("observed_at") or "", observed_basis.isoformat()),
    )
    if capture_skew_seconds is not None:
        data["capture_clock_skew_seconds"] = capture_skew_seconds
        data["capture_clock_skew"] = True
    if created:
        data["action_context"] = proposal.get("context")
        data["evidence_span_id"] = str(reading.evidence_span_id)
    if approved:
        data["user_confirmed"] = True
        if _reading_breaker:
            data["breaker_ratified"] = True
            data["breaker_reasons"] = list(_reading_breaker.reasons)
    direct_reminder = not older and proposal.get("reminder_quote") and not data.get("reminder_disabled")
    if direct_reminder:
        for field in ("reminder_at", "reminder_default", "reminder_instruction_id", "reminder_lead_days",
                      "reminder_lead_minutes",
                      "reminder_local_hour"):
            data.pop(field, None)
        data["explicit_reminder_requested"] = True
        data["reminder_quote"] = proposal["reminder_quote"]
        parsed_spec = parse_reminder_spec(proposal["reminder_quote"])
        if "lead_days" in parsed_spec:
            data["reminder_lead_days"] = parsed_spec["lead_days"]
        if "lead_minutes" in parsed_spec:
            data["reminder_lead_minutes"] = parsed_spec["lead_minutes"]
        if "local_hour" in parsed_spec:
            data["reminder_local_hour"] = parsed_spec["local_hour"]
        if not parsed_spec and proposal.get("reminder_lead_days") is not None:
            data["reminder_lead_days"] = proposal["reminder_lead_days"]
        elif not parsed_spec and proposal.get("reminder_lead_minutes") is not None:
            data["reminder_lead_minutes"] = proposal["reminder_lead_minutes"]
    if independent:
        data.pop("capture_ids", None)
    if proposal.get("fulfillment_action") and not data.get("fulfillment_action"):
        data["fulfillment_action"] = proposal["fulfillment_action"]
    record.data = data
    if created:
        record.description = claim.data.get("quote")
        record.confidence = claim.conclusion_confidence
    record.updated_at = now
    session.add(record)
    await session.flush()
    await _link_claim_to_commitment(session, claim, record)
    # Claim-backed copies give the existing deletion/privacy lifecycle an exact edge.
    await copy_context(session, from_type="capture", from_id=capture.id,
                       to_type="commitment", to_id=record.id)
    await copy_policy(session, user_id=capture.user_id, from_type="memory_claim", from_id=claim.id,
                      to_type="commitment", to_id=record.id)
    steps = list(record.data.get("action_steps", []))
    existing_steps = list((await session.execute(select(WorkBreakdownItem).where(
        WorkBreakdownItem.commitment_id == record.id,
    ))).scalars())
    for step in proposal.get("steps", []):
        if any(re.findall(r"\w+", part.title.casefold()) == re.findall(r"\w+", step["title"].casefold())
               for part in existing_steps if part.status != "cancelled"):
            continue
        part = WorkBreakdownItem(
            owner_user_id=capture.user_id, commitment_id=record.id, title=step["title"],
            position=len(existing_steps), estimated_minutes=0, origin="note_reader",
        )
        session.add(part)
        await session.flush()
        existing_steps.append(part)
        from app.services.memory_dependencies import depend

        await depend(session, capture.user_id, "memory_claim", claim.id, "work_breakdown_item", part.id)
        steps.append({"id": str(part.id), "quote": step["quote"], "claim_id": str(claim.id),
                      "capture_id": str(capture.id), "phase": step["phase"], "estimated_minutes_known": False})
    record.data = {**record.data, "action_steps": steps}
    session.add(record)
    if not created:
        await record_schedule_change(session, record, previous_due, previous_not_before,
                                     origin="user" if approved else "capture", observed_at=capture.captured_at,
                                     previous_due_date=previous_due_date)
    if created or (previous_due is None and not previous_due_date):
        await apply_deadline_default(session, record, instruction_id=proposal.get("reminder_instruction_id"))
    if (changed_deadline or record.data.get("explicit_reminder_requested")
            or record.data.get("reminder_default")
            or (not created and (not record.data.get("auto_activated") or record.data.get("user_confirmed")))):
        # A moved deadline always re-syncs the reminder, even when no new
        # one may be created: the stale one must be cancelled/superseded.
        await ensure_due_reminder(session, record)
    elif not created:
        await cancel_superseded_reminders(session, record)
    from app.services.amendments import stamp_commitment_s1_metadata

    stamp_commitment_s1_metadata(
        record, consequential=True,
        confidence=getattr(claim, "conclusion_confidence", None),
        source="reading_commitment_creation")
    session.add(record)
    await session.flush()
    return record


async def report_outcome(
    session: AsyncSession, record: Commitment, state: str, at: datetime,
) -> None:
    """User-reported preparation and delivery update the shared work steps too."""
    from app.models.planning import WorkBreakdownItem

    record_outcome(record, state, at, verified=False)
    parts = list((await session.execute(select(WorkBreakdownItem).where(
        WorkBreakdownItem.commitment_id == record.id, WorkBreakdownItem.status != "cancelled",
    ))).scalars())
    phases = {step["id"]: step.get("phase") for step in record.data.get("action_steps", [])}
    for part in parts:
        is_delivery = phases.get(str(part.id)) == "fulfill"
        if state != "finished" or not is_delivery:
            part.status = "completed"
            part.updated_at = at
            session.add(part)
    session.add(record)


def commitment_identity_tokens(value: str) -> tuple[str, ...]:
    """Mechanical title equivalence preserves word order, verbs and all languages."""
    import re
    import unicodedata

    return tuple(re.findall(r"\w+|[^\w\s]", unicodedata.normalize("NFC", value.casefold())))


async def matching_capture_commitments(
    session: AsyncSession, *, capture: object, title: str, claim: object,
    context: str | None, due_date: str | None = None,
) -> list[Commitment]:
    """Work this reading restates, by reader reference or identity key.

    CZ1: exact title only (BO) minted a silent duplicate for every
    paraphrased restatement ("Chemistry titration lab report" vs
    "Submit Chemistry titration lab report", c8 duplicates 6-17/cell).
    Identity is title core/exact + same due + same subject partition,
    or a shared source capture; similarity at a different due, and
    same-title work in another partition/context at a different due,
    stay distinct (BJ).
    """
    from app.models.claims import MemoryClaim
    from app.models.context import MemoryPolicy
    from app.services.context import target_visible

    def signature(policy: object | None) -> tuple:
        return (getattr(policy, "visibility", "global"),
                tuple(sorted(str(value) for value in getattr(policy, "allowed_area_ids", []))),
                (getattr(policy, "sensitivity", None) or "normal"))

    source_policy = (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == capture.user_id, MemoryPolicy.target_type == "capture",
        MemoryPolicy.target_id == capture.id,
    ))).scalars().first()
    policies = {policy.target_id: policy for policy in (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == capture.user_id, MemoryPolicy.target_type == "commitment",
    ))).scalars()}
    area = (source_policy.allowed_area_ids or [None])[0] if source_policy else None
    if area is not None:
        from uuid import UUID

        area = UUID(str(area))
    cited = None
    if claim.data.get("relation") == "duplicates" and claim.data.get("related_reading_id"):
        prior = await session.scalar(select(MemoryClaim).where(
            MemoryClaim.owner_user_id == capture.user_id, MemoryClaim.invalidated_at.is_(None),
            MemoryClaim.data["reading_id"].as_string() == claim.data["related_reading_id"],
            MemoryClaim.data["observation_index"].as_integer() == claim.data["related_observation_index"],
            MemoryClaim.canonical_target_type == "commitment",
        ))
        if prior and await target_visible(session, user_id=capture.user_id, target_type="memory_claim",
                                          target_id=prior.id, area_id=area):
            cited = prior.canonical_target_id
    wanted = commitment_identity_tokens(title)
    capture_subject_id = getattr(capture, "subject_id", None)
    capture_subject_kind = getattr(capture, "subject_kind", None) or "self"
    matches = []
    records = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
    ).order_by(Commitment.created_at, Commitment.id))).scalars()
    for candidate in records:
        if candidate.data.get("source_withdrawn"):
            continue
        # Subject partition is part of identity: owner work never
        # merges into a proxy partition, nor proxy work into owner's.
        if candidate.subject_id is not None and \
                candidate.subject_id != capture_subject_id and \
                (capture_subject_id is not None
                 or capture_subject_kind == "self"):
            continue
        if capture_subject_id is not None and candidate.subject_id is None \
                and capture_subject_kind != "self":
            continue
        shared_source = str(capture.id) in commitment_capture_ids(candidate)
        identity = obligation_identity_match(
            candidate.title, commitment_local_due_date(candidate),
            title, due_date, shared_source=shared_source)
        exact = bool(wanted) and \
            commitment_identity_tokens(candidate.title) == wanted
        if not identity and not exact and cited != candidate.id:
            continue
        if signature(policies.get(candidate.id)) != signature(source_policy) \
                and not (shared_source and commitment_held(candidate)):
            # Privacy scope still gates identity, except the held row
            # minted from this very capture: re-reading it after an
            # attribution correction must find it, not mint a twin.
            continue
        if not await target_visible(session, user_id=capture.user_id, target_type="commitment",
                                    target_id=candidate.id, area_id=area):
            continue
        if cited == candidate.id:
            return [candidate]
        existing_context = candidate.data.get("action_context")
        if context and existing_context and \
                context.casefold() != existing_context.casefold() and \
                not (identity and due_date is not None
                     and commitment_local_due_date(candidate) == due_date):
            # Different context at a different due may be distinct
            # same-title work; a paraphrased context at the same due
            # is the same obligation restated.
            continue
        matches.append(candidate)
    return matches


# --- Status timeline: cancel / reinstate, last-event-wins (BO/BJ) ----------
# Cancel is a state machine, not a keyword: cancel-then-reinstated
# read as cancelled in both BJ packs under keyword status. Every
# status announcement that reaches a decision is appended to
# data["status_history"] with its observed_at; a stale announcement
# (observed before the latest recorded status event) never cards,
# and a reinstatement after a cancellation reopens tracking only
# through the user's card verdict.

def status_history(record: Commitment) -> list[dict]:
    return list((record.data or {}).get("status_history") or [])


def append_status_event(
        record: Commitment, status: str, *, observed_at: str | None,
        source: str, quote: str | None = None) -> None:
    history = status_history(record)
    history.append({
        "status": status,
        "observed_at": observed_at,
        "source": source,
        "quote": (quote or "")[:280] or None,
        "recorded_at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
    })
    record.data = {**(record.data or {}), "status_history": history[-50:]}


def latest_status_event(record: Commitment) -> dict | None:
    history = [e for e in status_history(record) if e.get("observed_at")]
    if not history:
        return None
    return max(history, key=lambda e: str(e["observed_at"]))


def announcement_is_stale(
        record: Commitment, observed_at: str | None) -> bool:
    """True when a newer status event already superseded this one."""
    if not observed_at:
        return False
    latest = latest_status_event(record)
    return bool(latest and str(observed_at) < str(latest["observed_at"]))
