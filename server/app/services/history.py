"""Bounded owner/policy-scoped rewind of observations, independent of an AI model."""

import base64
import heapq
import json
import uuid
from bisect import bisect_right
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta

from sqlalchemy import and_, literal, or_, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select
from sqlmodel import select

from app.core.utils.intervals import Interval, OrderedIntervalTotal, naive_utc
from app.models.captures import Capture
from app.models.context import MemoryPolicy
from app.models.ingest import Event, RawLog
from app.services.context import disclosure_clause, scoped_targets_query

HISTORY_BATCH_SIZE = 1_000


async def recorded_history(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    start_at: datetime,
    end_at: datetime,
    area_id: uuid.UUID | None = None,
    event_types: list[str] | None = None,
    limit: int = 100,
    cursor: str | None = None,
    moments_only: bool = False,
) -> dict:
    """Rewind by occurrence time; upload time never determines the historical window."""
    start_at, end_at = _window(start_at, end_at)
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    events = await _statement(session, owner_user_id, start_at, end_at, area_id, event_types)
    if moments_only:
        events = events.where(Event.event_type.notin_([
            "app_usage", "browsing", "device_status", "desktop_context", "browser_context", "media_playback",
        ]))
    events = events.with_only_columns(
        Event.id.label("id"), Event.start_time.label("occurred_at"), Event.end_time.label("ended_at"),
        Event.event_type.label("event_type"), Event.data.label("data"), literal(None).label("text"),
        Event.source_log_id.label("source_log_id"), RawLog.source_connection_id.label("source_connection_id"),
        RawLog.extension_id.label("extension_id"), RawLog.device_id.label("device_id"),
        RawLog.received_at.label("received_at"), literal("event").label("source_type"),
    )
    captures = select(
        Capture.id, Capture.captured_at.label("occurred_at"), literal(None).label("ended_at"),
        Capture.kind.label("event_type"), Capture.classification.label("data"), Capture.text_content.label("text"),
        literal(None).label("source_log_id"), Capture.source_connection_id,
        literal("capture").label("extension_id"), Capture.device_id,
        Capture.created_at.label("received_at"), literal("capture").label("source_type"),
    ).where(
        Capture.user_id == owner_user_id, Capture.captured_at >= start_at, Capture.captured_at < end_at,
        disclosure_clause(owner_user_id, "capture", Capture.id, area_id),
        or_(Capture.privacy["excluded"].as_boolean().is_(None),
            Capture.privacy["excluded"].as_boolean() == False),
        # A source note already has an Event with the same original and timestamp.
        Capture.context_hints["source_event_id"].as_string().is_(None),
    )
    if event_types is not None:
        captures = captures.where(Capture.kind.in_(event_types))
    if area_id is not None:
        captures = captures.where(Capture.id.in_(scoped_targets_query(
            area_id=area_id, user_id=owner_user_id, target_type="capture"
        )))
    observations = union_all(events, captures).subquery()
    statement = select(observations)
    if cursor:
        try:
            value = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
            position, event_id = naive_utc(datetime.fromisoformat(value[0])), uuid.UUID(value[1])
        except (ValueError, TypeError, IndexError, KeyError, UnicodeError) as exc:
            raise ValueError("Invalid history cursor") from exc
        statement = statement.where(
            or_(observations.c.occurred_at < position,
                and_(observations.c.occurred_at == position, observations.c.id < event_id))
        )
    rows = (await session.execute(statement.order_by(
        observations.c.occurred_at.desc(), observations.c.id.desc()
    ).limit(limit + 1))).mappings().all()
    more = len(rows) > limit
    rows = rows[:limit]
    items = []
    for row in rows:
        scheduled = row["event_type"] in {"calendar", "calendar_event"}
        interval = _clip_interval(row["occurred_at"], row["ended_at"], row["data"], start_at, end_at)
        if row["occurred_at"] < start_at and interval is None:
            continue
        items.append({
            "id": str(row["id"]), "event_type": row["event_type"], "source_type": row["source_type"],
            "occurred_at": row["occurred_at"].isoformat(),
            "ended_at": row["ended_at"].isoformat() if row["ended_at"] else None,
            "recorded_seconds": (interval[1] - interval[0]).total_seconds() if interval and not scheduled else None,
            "scheduled_seconds": (interval[1] - interval[0]).total_seconds() if interval and scheduled else None,
            "record_kind": "planned" if scheduled else "observed",
            "data": row["data"] or {}, "text": row["text"],
            "source_log_id": str(row["source_log_id"]) if row["source_log_id"] else None,
            "source_connection_id": str(row["source_connection_id"]) if row["source_connection_id"] else None,
            "extension_id": row["extension_id"], "device_id": row["device_id"],
            "received_at": row["received_at"].isoformat(),
        })
    last = rows[-1] if rows else None
    next_cursor = (
        base64.urlsafe_b64encode(json.dumps([last["occurred_at"].isoformat(), str(last["id"])]).encode()).decode()
        if more else None
    )
    return {"items": items, "next_cursor": next_cursor, "start_at": start_at.isoformat(), "end_at": end_at.isoformat()}


async def recorded_time(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    start_at: datetime,
    end_at: datetime,
    area_id: uuid.UUID | None = None,
    area_ids: list[uuid.UUID] | None = None,
    event_types: list[str] | None = None,
    group_by: str = "app",
) -> dict:
    """Measure recorded intervals without overlap inflation or assumed complete coverage."""
    start_at, end_at = _window(start_at, end_at)
    if group_by not in {"app", "event_type", "device"}:
        raise ValueError("group_by must be app, event_type or device")
    event_types = event_types if event_types is not None else ["app_usage"]
    if set(event_types) & {"calendar", "calendar_event"}:
        raise ValueError("Calendar plans are not observed activity; inspect them in history instead")
    effective_areas = list(dict.fromkeys(area_ids)) if area_ids is not None else (
        [area_id] if area_id is not None else None
    )
    statement = await _statement(
        session, owner_user_id, start_at, end_at, area_id, event_types, area_ids=effective_areas
    )
    idle_statement = await _statement(
        session, owner_user_id, start_at, end_at, None, ["device_status"]
    )
    if effective_areas is not None:
        # Neutral device availability applies to every activity lens without
        # needing an artificial School/Work classification on each AFK sample.
        # Explicitly restricted observations still require scoped permission.
        restricted = select(MemoryPolicy.target_id).where(
            MemoryPolicy.user_id == owner_user_id, MemoryPolicy.target_type == "event",
            MemoryPolicy.visibility != "global",
        )
        scoped_clauses = [
            Event.id.in_(scoped_targets_query(area_id=aid, user_id=owner_user_id, target_type="event"))
            for aid in effective_areas
        ]
        idle_statement = idle_statement.where(or_(Event.id.notin_(restricted), *scoped_clauses))
    # Read only normalized interval fields, never the potentially large raw
    # payload repeated on every joined event. No row cap may turn a year total
    # into the first few days while still calling it a total.
    idle_result = _observation_rows(session, idle_statement)
    idle_by_device: dict[str, list[Interval]] = {}
    try:
        async for started, ended, data, _, device_id in idle_result:
            if (data or {}).get("status") != "afk":
                continue
            interval = _clip_interval(started, ended, data, start_at, end_at)
            if interval is not None:
                ranges = idle_by_device.setdefault(device_id, [])
                if ranges and interval[0] <= ranges[-1][1]:
                    ranges[-1] = (ranges[-1][0], max(ranges[-1][1], interval[1]))
                else:
                    ranges.append(interval)
    finally:
        await idle_result.aclose()
    idle_ends = {device: [end for _, end in ranges] for device, ranges in idle_by_device.items()}
    total = OrderedIntervalTotal()
    groups: dict[str, OrderedIntervalTotal] = {}
    pending: list[tuple[datetime, datetime, str]] = []
    unknown = observations = 0
    idle_subtracted = False
    result = _observation_rows(session, statement)
    try:
        async for started, ended, data, event_type, device_id in result:
            interval = _clip_interval(started, ended, data, start_at, end_at)
            if interval is None:
                if started >= start_at:
                    unknown += 1
                    observations += 1
            else:
                observations += 1
                label = str((data or {}).get("app") or "Unknown app") if group_by == "app" else (
                    event_type if group_by == "event_type" else device_id
                )
                groups.setdefault(label, OrderedIntervalTotal())
                active_seconds = 0.0
                for left, right in _active_fragments(
                    interval, idle_by_device.get(device_id, []), idle_ends.get(device_id, [])
                ):
                    active_seconds += (right - left).total_seconds()
                    heapq.heappush(pending, (left, right, label))
                idle_subtracted |= active_seconds < (interval[1] - interval[0]).total_seconds()
                # AFK subtraction can move a fragment beyond the next event's
                # start. Sweep actual fragment starts across devices/apps so
                # overlap union stays correct even in that case.
            boundary = max(started, start_at)
            while pending and pending[0][0] <= boundary:
                left, right, label = heapq.heappop(pending)
                total.add(left, right)
                groups[label].add(left, right)
        while pending:
            left, right, label = heapq.heappop(pending)
            total.add(left, right)
            groups[label].add(left, right)
    finally:
        await result.aclose()
    seconds = total.seconds
    return {
        "start_at": start_at.isoformat(), "end_at": end_at.isoformat(),
        "metric": "union of recorded activity intervals", "total_seconds": seconds,
        "groups": sorted([
            {"label": label, "seconds": value.seconds} for label, value in groups.items()
        ], key=lambda item: (-item["seconds"], item["label"])),
        "group_by": group_by, "event_types": event_types,
        "observation_count": observations, "unknown_duration_count": unknown,
        "truncated": False, "complete_coverage": False, "recorded_observations_complete": True,
        "idle_coverage_truncated": False, "known_idle_subtracted": idle_subtracted,
        "seconds_without_matching_observations": max((end_at - start_at).total_seconds() - seconds, 0),
        "interpretation": (
            "Recorded observations are not proof of attention or task completion. "
            "Groups may overlap, so their totals need not sum to the union. "
            "Unobserved periods may reflect inactivity, missing collectors or excluded data."
        ),
    }


async def _observation_rows(
    session: AsyncSession, statement: Select,
) -> AsyncIterator[tuple[datetime, datetime | None, dict, str, str]]:
    """Stream every normalized interval in bounded batches without a row cap."""
    fields = (Event.start_time, Event.end_time, Event.data, Event.event_type, RawLog.device_id)
    result = await session.stream(statement.with_only_columns(*fields).order_by(
        Event.start_time, Event.id,
    ).execution_options(yield_per=HISTORY_BATCH_SIZE))
    try:
        async for row in result:
            yield row[0], row[1], row[2], row[3], row[4]
    finally:
        await result.close()


def _window(start_at: datetime, end_at: datetime) -> tuple[datetime, datetime]:
    start_at, end_at = naive_utc(start_at), naive_utc(end_at)
    if end_at <= start_at:
        raise ValueError("end_at must be after start_at")
    return start_at, end_at


async def _statement(
    session: AsyncSession, owner_user_id: uuid.UUID, start_at: datetime,
    end_at: datetime, area_id: uuid.UUID | None, event_types: list[str] | None,
    area_ids: list[uuid.UUID] | None = None,
) -> Select:
    effective_areas = list(dict.fromkeys(area_ids)) if area_ids is not None else (
        [area_id] if area_id is not None else None
    )
    statement = select(Event, RawLog).join(RawLog, Event.source_log_id == RawLog.id).where(
        Event.owner_user_id == owner_user_id, Event.is_superseded == False,
        or_(RawLog.owner_user_id == owner_user_id, RawLog.owner_user_id.is_(None)),
        Event.start_time < end_at, or_(Event.end_time > start_at, Event.start_time >= start_at,
            and_(Event.end_time.is_(None), Event.start_time >= start_at - timedelta(days=1),
                 Event.data["duration"].as_string().is_not(None))),
    )
    from app.services.context import has_restrictions

    if effective_areas is None:
        if await has_restrictions(session, owner_user_id, None):
            statement = statement.where(disclosure_clause(owner_user_id, "event", Event.id, None))
    else:
        area_filters = [
            and_(
                disclosure_clause(owner_user_id, "event", Event.id, aid),
                Event.id.in_(scoped_targets_query(area_id=aid, user_id=owner_user_id, target_type="event")),
            )
            for aid in effective_areas
        ]
        statement = statement.where(or_(*area_filters) if area_filters else False)
    if event_types is not None:
        statement = statement.where(Event.event_type.in_(event_types))
    return statement


def _clip_interval(
    started_at: datetime, ended_at: datetime | None, data: dict | None,
    start_at: datetime, end_at: datetime,
) -> Interval | None:
    if ended_at is None:
        duration = (data or {}).get("duration")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool) and 0 < duration <= 86_400:
            ended_at = started_at + timedelta(seconds=duration)
    if ended_at is None:
        return None
    start, end = max(started_at, start_at), min(ended_at, end_at)
    return (start, end) if end > start else None


def _active_fragments(interval: Interval, idle: list[Interval], idle_ends: list[datetime]) -> Iterator[Interval]:
    """Subtract indexed disjoint idle windows without rescanning a lifetime for each event."""
    cursor, end = interval
    index = bisect_right(idle_ends, cursor)
    while index < len(idle) and idle[index][0] < end:
        left, right = idle[index]
        if left > cursor:
            yield cursor, min(left, end)
        cursor = max(cursor, right)
        if cursor >= end:
            return
        index += 1
    if cursor < end:
        yield cursor, end
