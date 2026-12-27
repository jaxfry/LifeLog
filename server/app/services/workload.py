"""One current-work contract over shared commitments, independent of the UI."""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.utils.intervals import naive_utc
from app.models.context import ReviewItem
from app.models.files import Commitment, CommitmentProgress, Notification, PlanBlock
from app.models.ingest import Event
from app.models.planning import AvailabilityWindow, PlanningProfile, WorkBreakdownItem
from app.services.commitments import can_keep_as_memory, earliest_commitments
from app.services.context import (
    disclosure_clause,
    get_owned_area,
    has_restrictions,
    scope_coverage,
    scoped_target_ids,
    scoped_targets_query,
    visible_targets,
)
from app.services.planning_inputs import collect_inputs


def resolve_zone(name: str | None, fallback: str | None = None) -> ZoneInfo:
    """Resolve an IANA timezone safely, falling back to fallback then UTC."""
    for candidate in (name, fallback, "UTC"):
        if candidate:
            try:
                return ZoneInfo(candidate)
            except Exception:
                continue
    return ZoneInfo("UTC")


def _deadline_boundary(record: Commitment, fallback_tz: str | None = None) -> datetime | None:
    if record.due_at is not None:
        return record.due_at
    data = record.data or {}
    if not data.get("due_date"):
        return None
    day = date.fromisoformat(str(data["due_date"])[:10]) + timedelta(days=1)
    zone = resolve_zone(data.get("deadline_timezone"), fallback_tz)
    return datetime.combine(day, time(), zone).astimezone(UTC).replace(tzinfo=None)


def _is_due_today(
    record: Commitment,
    *,
    is_overdue: bool,
    local_today: date,
    fallback_tz: str | None = None,
) -> bool:
    if is_overdue:
        return False
    data = record.data or {}
    if record.due_at is not None:
        item_zone = resolve_zone(data.get("deadline_timezone"), fallback_tz)
        return record.due_at.replace(tzinfo=UTC).astimezone(item_zone).date() == local_today
    if data.get("due_date"):
        return str(data["due_date"])[:10] == local_today.isoformat()
    return False


async def calendar_events_for_day(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    area_id: uuid.UUID | None,
    current: datetime,
    zone: ZoneInfo,
    include_selected_areas: bool = False,
    day_start_utc: datetime | None = None,
    day_end_utc: datetime | None = None,
    day_label=None,
) -> list[dict]:
    """Query non-cancelled scheduled calendar events overlapping the day.

    The day is the owner's personal day (wake-to-wake) when the caller
    passes its interval/label; otherwise the local calendar day.
    """
    local_today = day_label or current.replace(tzinfo=UTC).astimezone(zone).date()
    if day_start_utc is None:
        day_start_utc = datetime.combine(local_today, time.min, tzinfo=zone).astimezone(UTC).replace(tzinfo=None)
    if day_end_utc is None:
        day_end_utc = datetime.combine(
            local_today + timedelta(days=1), time.min, tzinfo=zone
        ).astimezone(UTC).replace(tzinfo=None)

    # Fetch a 1-day margin around local day boundaries so UTC-midnight all-day events
    # are never missed in east-of-UTC zones or leaked from tomorrow in west-of-UTC zones.
    query_start = day_start_utc - timedelta(days=1)
    query_end = day_end_utc + timedelta(days=1)
    statement = select(Event).where(
        Event.owner_user_id == owner_user_id,
        Event.is_superseded == False,
        Event.event_type.in_(["calendar", "calendar_event",
                              "time.event.observed.v1"]),
        Event.start_time < query_end,
        or_(
            and_(Event.end_time.is_not(None), Event.end_time > query_start),
            Event.start_time >= query_start,
        ),
    )
    if await has_restrictions(
        session, owner_user_id, area_id,
        include_selected_areas=include_selected_areas and area_id is None,
    ):
        statement = statement.where(
            disclosure_clause(owner_user_id, "event", Event.id, area_id,
                              include_selected_areas=include_selected_areas
                              and area_id is None))
    if area_id is not None:
        statement = statement.where(
            Event.id.in_(scoped_targets_query(area_id=area_id, user_id=owner_user_id, target_type="event"))
        )
    statement = statement.order_by(Event.start_time, Event.id)
    rows = list((await session.execute(statement)).scalars())
    visible_events = {
        identifier for _kind, identifier in await visible_targets(
            session, user_id=owner_user_id,
            targets=[("event", ev.id) for ev in rows],
            area_ids=[area_id] if area_id is not None else None,
            include_selected_areas=include_selected_areas and area_id is None,
        )
    }
    # BX: a shared calendar's named-other events never brief as the
    # owner's (legacy events carry unknown actor by default, so the
    # textual cue -- not the actor field -- is the quarantine signal).
    from app.models.auth import User
    from app.services.shared_device import textual_cues

    owner_label = await session.scalar(
        select(User.username).where(User.id == owner_user_id))
    events: list[dict] = []
    for ev in rows:
        if getattr(ev, "actor_kind", "unknown") != "owner":
            cue_text = "\n".join(str(v) for v in (ev.data or {}).values()
                                  if isinstance(v, str))
            if textual_cues(cue_text, owner_labels=[owner_label],
                            external=True)["other"]:
                continue
        data = ev.data or {}
        if (
            data.get("cancelled")
            or data.get("canceled")
            or data.get("deleted")
            or str(data.get("status") or "").casefold() in {"canceled", "cancelled"}
        ):
            # Cancellation tombstones (connector sync) never brief as plans.
            continue
        is_all_day = bool(data.get("all_day") or data.get("allDay"))
        if is_all_day and ev.start_time.time() == time.min and (ev.end_time is None or ev.end_time.time() == time.min):
            start_day = ev.start_time.date()
            end_day = ev.end_time.date() if ev.end_time is not None else start_day + timedelta(days=1)
            if not (start_day <= local_today < end_day):
                continue
        else:
            if not (
                ev.start_time < day_end_utc
                and (
                    (ev.end_time is not None and ev.end_time > day_start_utc)
                    or (ev.end_time is None and ev.start_time >= day_start_utc)
                )
            ):
                continue
        if ev.id not in visible_events:
            continue
        # Free/busy-only connector events carry no title by design; "Busy"
        # is the honest label, never an invented summary.
        title = ("Busy" if data.get("free_busy_only") else
                 str(data.get("title") or data.get("summary") or "Calendar event").strip()
                 or "Calendar event")
        raw_location = data.get("location")
        location = str(raw_location).strip() if raw_location else None
        events.append(
            {
                "id": str(ev.id),
                "title": title,
                "start_at": ev.start_time.isoformat() + "Z",
                "end_at": ev.end_time.isoformat() + "Z" if ev.end_time else None,
                "all_day": is_all_day,
                "location": location or None,
            }
        )
    return events


async def current_workload(
    session: AsyncSession, *, owner_user_id: uuid.UUID, area_id: uuid.UUID | None = None,
    now: datetime | None = None, available_minutes: int = 15,
) -> dict:
    """Recommend a bounded start from accepted work, never infer that an empty list is complete.

    ``area_id=None`` is the owner's whole life: global plus selected-area
    obligations (private/excluded hidden), matching whole-life brief and
    MCP commitments. Suppressed topics are hidden here too, so owner
    workload and agent what's-due agree under suppression; explicit
    owner search/export still retain suppressed records.
    """
    current = naive_utc(now) if now else datetime.now(UTC).replace(tzinfo=None)
    if not 1 <= available_minutes <= 240:
        raise ValueError("available_minutes must be between 1 and 240")
    whole_life = area_id is None
    statement = select(Commitment).where(
        Commitment.owner_user_id == owner_user_id,
        Commitment.status.in_(["suggested", "planned", "in_progress"]),
    )
    if await has_restrictions(
        session, owner_user_id, area_id, include_selected_areas=whole_life,
    ):
        statement = statement.where(
            disclosure_clause(owner_user_id, "commitment", Commitment.id, area_id,
                              include_selected_areas=whole_life))
    if area_id is not None:
        if await get_owned_area(session, area_id, owner_user_id) is None:
            raise ValueError("Unknown Life Area")
        visible = await scoped_target_ids(session, area_id=area_id, user_id=owner_user_id, target_type="commitment")
        statement = statement.where(Commitment.id.in_(visible))
    rows, count = await earliest_commitments(session, statement, limit=500)
    truncated = count > len(rows)
    visible_ids = {
        identifier for _kind, identifier in await visible_targets(
            session, user_id=owner_user_id,
            targets=[("commitment", record.id) for record in rows],
            area_ids=[area_id] if area_id is not None else None,
            include_selected_areas=whole_life,
        )
    }
    rows = [record for record in rows if record.id in visible_ids]
    # ET: held/quarantined/not-mine rows are not the owner's
    # current work and never name here.
    from app.services.shared_device import held_commitment_ids

    _held_ids = await held_commitment_ids(session, owner_user_id, rows)
    rows = [record for record in rows if record.id not in _held_ids]
    from app.services.brief_quality import load_suppression_patterns, matches_suppression

    patterns = await load_suppression_patterns(session, owner_user_id)
    suppressed_hidden = 0
    visible_rows = []
    for record in rows:
        if (matches_suppression(record.title, patterns)
                or matches_suppression(record.description, patterns)
                or matches_suppression(
                    str((record.data or {}).get("original_due_phrase") or ""), patterns)):
            suppressed_hidden += 1
            continue
        visible_rows.append(record)
    rows = visible_rows
    # EV: held/quarantined (incl. decided not-mine) rows never render
    # as the owner's work here -- Dashboard "Up next"/"Open
    # commitments" read this payload. Count-only honesty instead:
    # how many are held, and how many still await an attribution
    # decision (the designed card in decisions[] is that prompt).
    # Own suggested rows are unaffected.
    from app.services.shared_device import surface_held_commitment_ids

    held_ids = await surface_held_commitment_ids(
        session, owner_user_id, rows)
    held_count = len(held_ids)
    attribution_pending_count = sum(
        1 for record in rows
        if record.id in held_ids
        and (record.data or {}).get("attribution_pending"))
    rows = [record for record in rows if record.id not in held_ids]
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == owner_user_id,
    ))).scalars().first()
    profile_tz = profile.timezone if profile and profile.timezone else "UTC"
    zone = resolve_zone(profile_tz)
    local = current.replace(tzinfo=UTC).astimezone(zone)
    local_today = local.date()

    from app.services.reminder_reliability import commitment_reminder_summary

    reminder_rows: dict[uuid.UUID, list[Notification]] = {}
    for notice in (await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_user_id, Notification.commitment_id.in_([row.id for row in rows]),
        Notification.kind.in_(["reminder", "commitment_due", "schoolwork_due"]),
    ))).scalars():
        reminder_rows.setdefault(notice.commitment_id, []).append(notice)
    scheduled = {}
    reminder_states = {}
    for record_id, notices in reminder_rows.items():
        outstanding = [n for n in notices if n.status in {"pending", "delivered"}]
        if outstanding:
            scheduled[record_id] = min(n.scheduled_for for n in outstanding)
        reminder_states[record_id] = commitment_reminder_summary(notices, now=current)
    contributed = await collect_inputs(
        session, owner_user_id, current, current + timedelta(hours=4), area_id
    )
    breakdown_estimates = dict(
        (
            await session.execute(
                select(
                    WorkBreakdownItem.commitment_id,
                    func.nullif(func.sum(WorkBreakdownItem.estimated_minutes), 0),
                ).where(
                    WorkBreakdownItem.owner_user_id == owner_user_id,
                    WorkBreakdownItem.status.notin_(["completed", "skipped", "cancelled"]),
                ).group_by(WorkBreakdownItem.commitment_id)
            )
        ).all()
    )
    confirmed_progress = dict(
        (
            await session.execute(
                select(
                    CommitmentProgress.commitment_id,
                    func.sum(CommitmentProgress.amount),
                ).where(
                    CommitmentProgress.owner_user_id == owner_user_id,
                    CommitmentProgress.unit == "minutes",
                    CommitmentProgress.confirmation_state == "confirmed",
                ).group_by(CommitmentProgress.commitment_id)
            )
        ).all()
    )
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
        if record.status == "suggested":
            blockers.append("Needs acceptance")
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
        estimate = (
            contributed.estimates.get(record.id)
            or breakdown_estimates.get(record.id)
            or data.get("estimate_minutes")
        )
        estimate_minutes = int(estimate) if estimate is not None else None
        confirmed_minutes = float(confirmed_progress.get(record.id) or 0.0)
        remaining = (
            max(estimate_minutes - int(confirmed_minutes), 0)
            if estimate_minutes is not None
            else None
        )
        if remaining == 0 and not data.get("fulfillment_pending"):
            blockers.append("Estimated work complete; confirm the outcome")
        boundary = _deadline_boundary(record, fallback_tz=profile_tz)
        is_overdue = bool(boundary and (boundary < current if record.due_at is not None else boundary <= current))
        is_due_today = _is_due_today(
            record, is_overdue=is_overdue, local_today=local_today, fallback_tz=profile_tz
        )
        item = {"id": str(record.id), "title": record.title, "status": record.status,
                "source_verified": bool(data.get("source_verified")),
                "user_confirmed": bool(data.get("user_confirmed") or data.get("confirmed_via")),
                "due_at": record.due_at.isoformat() if record.due_at else None,
                "reminder_at": scheduled[record.id].isoformat() + "Z" if record.id in scheduled else None,
                # Scheduled server-side is not the same promise as on the
                # phone; expose which one this reminder currently is.
                "reminder_state": reminder_states.get(record.id, {}).get("state", "none"),
                "reminder_message": reminder_states.get(record.id, {}).get("message"),
                "reminder_synced_at": reminder_states.get(record.id, {}).get("synced_at"),
                "reminder_catch_up": bool(reminder_states.get(record.id, {}).get("catch_up")),
                "reminder_default": data.get("reminder_default"),
                "reminder_disabled": bool(data.get("reminder_disabled")),
                # Auto-tracked with a deadline but no reminder row: a
                # visible decision, never a silent absence.
                "tracked_without_reminder": bool(
                    reminder_states.get(record.id, {}).get("state", "none") == "none"
                    and data.get("auto_activated")
                    and (record.due_at or data.get("due_date"))
                    and not data.get("reminder_disabled")
                    and record.status in {"planned", "in_progress"}
                ),
                "reminder_decision": data.get("reminder_decision"),
                "due_date": data.get("due_date"), "deadline_timezone": data.get("deadline_timezone"),
                "fulfillment_action": data.get("fulfillment_action"),
                "date_precision": data.get("date_precision", "specified" if record.due_at else "unknown"),
                "date_status": data.get("date_status"),
                "date_flags": data.get("date_flags", []),
                "date_candidates": data.get("date_candidates", []),
                "date_needs_review": bool(data.get("date_needs_review")),
                "original_due_phrase": data.get("original_due_phrase"),
                "is_overdue": is_overdue,
                "is_due_today": is_due_today,
                "blockers": sorted(set(blockers)),
                "can_keep_as_memory": can_keep_as_memory(record),
                "source_capture_ids": data.get("capture_ids", []),
                "evidence_span_id": data.get("evidence_span_id"),
                "estimate_minutes": estimate_minutes,
                "confirmed_minutes": round(confirmed_minutes, 1),
                "remaining_minutes": remaining,
                "remaining_effort_known": remaining is not None,
                "fulfillment_pending": bool(data.get("fulfillment_pending")),
                "priority_score": 0.0, "priority_reasons": []}
        if item["tracked_without_reminder"]:
            decision = data.get("reminder_decision") or {}
            item["reminder_message"] = (
                "Tracked automatically, but no reminder is set for it"
                + (f" ({decision['reason']})." if decision.get("reason") else ".")
                + " Set a reminder if you want an alert."
            )
        items.append(item)
        if not blockers:
            eligible.append(item)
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
    if area_id is not None:
        fixed_statement = fixed_statement.where(PlanBlock.commitment_id.in_(visible))
    fixed = [(block.start_at, block.end_at) for block in (await session.execute(fixed_statement)).scalars()]
    fixed.extend(contributed.busy)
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
    for item in eligible:
        item["priority_score"], item["priority_reasons"] = _priority(
            item, current=current, available_minutes=available_minutes, default_timezone=profile_tz,
        )
    eligible.sort(key=lambda value: (-value["priority_score"], value["due_at"] or "9999", value["id"]))
    next_action = None
    if eligible and not unavailable and available_minutes >= 5:
        item = eligible[0]
        # No profile preference on record: the start duration is a
        # proposal, not a preference the owner stated.
        preferred = profile.preferred_block_minutes if profile else [5, 15, 25]
        minutes_source = "inferred" if profile else "proposed"
        minutes = max((value for value in preferred if 5 <= value <= available_minutes), default=5)
        if item["remaining_minutes"] is not None:
            minutes = max(5, min(minutes, item["remaining_minutes"]))
        next_action = {"commitment_id": item["id"], "title": item["title"], "start_minutes": minutes,
                       "start_minutes_source": minutes_source,
                       "reason": " · ".join(item["priority_reasons"]),
                       "estimate_minutes": item["estimate_minutes"],
                       "remaining_minutes": item["remaining_minutes"],
                       "is_completion_estimate": False}
        from app.services.next_steps import suggest_next_step

        record = next(record for record in rows if str(record.id) == item["id"])
        next_action["step"] = await suggest_next_step(
            session, record, minutes, minutes_source=minutes_source)
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_user_id, ReviewItem.status == "pending",
    ).order_by(ReviewItem.consequential.desc(), ReviewItem.created_at, ReviewItem.id))).scalars())
    visible_captures = {
        identifier for _kind, identifier in await visible_targets(
            session, user_id=owner_user_id,
            targets=[("capture", item.capture_id) for item in pending if item.capture_id],
            area_ids=[area_id] if area_id is not None else None,
            include_selected_areas=whole_life,
        )
    }
    pending = [item for item in pending
               if item.capture_id is None or item.capture_id in visible_captures]
    # Whole-life pending decisions include area-tagged items (the tag
    # names an area whole life already covers), matching the brief.
    kept_pending = []
    for item in pending:
        if (matches_suppression(item.title, patterns)
                or matches_suppression(item.summary, patterns)):
            suppressed_hidden += 1
            continue
        kept_pending.append(item)
    pending = kept_pending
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
    calendar_today = await calendar_events_for_day(
        session, owner_user_id=owner_user_id, area_id=area_id, current=current, zone=zone,
        include_selected_areas=whole_life,
    )
    kept_calendar = []
    for event in calendar_today:
        if matches_suppression(event["title"], patterns):
            suppressed_hidden += 1
            continue
        kept_calendar.append(event)
    calendar_today = kept_calendar
    overdue_count = sum(1 for item in items if item["is_overdue"])
    due_today_count = sum(1 for item in items if item["is_due_today"])
    # BU: model-down queue/stale banner rides the front-door payload
    # too, not only the life map -- a paused lane is visible where the
    # owner actually looks, never silent staleness.
    from app.services.model_layer import interpretation_status

    interpretation = await interpretation_status(session, owner_user_id)
    return {"generated_at": current.isoformat(), "items": items, "next_action": next_action,
            "interpretation": interpretation,
            "scope_coverage": scope_coverage(None if whole_life else [area_id]),
            "suppressed_hidden_count": suppressed_hidden,
            "held_commitments_count": held_count,
            "attribution_pending_count": attribution_pending_count,
            "calendar_today": calendar_today,
            "overdue_count": overdue_count,
            "due_today_count": due_today_count,
            "total_items": len(items),
            "pending_decisions": len(pending), "truncated": truncated, "complete_coverage": False,
            # Missed reminders are headline honesty, not just another
            # decision: count them separately so clients can say so even
            # when the decision list itself is capped at 20.
            "missed_reminders": sum(1 for item in pending if item.kind == "missed_reminder"),
            "decisions": [{"id": str(item.id), "kind": item.kind, "title": item.title,
                           "summary": item.summary,
                           "choices": item.choices} for item in pending[:20]],
            "availability_warning": (
                "A fixed commitment or availability policy blocks starting now" if unavailable else None
            ),
            "coverage_warning": "Only work from your saved memories and connected sources is included."}


def _priority(
    item: dict, *, current: datetime, available_minutes: int, default_timezone: str = "UTC",
) -> tuple[float, list[str]]:
    """Deterministic ranking over deadline urgency, progress, effort and fit."""
    score = 0.0
    reasons: list[str] = []
    if item.get("due_at") or item.get("due_date"):
        zone = resolve_zone(item.get("deadline_timezone"), default_timezone)
        due = datetime.fromisoformat(item["due_at"]) if item.get("due_at") else (
            datetime.combine(datetime.fromisoformat(item["due_date"]).date() + timedelta(days=1),
                             datetime.min.time(), zone)
            .astimezone(UTC).replace(tzinfo=None)
        )
        if due < current or (not item.get("due_at") and due <= current):
            score += 1000
            reasons.append("Overdue")
        else:
            hours = max((due - current).total_seconds() / 3600, 0)
            score += 300 / (1 + hours / 24)
            deadline_day = (datetime.fromisoformat(item["due_date"]).date() if item.get("due_date")
                            else due.replace(tzinfo=UTC).astimezone(zone).date())
            days = (deadline_day - current.replace(tzinfo=UTC).astimezone(zone).date()).days
            reasons.append({0: "Due today", 1: "Due tomorrow"}.get(days, f"Due in {days} days"))
    if item.get("status") == "in_progress":
        score += 12
        reasons.append("Already started")
    if item.get("remaining_minutes") is None:
        reasons.append("Effort unknown")
    else:
        if item["remaining_minutes"] <= available_minutes:
            score += 25
            reasons.append("Fits the available window")
        else:
            score += 2
            reasons.append("Longer than the available window")
        if item.get("confirmed_minutes"):
            score += 5
            reasons.append("Progress already recorded")
    return round(score, 2), reasons
