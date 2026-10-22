"""Bounded owner/policy-scoped rewind of observations, independent of an AI model."""

import base64
import json
import uuid
from datetime import datetime, timedelta

from sqlalchemy import and_, literal, or_, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select
from sqlmodel import select

from app.core.utils.intervals import interval_seconds, naive_utc, subtract_intervals
from app.models.captures import Capture
from app.models.ingest import Event, RawLog
from app.services.context import scoped_target_ids

MAX_HISTORY_ROWS = 20_000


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
) -> dict:
    """Rewind by occurrence time; upload time never determines the historical window."""
    start_at, end_at = _window(start_at, end_at)
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    events = await _statement(session, owner_user_id, start_at, end_at, area_id, event_types)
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
        or_(Capture.privacy["excluded"].as_boolean().is_(None),
            Capture.privacy["excluded"].as_boolean() == False),
        # A source note already has an Event with the same original and timestamp.
        Capture.context_hints["source_event_id"].as_string().is_(None),
    )
    if event_types is not None:
        captures = captures.where(Capture.kind.in_(event_types))
    if area_id is not None:
        ids = await scoped_target_ids(session, area_id=area_id, user_id=owner_user_id, target_type="capture")
        captures = captures.where(Capture.id.in_(ids))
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
        interval = _interval(Event(start_time=row["occurred_at"], end_time=row["ended_at"], data=row["data"]),
                             start_at, end_at)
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
    statement = await _statement(session, owner_user_id, start_at, end_at, area_id, event_types)
    rows = (await session.execute(statement.order_by(Event.start_time, Event.id).limit(MAX_HISTORY_ROWS + 1))).all()
    idle_statement = await _statement(
        session, owner_user_id, start_at, end_at, area_id, ["device_status"]
    )
    idle_rows = (await session.execute(idle_statement.limit(MAX_HISTORY_ROWS + 1))).all()
    idle_by_device: dict[str, list[tuple[datetime, datetime]]] = {}
    for event, raw in idle_rows[:MAX_HISTORY_ROWS]:
        if (event.data or {}).get("status") == "afk":
            interval = _interval(event, start_at, end_at)
            if interval is not None:
                idle_by_device.setdefault(raw.device_id, []).append(interval)
    truncated = len(rows) > MAX_HISTORY_ROWS or len(idle_rows) > MAX_HISTORY_ROWS
    intervals = []
    groups: dict[str, list[tuple[datetime, datetime]]] = {}
    unknown = 0
    for event, raw in rows[:MAX_HISTORY_ROWS]:
        interval = _interval(event, start_at, end_at)
        if interval is None:
            unknown += int(event.start_time >= start_at)
            continue
        active = subtract_intervals([interval], idle_by_device.get(raw.device_id, []))
        intervals.extend(active)
        label = str((event.data or {}).get("app") or "Unknown app") if group_by == "app" else (
            event.event_type if group_by == "event_type" else raw.device_id
        )
        groups.setdefault(label, []).extend(active)
    seconds = interval_seconds(intervals)
    return {
        "start_at": start_at.isoformat(), "end_at": end_at.isoformat(),
        "metric": "union of recorded activity intervals", "total_seconds": seconds,
        "groups": sorted([
            {"label": label, "seconds": interval_seconds(values)} for label, values in groups.items()
        ], key=lambda item: (-item["seconds"], item["label"])),
        "group_by": group_by, "event_types": event_types,
        "observation_count": min(len(rows), MAX_HISTORY_ROWS), "unknown_duration_count": unknown,
        "truncated": truncated, "complete_coverage": False,
        "idle_coverage_truncated": len(idle_rows) > MAX_HISTORY_ROWS,
        "known_idle_subtracted": bool(idle_by_device),
        "seconds_without_matching_observations": max((end_at - start_at).total_seconds() - seconds, 0),
        "interpretation": (
            "Recorded observations are not proof of attention or task completion. "
            "Groups may overlap, so their totals need not sum to the union. "
            "Unobserved periods may reflect inactivity, missing collectors or excluded data."
        ),
    }


def _window(start_at: datetime, end_at: datetime) -> tuple[datetime, datetime]:
    start_at, end_at = naive_utc(start_at), naive_utc(end_at)
    if end_at <= start_at:
        raise ValueError("end_at must be after start_at")
    return start_at, end_at


async def _statement(
    session: AsyncSession, owner_user_id: uuid.UUID, start_at: datetime,
    end_at: datetime, area_id: uuid.UUID | None, event_types: list[str] | None,
) -> Select:
    statement = select(Event, RawLog).join(RawLog, Event.source_log_id == RawLog.id).where(
        Event.owner_user_id == owner_user_id, Event.is_superseded == False,
        or_(RawLog.owner_user_id == owner_user_id, RawLog.owner_user_id.is_(None)),
        Event.start_time < end_at, or_(Event.end_time > start_at, Event.start_time >= start_at,
            and_(Event.end_time.is_(None), Event.start_time >= start_at - timedelta(days=1),
                 Event.data["duration"].as_string().is_not(None))),
    )
    if event_types is not None:
        statement = statement.where(Event.event_type.in_(event_types))
    if area_id is not None:
        ids = await scoped_target_ids(session, area_id=area_id, user_id=owner_user_id, target_type="event")
        statement = statement.where(Event.id.in_(ids))
    return statement


def _interval(event: Event, start_at: datetime, end_at: datetime) -> tuple[datetime, datetime] | None:
    ended_at = event.end_time
    if ended_at is None:
        duration = (event.data or {}).get("duration")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool) and 0 < duration <= 86_400:
            ended_at = event.start_time + timedelta(seconds=duration)
    if ended_at is None:
        return None
    start, end = max(event.start_time, start_at), min(ended_at, end_at)
    return (start, end) if end > start else None
