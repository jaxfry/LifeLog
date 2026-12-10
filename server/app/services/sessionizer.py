from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.core.logger import get_logger
from app.models.ingest import Event
from app.models.processing import Session

logger = get_logger(__name__)


def _logical_date(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d")


async def run_sessionizer(session: AsyncSession) -> int:
    """
    Find un-sessioned events and group them into sessions.
    Returns the number of sessions created.
    """
    statement = (
        select(Event)
        .where(Event.is_superseded == False)
        .where(Event.session_id.is_(None))
        .order_by(Event.start_time.asc())
    )
    result = await session.execute(statement)
    events = result.scalars().all()

    if not events:
        return 0

    # Repartition only affected owner/logical-day windows. Looking solely at
    # unassigned records makes streaming and bulk imports produce different
    # sessions, and misses an AFK interval uploaded after the window activity.
    from app.core.lifecycle_lock import lock_memory

    touched = {(event.owner_user_id, event.logical_date or _logical_date(event.start_time)) for event in events}
    events = []
    for owner, day in sorted(touched, key=lambda item: (str(item[0]), item[1])):
        await lock_memory(session, owner)
        day_start = datetime.fromisoformat(day)
        day_events = (await session.execute(select(Event).where(
            Event.owner_user_id == owner, Event.is_superseded == False,
            or_(Event.logical_date == day, and_(Event.logical_date.is_(None),
                Event.start_time >= day_start, Event.start_time < day_start + timedelta(days=1))),
        ).order_by(Event.start_time, Event.id))).scalars().all()
        events.extend(day_events)
    groups: list[list[Event]] = []
    idle_groups: list[list[Event]] = []
    by_owner: dict[object, list[Event]] = {}
    for event in events:
        by_owner.setdefault(event.owner_user_id, []).append(event)
    for owner_events in by_owner.values():
        owner_groups, owner_idle_groups = _partition_session_groups(owner_events)
        groups.extend(owner_groups)
        idle_groups.extend(owner_idle_groups)

    sessions_created = 0
    previous_ids = {event.session_id for event in events if event.session_id is not None}
    reused = set()
    for group, kind in [*((group, "activity") for group in groups), *((group, "idle") for group in idle_groups)]:
        start_time = min(e.start_time for e in group)
        end_time = max((e.end_time or e.start_time) for e in group)

        candidates = sorted(
            {event.session_id for event in group if event.session_id and event.session_id not in reused}, key=str,
        )
        ses = await session.get(Session, candidates[0]) if candidates else None
        changed = True
        if ses is not None:
            old_ids = set((await session.execute(select(Event.id).where(Event.session_id == ses.id))).scalars())
            changed = old_ids != {event.id for event in group} or ses.kind != kind
            reused.add(ses.id)
            if changed:
                await _withdraw_session_timeline(session, ses)
        else:
            ses = Session(owner_user_id=group[0].owner_user_id, start_time=start_time, end_time=end_time)
            sessions_created += 1
        ses.start_time, ses.end_time, ses.kind = start_time, end_time, kind
        ses.logical_date = group[0].logical_date or _logical_date(start_time)
        if changed:
            ses.status = "pending" if kind == "activity" else "completed"
            ses.processing_status = "ready" if kind == "activity" else "completed"
            ses.retry_count = 0
            ses.updated_at = datetime.now(UTC).replace(tzinfo=None)
        session.add(ses)
        await session.flush()

        for evt in group:
            evt.session_id = ses.id
            evt.logical_date = evt.logical_date or _logical_date(evt.start_time)
            session.add(evt)

    for identifier in previous_ids - reused:
        old = await session.get(Session, identifier)
        await _withdraw_session_timeline(session, old)
        old.status, old.processing_status = "superseded", "completed"
        session.add(old)

    await session.commit()
    logger.info(
        "Sessionizer: %d events -> %d sessions", len(events), sessions_created
    )
    return sessions_created


async def _withdraw_session_timeline(session: AsyncSession, episode: Session) -> None:
    from app.models.processing import TimelineEntry
    from app.services.memory_dependencies import invalidate

    if episode.owner_user_id is None:
        return
    entries = (await session.execute(select(TimelineEntry.id).where(
        TimelineEntry.session_id == episode.id,
    ))).scalars().all()
    for identifier in entries:
        await invalidate(session, episode.owner_user_id, {("timeline", identifier)})


def _group_into_sessions(events: list[Event]) -> list[list[Event]]:
    groups, _idle_groups = _partition_session_groups(events)
    return groups


def _partition_session_groups(
    events: list[Event],
) -> tuple[list[list[Event]], list[list[Event]]]:
    """Split active episodes and quarantine watcher noise recorded while AFK."""
    gap_minutes = settings.SESSION_GAP_MINUTES
    max_minutes = settings.SESSION_MAX_MINUTES
    afk_seconds = settings.SESSION_AFK_GAP_MINUTES * 60
    afk_windows = sorted(
        (
            event.start_time,
            event.end_time or event.start_time,
        )
        for event in events
        if event.event_type == "device_status"
        and (event.data or {}).get("status") == "afk"
        and ((event.end_time or event.start_time) - event.start_time).total_seconds()
        >= afk_seconds
    )

    active_events: list[Event] = []
    idle_groups: list[list[Event]] = [[] for _window in afk_windows]
    for event in events:
        idle_index = next(
            (
                index
                for index, (start, end) in enumerate(afk_windows)
                if start <= event.start_time < end
            ),
            None,
        )
        if idle_index is None:
            active_events.append(event)
        else:
            idle_groups[idle_index].append(event)

    groups: list[list[Event]] = []
    current: list[Event] = []

    for evt in active_events:
        if not current:
            current.append(evt)
            continue

        prev_end = current[-1].end_time or current[-1].start_time
        curr_start = evt.start_time

        gap = (curr_start - prev_end).total_seconds() / 60
        span = (curr_start - current[0].start_time).total_seconds() / 60
        crossed_afk = any(
            prev_end <= afk_start and curr_start >= afk_end
            for afk_start, afk_end in afk_windows
        )

        if (
            gap > gap_minutes
            or crossed_afk
            or span >= max_minutes
            or _crosses_logical_date(current[-1], evt)
            or len(current) >= settings.SESSION_MAX_EVENTS
        ):
            groups.append(current)
            current = [evt]
        else:
            current.append(evt)

    if current:
        groups.append(current)

    groups = _merge_short_tails(groups, afk_windows, max_minutes)
    return groups, [group for group in idle_groups if group]


def _merge_short_tails(
    groups: list[list[Event]],
    afk_windows: list[tuple[datetime, datetime]],
    max_minutes: int,
) -> list[list[Event]]:
    """Avoid tiny episodes created just before a natural AFK boundary."""
    merged: list[list[Event]] = []
    for group in groups:
        duration = (
            max((event.end_time or event.start_time) for event in group)
            - min(event.start_time for event in group)
        ).total_seconds() / 60
        if merged and duration < 15:
            previous = merged[-1]
            previous_end = max(event.end_time or event.start_time for event in previous)
            group_start = min(event.start_time for event in group)
            combined_start = min(event.start_time for event in previous)
            combined_end = max(event.end_time or event.start_time for event in group)
            combined_minutes = (combined_end - combined_start).total_seconds() / 60
            same_logical_date = not _crosses_logical_date(previous[-1], group[0])
            crossed_afk = any(
                previous_end <= afk_start and group_start >= afk_end
                for afk_start, afk_end in afk_windows
            )
            if same_logical_date and not crossed_afk and combined_minutes <= max_minutes + 15:
                previous.extend(group)
                continue
        merged.append(group)
    return merged


def _crosses_logical_date(a: Event, b: Event) -> bool:
    a_date = a.logical_date or _logical_date(a.start_time)
    b_date = b.logical_date or _logical_date(b.start_time)
    return a_date != b_date
