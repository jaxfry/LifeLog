import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils.intervals import interval_seconds
from app.models.auth import User
from app.models.captures import Capture
from app.models.context import LifeArea
from app.models.ingest import Event, RawLog
from app.services.context import link_target, set_policy
from app.services.history import recorded_history, recorded_time
from app.services.kernel import create_entity, create_relation
from app.services.tools import execute_tool

T0 = datetime(2026, 1, 1, 23, 30)


async def _event(session: AsyncSession, owner: User, start: datetime, end: datetime, app: str) -> Event:
    raw = RawLog(
        owner_user_id=owner.id, device_id="desktop", extension_id="com.lifelog.aw",
        payload={}, payload_hash=uuid.uuid4().hex,
    )
    session.add(raw)
    await session.flush()
    event = Event(
        owner_user_id=owner.id, source_log_id=raw.id, event_type="app_usage",
        start_time=start, end_time=end, data={"app": app},
    )
    session.add(event)
    await session.flush()
    return event


@pytest.mark.unit
def test_union_handles_overlap_adjacency_and_mixed_timezones() -> None:
    assert interval_seconds([
        (T0, T0 + timedelta(hours=1)),
        (T0.replace(tzinfo=UTC) + timedelta(minutes=30), T0.replace(tzinfo=UTC) + timedelta(hours=2)),
        (T0 + timedelta(hours=2), T0 + timedelta(hours=3)),
    ]) == 10_800


@pytest.mark.integration
async def test_history_uses_occurrence_time_union_and_stable_cursor(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    first = await _event(session, mock_user, T0, T0 + timedelta(hours=1), "Editor")
    second = await _event(session, mock_user, T0, T0 + timedelta(minutes=45), "Browser")
    third = await _event(session, mock_user, T0 + timedelta(minutes=30), T0 + timedelta(hours=2), "Editor")
    other = User(username="other-history-owner", hashed_password="x")
    session.add(other)
    await session.flush()
    await _event(session, other, T0, T0 + timedelta(hours=3), "Secret")
    await session.commit()
    start, end = T0 + timedelta(minutes=15), T0 + timedelta(hours=1, minutes=15)
    result = await recorded_time(session, owner_user_id=mock_user.id, start_at=start, end_at=end)
    assert result["total_seconds"] == 3600
    assert result["groups"] == [{"label": "Editor", "seconds": 3600}, {"label": "Browser", "seconds": 1800}]
    assert result["complete_coverage"] is False
    seen = []
    cursor = None
    while True:
        page = await recorded_history(
            session, owner_user_id=mock_user.id, start_at=start, end_at=end, limit=1, cursor=cursor,
        )
        seen.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 3
    assert set(seen) == {str(first.id), str(second.id), str(third.id)}
    response = await async_client.get("/api/v1/history/time", params={
        "start_at": start.replace(tzinfo=UTC).isoformat(), "end_at": end.replace(tzinfo=UTC).isoformat(),
    })
    assert response.status_code == 200, response.text
    assert response.json()["total_seconds"] == 3600


@pytest.mark.integration
async def test_history_coverage_and_graph_exclude_private_area_data(
    session: AsyncSession, mock_user: User,
) -> None:
    area = LifeArea(user_id=mock_user.id, slug="history-school", name="School")
    session.add(area)
    await session.flush()
    visible = await _event(session, mock_user, T0, T0 + timedelta(minutes=30), "Editor")
    private = await _event(session, mock_user, T0, T0 + timedelta(hours=2), "Secret")
    for event in (visible, private):
        await link_target(session, area.id, "event", event.id)
    await set_policy(session, mock_user.id, "event", private.id, visibility="private")
    root = await create_entity(session, entity_type="course", name="School root", owner_user_id=mock_user.id)
    hidden = await create_entity(session, entity_type="person", name="Private person", owner_user_id=mock_user.id)
    for entity in (root, hidden):
        await link_target(session, area.id, "entity", entity.id)
    await set_policy(session, mock_user.id, "entity", hidden.id, visibility="private")
    await create_relation(session, root.id, "entity", "related_to", hidden.id, "entity")
    await session.commit()
    result = await recorded_time(
        session, owner_user_id=mock_user.id, area_id=area.id, start_at=T0, end_at=T0 + timedelta(hours=3),
    )
    assert result["total_seconds"] == 1800
    coverage = await execute_tool(session, user_id=mock_user.id, area_id=area.id, name="inspect_coverage", arguments={
        "occurred_from": T0.isoformat(), "occurred_until": (T0 + timedelta(hours=3)).isoformat(),
    })
    assert coverage["events_by_type"] == {"app_usage": 1}
    graph = await execute_tool(session, user_id=mock_user.id, area_id=area.id, name="traverse_graph", arguments={
        "entity_name": root.name, "limit": 1,
    })
    assert graph["relations"] == []
    assert hidden.name not in graph["neighbors"]
    assert graph["truncated"] is False


@pytest.mark.integration
async def test_relation_duration_unions_corroborating_and_cross_entity_intervals(
    session: AsyncSession, mock_user: User,
) -> None:
    root = await create_entity(session, entity_type="project", name="LifeLog history", owner_user_id=mock_user.id)
    other = await create_entity(session, entity_type="project", name="Other history", owner_user_id=mock_user.id)
    for target, start, end in (
        (root, T0, T0 + timedelta(hours=1)),
        (root, T0 + timedelta(minutes=30), T0 + timedelta(hours=2)),
        (other, T0, T0 + timedelta(hours=1)),
    ):
        event = await _event(session, mock_user, start, end, "Editor")
        await create_relation(
            session, event.id, "event", "worked_on", target.id, "entity",
            occurred_from=start, occurred_until=end, source_event_id=event.id,
        )
    await session.commit()
    result = await execute_tool(session, user_id=mock_user.id, area_id=None, name="calculate_duration", arguments={
        "predicate": "worked_on", "entity_type": "project",
    })
    assert result["total_seconds"] == 7200
    assert sorted(item["seconds"] for item in result["per_entity"]) == [3600, 7200]


@pytest.mark.integration
async def test_known_idle_only_subtracts_from_matching_device_and_legacy_duration_is_clipped(
    session: AsyncSession, mock_user: User,
) -> None:
    activity = await _event(session, mock_user, T0, T0 + timedelta(hours=1), "Editor")
    activity.end_time = None
    activity.data = {"app": "Editor", "duration": 3600}
    idle = await _event(session, mock_user, T0 + timedelta(minutes=15), T0 + timedelta(minutes=45), "Idle")
    idle.event_type, idle.data = "device_status", {"status": "afk"}
    unrelated = await _event(session, mock_user, T0, T0 + timedelta(hours=1), "Other")
    unrelated.event_type, unrelated.data = "device_status", {"status": "afk"}
    raw = await session.get(RawLog, unrelated.source_log_id)
    raw.device_id = "other-device"
    await session.commit()
    result = await recorded_time(session, owner_user_id=mock_user.id,
                                 start_at=T0 + timedelta(minutes=5), end_at=T0 + timedelta(hours=1))
    assert result["total_seconds"] == 1500
    assert result["known_idle_subtracted"] is True


@pytest.mark.integration
async def test_rewind_includes_universal_captures_and_respects_exclusion(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    await _event(session, mock_user, T0, T0 + timedelta(minutes=10), "Editor")
    await session.commit()
    ids = []
    for text in ("A lifetime memory", "Excluded original"):
        response = await async_client.post("/api/v1/input", json={"text": text, "captured_at": T0.isoformat()})
        assert response.status_code == 201, response.text
        ids.append(response.json()["capture"]["id"])
    excluded = await async_client.patch(f"/api/v1/captures/{ids[1]}/privacy", json={"excluded": True})
    assert excluded.status_code == 200, excluded.text
    seen = []
    cursor = None
    while True:
        page = await recorded_history(session, owner_user_id=mock_user.id, start_at=T0,
                                      end_at=T0 + timedelta(hours=1), limit=1, cursor=cursor)
        seen.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 2
    note = next(item for item in seen if item["source_type"] == "capture")
    assert note["text"] == "A lifetime memory"
    assert note["recorded_seconds"] is None
    assert await session.get(Capture, uuid.UUID(ids[1])) is not None
