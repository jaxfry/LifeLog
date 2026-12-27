import hashlib
import json
import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.files import Commitment, CommitmentProgress, PlanBlock
from app.models.planning import (
    AvailabilityWindow,
    PlannerRun,
    PlanningProfile,
    WorkBreakdownItem,
    WorkSession,
)
from app.services.commitments import deadline_boundary
from app.services.planning_inputs import collect_inputs

PLANNER_VERSION = 6
WEEKDAY_NAMES = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
# CO: daily capacity is unknown unless the caller/profile states it or
# evidence supports an inference. Suggested blocks still need a
# scheduling parameter, so an evidence-free plan uses this *proposed*
# capacity -- recorded as a proposal in the planner run and in every
# block rationale, never written back as the owner's capacity and
# never re-read as an explicit choice on regeneration. The value
# matches the old silent default so unknown-capacity plans schedule
# exactly as before; only the semantics stopped lying.
PROPOSED_DAILY_CAPACITY_MINUTES = 120
PROPOSED_BLOCK_MINUTES = 45


async def generate_plan(
    session: AsyncSession,
    start_at: datetime,
    end_at: datetime,
    *,
    owner_user_id: uuid.UUID,
    daily_capacity_minutes: int | None = None,
    block_minutes: int | None = None,
    area_id: uuid.UUID | None = None,
) -> list[PlanBlock]:
    """Create deterministic suggested blocks from due dates, effort, and progress.

    ``daily_capacity_minutes=None`` means unknown, not 120: capacity is
    then inferred from the planning profile, availability windows, or
    observed work sessions, and only proposed (labelled as such) when
    no evidence exists. See ``_resolve_daily_capacity``.
    """
    if end_at <= start_at:
        raise ValueError("end_at must be after start_at")
    if daily_capacity_minutes is not None and not 15 <= daily_capacity_minutes <= 1440:
        raise ValueError("daily_capacity_minutes must be between 15 and 1440")
    if block_minutes is not None and not 5 <= block_minutes <= 720:
        raise ValueError("block_minutes must be between 5 and 720")
    profile = (
        await session.execute(
            select(PlanningProfile).where(PlanningProfile.owner_user_id == owner_user_id)
        )
    ).scalars().first()
    visible = None
    if area_id is not None:
        from app.services.context import get_owned_area, scoped_target_ids

        if await get_owned_area(session, area_id, owner_user_id) is None:
            raise ValueError("Unknown Life Area")
        visible = await scoped_target_ids(session, area_id=area_id, user_id=owner_user_id, target_type="commitment")
    timezone_name = profile.timezone if profile is not None else "UTC"
    try:
        timezone = ZoneInfo(timezone_name)
    except Exception as exc:
        raise ValueError(f"Invalid planning timezone: {timezone_name}") from exc
    availability = (
        await session.execute(
            select(AvailabilityWindow).where(AvailabilityWindow.owner_user_id == owner_user_id)
        )
    ).scalars().all()
    capacity = await _resolve_daily_capacity(
        session, owner_user_id=owner_user_id, explicit=daily_capacity_minutes,
        profile=profile, availability=availability, timezone=timezone)
    effective_capacity = capacity["effective_minutes"]
    requested_block_minutes = block_minutes
    if block_minutes is None:
        if profile and profile.preferred_block_minutes:
            block_minutes = max(
                (value for value in profile.preferred_block_minutes
                 if 5 <= value <= effective_capacity),
                default=min(5, effective_capacity))
            block_source = "inferred"
        else:
            block_minutes = min(PROPOSED_BLOCK_MINUTES, effective_capacity)
            block_source = "proposed"
    elif block_minutes > effective_capacity:
        if capacity["source"] == "explicit":
            raise ValueError("block_minutes must be between 5 and daily capacity")
        # The caller asked for a block size, not a capacity: an
        # inferred/proposed capacity smaller than the block truncates
        # the block instead of failing the whole plan.
        block_minutes = max(1, effective_capacity)
        block_source = "explicit"
    else:
        block_source = "explicit"
    availability_values = sorted(
        (
            window.weekday,
            window.starts_at.isoformat(),
            window.ends_at.isoformat(),
            window.kind,
            window.label,
        )
        for window in availability
    )
    contributed = await collect_inputs(session, owner_user_id, start_at, end_at, area_id)
    input_values = {
        "start_at": start_at.isoformat(),
        "end_at": end_at.isoformat(),
        # Unknown stays null; the effective scheduling parameter and
        # how it was derived live under daily_capacity, so a proposed
        # or inferred value can never be re-read as a stated fact.
        "daily_capacity_minutes": daily_capacity_minutes,
        "daily_capacity": capacity,
        "block_minutes": block_minutes,
        "block_minutes_requested": requested_block_minutes,
        "block_minutes_source": block_source,
        "area_id": str(area_id) if area_id else None,
        "timezone": timezone_name,
        "profile_updated_at": profile.updated_at.isoformat() if profile else None,
        "availability": availability_values,
        "profile_daily_capacity_minutes": profile.daily_capacity_minutes if profile else {},
        "buffer_days": profile.buffer_days if profile else 0,
        "state_revision": {
            "commitments": _timestamp_value(
                (
                    await session.execute(
                        select(func.max(Commitment.updated_at)).where(
                            Commitment.owner_user_id == owner_user_id
                        )
                    )
                ).scalar_one_or_none()
            ),
            "confirmed_progress": _timestamp_value(
                (
                    await session.execute(
                        select(func.max(CommitmentProgress.created_at)).where(
                            CommitmentProgress.owner_user_id == owner_user_id,
                            CommitmentProgress.confirmation_state == "confirmed",
                        )
                    )
                ).scalar_one_or_none()
            ),
            "fixed_plan_blocks": _timestamp_value(
                (
                    await session.execute(
                        select(func.max(PlanBlock.updated_at)).where(
                            PlanBlock.owner_user_id == owner_user_id,
                            PlanBlock.status.in_(["accepted", "completed", "skipped"]),
                        )
                    )
                ).scalar_one_or_none()
            ),
            "breakdown": _timestamp_value(
                (
                    await session.execute(
                        select(func.max(WorkBreakdownItem.updated_at)).where(
                            WorkBreakdownItem.owner_user_id == owner_user_id
                        )
                    )
                ).scalar_one_or_none()
            ),
            "contributions": contributed.revisions,
        },
    }
    fingerprint = hashlib.sha256(
        json.dumps(input_values, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    planner_run = (
        await session.execute(
            select(PlannerRun).where(
                PlannerRun.owner_user_id == owner_user_id,
                PlannerRun.input_fingerprint == fingerprint,
                PlannerRun.planner_version == PLANNER_VERSION,
            )
        )
    ).scalars().first()
    planner_run = planner_run or PlannerRun(
        owner_user_id=owner_user_id,
        window_start_at=start_at,
        window_end_at=end_at,
        timezone=timezone_name,
        input_fingerprint=fingerprint,
        planner_version=PLANNER_VERSION,
        inputs=input_values,
    )
    planner_run.status = "running"
    planner_run.completed_at = None
    session.add(planner_run)
    await session.flush()

    old_suggestions = (
        await session.execute(
            select(PlanBlock)
            .where(PlanBlock.owner_user_id == owner_user_id)
            .where(PlanBlock.status == "suggested")
            .where(PlanBlock.start_at < end_at)
            .where(PlanBlock.end_at > start_at)
        )
    ).scalars().all()
    for block in old_suggestions:
        if visible is not None and block.commitment_id not in visible:
            continue
        block.status = "cancelled"
        block.updated_at = _utcnow()
        session.add(block)

    commitments = list((
        await session.execute(
            select(Commitment)
            .where(Commitment.owner_user_id == owner_user_id)
            .where(Commitment.status.in_(["planned", "in_progress"]))
            .order_by(col(Commitment.due_at).asc().nulls_last(), col(Commitment.created_at).asc())
        )
    ).scalars().all())
    commitments = [record for record in commitments if (visible is None or record.id in visible)
                   and not (record.data or {}).get("requires_review")]
    # ET: held/quarantined/not-mine rows are never planned as the
    # owner's work (a planned twin naming the held person included).
    from app.services.shared_device import held_commitment_ids

    _held_ids = await held_commitment_ids(
        session, owner_user_id, commitments)
    commitments = [r for r in commitments if r.id not in _held_ids]
    commitments.sort(key=lambda record: (deadline_boundary(record) or datetime(9999, 12, 31), record.created_at))
    commitments, dependency_cycle_ids = _dependency_order(commitments)
    accepted_blocks = (
        await session.execute(
            select(PlanBlock)
            .where(PlanBlock.owner_user_id == owner_user_id)
            .where(PlanBlock.status.in_(["accepted", "completed"]))
            .where(PlanBlock.start_at < end_at)
            .where(PlanBlock.end_at > start_at)
        )
    ).scalars().all()
    if visible is not None:
        accepted_blocks = [block for block in accepted_blocks if block.commitment_id in visible]
    busy_intervals = contributed.busy
    contributed_estimates = contributed.estimates
    breakdown_estimates = dict(
        (
            await session.execute(
                select(
                    WorkBreakdownItem.commitment_id,
                    func.nullif(func.sum(WorkBreakdownItem.estimated_minutes), 0),
                )
                .where(
                    WorkBreakdownItem.owner_user_id == owner_user_id,
                    WorkBreakdownItem.status.notin_(["completed", "skipped", "cancelled"]),
                )
                .group_by(WorkBreakdownItem.commitment_id)
            )
        ).all()
    )

    generated: list[PlanBlock] = []
    remaining_by_commitment: dict[uuid.UUID, int] = {}
    infeasible_reasons: dict[uuid.UUID, str] = {}
    allowed_intervals, blocked_intervals = _planning_intervals(
        start_at,
        end_at,
        timezone,
        availability,
    )
    used_by_day: dict[str, int] = {}
    for block in accepted_blocks:
        key = _local_day_key(block.start_at, timezone)
        used_by_day[key] = used_by_day.get(key, 0) + int((block.end_at - block.start_at).total_seconds() // 60)
    for commitment in commitments:
        cursor = start_at
        progress_minutes = (
            await session.execute(
                select(func.coalesce(func.sum(CommitmentProgress.amount), 0.0))
                .where(CommitmentProgress.commitment_id == commitment.id)
                .where(CommitmentProgress.unit == "minutes")
                .where(CommitmentProgress.confirmation_state == "confirmed")
            )
        ).scalar_one()
        estimate = int(
            breakdown_estimates.get(commitment.id)
            or contributed_estimates.get(commitment.id)
            or _estimated_minutes(commitment, block_minutes)
        )
        remaining = max(estimate - int(progress_minutes), 0)
        if (commitment.data or {}).get("fulfillment_pending"):
            remaining = 5
        if commitment.id in dependency_cycle_ids:
            remaining_by_commitment[commitment.id] = remaining
            infeasible_reasons[commitment.id] = "The work dependency graph contains a cycle."
            continue
        dependencies = _commitment_dependencies(commitment)
        if any(remaining_by_commitment.get(dependency_id, 0) > 0 for dependency_id in dependencies):
            remaining_by_commitment[commitment.id] = remaining
            infeasible_reasons[commitment.id] = "A prerequisite could not be scheduled first."
            continue
        prerequisite_ends = [
            block.end_at for block in generated if block.commitment_id in dependencies
        ]
        if prerequisite_ends:
            cursor = max(cursor, max(prerequisite_ends))
        scheduling_deadline = deadline_boundary(commitment)
        if scheduling_deadline is not None and profile is not None and profile.buffer_days:
            scheduling_deadline -= timedelta(days=profile.buffer_days)
        while remaining > 0:
            cursor = _next_available(
                cursor,
                end_at,
                effective_capacity,
                used_by_day,
                [*accepted_blocks, *busy_intervals, *generated, *blocked_intervals],
                allowed_intervals,
                timezone,
                profile.daily_capacity_minutes if profile else {},
            )
            if cursor >= end_at or (scheduling_deadline is not None and cursor >= scheduling_deadline):
                break
            day_key = _local_day_key(cursor, timezone)
            day_capacity = _daily_capacity(
                cursor,
                timezone,
                effective_capacity,
                profile.daily_capacity_minutes if profile else {},
            )
            available_today = day_capacity - used_by_day.get(day_key, 0)
            duration = min(block_minutes, remaining, available_today)
            block_end = min(cursor + timedelta(minutes=duration), end_at)
            if scheduling_deadline is not None:
                block_end = min(block_end, scheduling_deadline)
            interval_end = _containing_interval_end(cursor, allowed_intervals)
            if interval_end is not None:
                block_end = min(block_end, interval_end)
            next_existing = min(
                (
                    _interval_start(block)
                    for block in [*accepted_blocks, *busy_intervals, *generated]
                    if cursor < _interval_start(block) < block_end
                ),
                default=None,
            )
            if next_existing is not None:
                block_end = next_existing
            if block_end <= cursor:
                break
            block = PlanBlock(
                owner_user_id=owner_user_id,
                commitment_id=commitment.id,
                planner_run_id=planner_run.id,
                timezone=timezone_name,
                start_at=cursor,
                end_at=block_end,
                rationale=_rationale(commitment, remaining, capacity),
                planner_version=PLANNER_VERSION,
            )
            session.add(block)
            generated.append(block)
            actual_minutes = int((block_end - cursor).total_seconds() // 60)
            used_by_day[day_key] = used_by_day.get(day_key, 0) + actual_minutes
            remaining -= actual_minutes
            cursor = block_end
        remaining_by_commitment[commitment.id] = remaining

    if generated:
        # SQLModel has no ORM relationship for this self-reference, so PostgreSQL
        # cannot infer that replacement rows must be inserted before supersession
        # updates merely from the UUID values.
        await session.flush()
    by_commitment = {block.commitment_id: block for block in generated}
    for old in old_suggestions:
        replacement = by_commitment.get(old.commitment_id)
        old.superseded_by = replacement.id if replacement else None
        session.add(old)
    planner_run.status = "completed"
    planner_run.completed_at = _utcnow()
    planner_run.output = {
        "daily_capacity": capacity,
        "block_ids": [str(block.id) for block in generated],
        "unscheduled_commitment_ids": [
            str(commitment.id)
            for commitment in commitments
            if remaining_by_commitment.get(commitment.id, 0) > 0
        ],
        "infeasible": [
            {
                "commitment_id": str(commitment.id),
                "title": commitment.title,
                "remaining_minutes": remaining_by_commitment[commitment.id],
                "due_at": commitment.due_at.isoformat() if commitment.due_at else None,
                "due_date": commitment.data.get("due_date"),
                "reason": infeasible_reasons.get(
                    commitment.id,
                    _capacity_shortfall_reason(capacity),
                ),
            }
            for commitment in commitments
            if remaining_by_commitment.get(commitment.id, 0) > 0
        ],
    }
    session.add(planner_run)
    await session.flush()
    return generated


async def regenerate_current_plan(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    changed_at: datetime | None = None,
) -> list[PlanBlock]:
    """Calmly replace stale suggestions after progress, a skip, or a blocked session."""
    changed_at = changed_at or _utcnow()
    latest = (
        await session.execute(
            select(PlannerRun)
            .where(
                PlannerRun.owner_user_id == owner_user_id,
                PlannerRun.status == "completed",
                PlannerRun.window_end_at > changed_at,
            )
            .order_by(col(PlannerRun.completed_at).desc())
        )
    ).scalars().first()
    if latest is None:
        return []
    start_at = max(changed_at, latest.window_start_at)
    if latest.window_end_at <= start_at:
        return []
    # Only an explicitly stated capacity carries over as explicit.
    # Inferred/proposed capacities re-resolve from current evidence,
    # so a proposal can never harden into a fact by regeneration.
    # Legacy runs (pre-CO) recorded no source: a value other than the
    # old silent default could only have been stated, while exactly
    # that default is indistinguishable from invention and is
    # treated as unknown (effective scheduling is unchanged when no
    # evidence has appeared since).
    inputs = latest.inputs or {}
    capacity = inputs.get("daily_capacity") or {}
    if capacity.get("source") == "explicit":
        explicit_capacity = inputs.get("daily_capacity_minutes")
    elif capacity:
        explicit_capacity = None
    else:
        legacy = inputs.get("daily_capacity_minutes")
        explicit_capacity = (
            int(legacy) if isinstance(legacy, int)
            and legacy != PROPOSED_DAILY_CAPACITY_MINUTES else None)
    requested_block = inputs.get(
        "block_minutes_requested", inputs.get("block_minutes"))
    return await generate_plan(
        session,
        start_at,
        latest.window_end_at,
        owner_user_id=owner_user_id,
        daily_capacity_minutes=explicit_capacity,
        block_minutes=int(requested_block) if requested_block else None,
        area_id=uuid.UUID(inputs["area_id"]) if inputs.get("area_id") else None,
    )


def _median_minutes(values: list[int]) -> int:
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) // 2


async def _resolve_daily_capacity(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    explicit: int | None,
    profile: PlanningProfile | None,
    availability: list[AvailabilityWindow],
    timezone: ZoneInfo,
) -> dict:
    """Resolve the scheduling capacity with honest provenance (CO).

    explicit (caller stated it) > inferred (profile weekday values,
    availability windows, or observed completed work sessions) >
    proposed (no evidence; a labelled scheduling proposal, not a
    claim about the owner). ``known_minutes`` is null unless stated.
    Per-weekday profile values still override the effective fallback
    day by day in ``_daily_capacity``.
    """
    overrides = bool(profile and profile.daily_capacity_minutes)
    if explicit is not None:
        return {"known_minutes": explicit, "effective_minutes": explicit,
                "source": "explicit", "evidence": "caller",
                "profile_weekday_overrides": overrides}
    if profile and profile.daily_capacity_minutes:
        configured = []
        for raw in profile.daily_capacity_minutes.values():
            try:
                value = int(raw)
            except (TypeError, ValueError):
                continue
            if 0 < value <= 1440:
                configured.append(value)
        if configured:
            return {"known_minutes": None,
                    "effective_minutes": _median_minutes(configured),
                    "source": "inferred",
                    "evidence": "planning_profile_weekday_capacity",
                    "sample_weekdays": len(configured),
                    "profile_weekday_overrides": True}
    window_minutes: dict[int, int] = {}
    for window in availability:
        if window.kind not in {"available", "preferred"}:
            continue
        minutes = (
            (window.ends_at.hour * 60 + window.ends_at.minute)
            - (window.starts_at.hour * 60 + window.starts_at.minute))
        if minutes > 0:
            window_minutes[window.weekday] = (
                window_minutes.get(window.weekday, 0) + minutes)
    if window_minutes:
        return {"known_minutes": None,
                "effective_minutes": min(
                    _median_minutes(list(window_minutes.values())), 1440),
                "source": "inferred", "evidence": "availability_windows",
                "sample_weekdays": len(window_minutes),
                "profile_weekday_overrides": overrides}
    # Observed work: median completed-session minutes per local day,
    # bounded to the 200 most recent completed sessions and requiring
    # at least two distinct days so one long day is not a capacity.
    sessions = list((
        await session.execute(
            select(WorkSession)
            .where(
                WorkSession.owner_user_id == owner_user_id,
                WorkSession.status == "completed",
                col(WorkSession.ended_at).is_not(None),
            )
            .order_by(col(WorkSession.ended_at).desc())
            .limit(200)
        )
    ).scalars().all())
    per_day: dict[str, int] = {}
    for work in sessions:
        if work.ended_at is None or work.ended_at <= work.started_at:
            continue
        minutes = int((work.ended_at - work.started_at).total_seconds() // 60)
        if minutes > 0:
            key = _local_day_key(work.started_at, timezone)
            per_day[key] = per_day.get(key, 0) + minutes
    if len(per_day) >= 2:
        observed = _median_minutes(list(per_day.values()))
        if observed >= 15:
            return {"known_minutes": None,
                    "effective_minutes": min(observed, 1440),
                    "source": "inferred",
                    "evidence": "observed_work_sessions",
                    "sample_days": len(per_day),
                    "profile_weekday_overrides": overrides}
    return {"known_minutes": None,
            "effective_minutes": PROPOSED_DAILY_CAPACITY_MINUTES,
            "source": "proposed", "evidence": "unknown",
            "profile_weekday_overrides": overrides}


def _capacity_note(capacity: dict) -> str:
    if capacity["source"] == "explicit":
        return ""
    if capacity["source"] == "inferred":
        return (f" Daily capacity inferred as "
                f"{capacity['effective_minutes']} minutes/day from "
                f"{capacity['evidence'].replace('_', ' ')}; "
                f"not a stated limit.")
    return (f" Daily capacity unknown; proposed "
            f"{capacity['effective_minutes']} minutes/day for these "
            f"suggestions only.")


def _capacity_shortfall_reason(capacity: dict) -> str:
    if capacity["source"] == "explicit":
        return "Not enough allowed capacity before the protected deadline."
    return (f"Not enough {capacity['source']} capacity "
            f"({capacity['effective_minutes']} minutes/day) before the "
            f"protected deadline.")


def _next_available(
    cursor: datetime,
    end_at: datetime,
    daily_capacity: int,
    used_by_day: dict[str, int],
    existing: list,
    allowed_intervals: list[tuple[datetime, datetime]],
    timezone: ZoneInfo,
    profile_capacity: dict[str, int],
) -> datetime:
    while cursor < end_at:
        interval = next((item for item in allowed_intervals if item[1] > cursor), None)
        if interval is None:
            return end_at
        if cursor < interval[0]:
            cursor = interval[0]
        day_key = _local_day_key(cursor, timezone)
        capacity = _daily_capacity(cursor, timezone, daily_capacity, profile_capacity)
        if capacity <= 0 or used_by_day.get(day_key, 0) >= capacity:
            cursor = _next_local_day(cursor, timezone)
            continue
        overlap = next(
            (
                block
                for block in existing
                if _interval_start(block) < cursor + timedelta(minutes=1)
                and _interval_end(block) > cursor
            ),
            None,
        )
        if overlap is not None:
            cursor = _interval_end(overlap)
            continue
        return cursor
    return cursor


def _timestamp_value(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _planning_intervals(
    start_at: datetime,
    end_at: datetime,
    timezone: ZoneInfo,
    windows: list[AvailabilityWindow],
) -> tuple[list[tuple[datetime, datetime]], list[tuple[datetime, datetime]]]:
    """Expand weekly local preferences into naive-UTC intervals for one planner run."""
    positive = [window for window in windows if window.kind in {"available", "preferred"}]
    blocked = [window for window in windows if window.kind == "blocked"]
    local_start = start_at.replace(tzinfo=UTC).astimezone(timezone).date()
    local_end = end_at.replace(tzinfo=UTC).astimezone(timezone).date()
    allowed_intervals: list[tuple[datetime, datetime]] = []
    blocked_intervals: list[tuple[datetime, datetime]] = []
    current = local_start
    while current <= local_end:
        day_positive = [window for window in positive if window.weekday == current.weekday()]
        if positive:
            allowed_intervals.extend(
                _utc_interval(current, window.starts_at, window.ends_at, timezone)
                for window in day_positive
            )
        else:
            allowed_intervals.append(
                _utc_interval(current, time.min, time.max.replace(microsecond=0), timezone)
            )
        blocked_intervals.extend(
            _utc_interval(current, window.starts_at, window.ends_at, timezone)
            for window in blocked
            if window.weekday == current.weekday()
        )
        current += timedelta(days=1)
    return sorted(allowed_intervals), sorted(blocked_intervals)


def _utc_interval(
    day,
    starts_at: time,
    ends_at: time,
    timezone: ZoneInfo,
) -> tuple[datetime, datetime]:
    start = datetime.combine(day, starts_at, tzinfo=timezone).astimezone(UTC).replace(tzinfo=None)
    end = datetime.combine(day, ends_at, tzinfo=timezone).astimezone(UTC).replace(tzinfo=None)
    return start, end


def _local_day_key(value: datetime, timezone: ZoneInfo) -> str:
    return value.replace(tzinfo=UTC).astimezone(timezone).date().isoformat()


def _daily_capacity(
    value: datetime,
    timezone: ZoneInfo,
    fallback: int,
    configured: dict[str, int],
) -> int:
    weekday = value.replace(tzinfo=UTC).astimezone(timezone).weekday()
    raw = configured.get(WEEKDAY_NAMES[weekday], configured.get(str(weekday), fallback))
    try:
        return max(min(int(raw), 1440), 0)
    except (TypeError, ValueError):
        return fallback


def _next_local_day(value: datetime, timezone: ZoneInfo) -> datetime:
    local = value.replace(tzinfo=UTC).astimezone(timezone)
    next_day = local.date() + timedelta(days=1)
    return datetime.combine(next_day, time.min, tzinfo=timezone).astimezone(UTC).replace(tzinfo=None)


def _containing_interval_end(
    value: datetime,
    intervals: list[tuple[datetime, datetime]],
) -> datetime | None:
    return next((end for start, end in intervals if start <= value < end), None)


def _estimated_minutes(commitment: Commitment, default: int) -> int:
    value = (commitment.data or {}).get("estimated_minutes", default)
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return default


def _commitment_dependencies(commitment: Commitment) -> set[uuid.UUID]:
    values = (commitment.data or {}).get("depends_on_commitment_ids", [])
    result = set()
    for value in values if isinstance(values, list) else []:
        try:
            result.add(uuid.UUID(str(value)))
        except (TypeError, ValueError):
            continue
    return result


def _dependency_order(commitments: list[Commitment]) -> tuple[list[Commitment], set[uuid.UUID]]:
    """Stable topological ordering; cycles remain visible as infeasible work."""
    by_id = {item.id: item for item in commitments}
    ordered: list[Commitment] = []
    remaining = list(commitments)
    while remaining:
        ready = [
            item
            for item in remaining
            if not (_commitment_dependencies(item) & by_id.keys() - {value.id for value in ordered})
        ]
        if not ready:
            cycle_ids = {item.id for item in remaining}
            ordered.extend(remaining)
            return ordered, cycle_ids
        for item in ready:
            ordered.append(item)
            remaining.remove(item)
    return ordered, set()


def _rationale(commitment: Commitment, remaining: int,
               capacity: dict | None = None) -> str:
    due = commitment.due_at.isoformat() if commitment.due_at else (
        f"due on {commitment.data['due_date']} (time not stated)" if commitment.data.get("due_date")
        else "no fixed deadline"
    )
    note = _capacity_note(capacity) if capacity else ""
    return f"{remaining} estimated minutes remain; {due}.{note}"


def _interval_start(value) -> datetime:
    if isinstance(value, tuple):
        return value[0]
    return getattr(value, "start_at", None) or value.scheduled_start_at


def _interval_end(value) -> datetime:
    if isinstance(value, tuple):
        return value[1]
    return getattr(value, "end_at", None) or value.scheduled_end_at


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)
