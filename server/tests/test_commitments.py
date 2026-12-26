import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.files import Commitment, CommitmentProgress, Notification, PlanBlock
from app.models.planning import PlannerRun, WorkSession


@pytest.mark.integration
@pytest.mark.parametrize("receipt_status", ["delivered", "dismissed"])
async def test_task_edits_preserve_reminder_receipts_and_shared_identity(
    session, mock_user, async_client: AsyncClient, receipt_status: str,
) -> None:
    words = "Remind me to renew passport due tomorrow at 3 PM"
    response = await async_client.post("/api/v1/input", json={"text": words})
    assert response.status_code == 201, response.text
    from tests.reader_fixtures import obligation, read_batch

    await read_batch(session, obligation(words, "Renew passport", "tomorrow at 3 PM", remind=True))
    record = (await session.execute(select(Commitment))).scalars().one()
    notification = (await session.execute(select(Notification))).scalars().one()
    response = await async_client.patch(f"/api/v1/commitments/{record.id}", json={"description": "Bring photo"})
    assert response.status_code == 200, response.text
    assert len((await session.execute(select(Notification))).scalars().all()) == 1
    # Phone acks are device-bound: register the install first.
    await async_client.post("/api/v1/notifications/clients/register",
        json={"client_id": "ios-test", "client_kind": "phone"})
    endpoint = "delivered" if receipt_status == "delivered" else "dismiss"
    response = await async_client.post(f"/api/v1/notifications/{notification.id}/{endpoint}",
        json={"client_id": "ios-test", "client_kind": "phone"})
    assert response.status_code == 200, response.text
    response = await async_client.patch(f"/api/v1/commitments/{record.id}", json={"title": "Renew my passport"})
    assert response.status_code == 200, response.text
    await session.refresh(notification)
    if receipt_status == "delivered":
        # The phone holds the old title: the same single reminder returns to
        # pending/awaiting_phone_sync until the phone acks the new copy,
        # rather than the server claiming a stale alert is synced.
        assert notification.status == "pending"
        state = (await async_client.get(f"/api/v1/commitments/{record.id}/reminder")).json()
        assert state["state"] == "awaiting_phone_sync"
        assert (await async_client.post(
            f"/api/v1/notifications/{notification.id}/delivered",
                json={"client_id": "ios-test", "client_kind": "phone"})).status_code == 200
        await session.refresh(notification)
        assert notification.status == "delivered"
    else:
        assert notification.status == receipt_status
    assert (await async_client.get("/api/v1/notifications")).json() == []
    block = PlanBlock(owner_user_id=mock_user.id, commitment_id=record.id, status="accepted",
                      start_at=datetime(2027, 3, 1), end_at=datetime(2027, 3, 1, 0, 15))
    session.add(block)
    await session.commit()
    # A genuinely different deadline can have one new reminder.
    response = await async_client.patch(f"/api/v1/commitments/{record.id}", json={
        "due_at": (record.due_at + timedelta(days=1)).isoformat(),
    })
    assert response.status_code == 200, response.text
    assert len((await async_client.get("/api/v1/notifications")).json()) == 1
    await session.refresh(block)
    assert block.status == "cancelled"


@pytest.mark.integration
async def test_generic_task_uses_quiet_hours_and_completion_cancels_future_block(
    session, mock_user, async_client: AsyncClient,
) -> None:
    response = await async_client.put("/api/v1/planning/profile", json={
        "timezone": "America/Vancouver", "quiet_hours": {"start": "22:00", "end": "07:00"},
    })
    assert response.status_code == 200, response.text
    response = await async_client.post("/api/v1/commitments", json={
        "title": "Renew passport", "due_at": "2027-03-02T06:00:00Z",
    })
    assert response.status_code == 201, response.text
    record_id = uuid.UUID(response.json()["id"])
    notice = (await session.execute(select(Notification))).scalars().one()
    local = notice.scheduled_for.replace(tzinfo=UTC).astimezone(ZoneInfo("America/Vancouver"))
    assert local.strftime("%H:%M") == "21:59"
    assert notice.scheduled_for < datetime(2027, 3, 1, 6)
    block = PlanBlock(owner_user_id=mock_user.id, commitment_id=record_id, status="accepted",
                      start_at=datetime(2027, 3, 1), end_at=datetime(2027, 3, 1, 0, 15))
    session.add(block)
    await session.commit()
    response = await async_client.patch(f"/api/v1/commitments/{record_id}", json={"status": "completed"})
    assert response.status_code == 200, response.text
    await session.refresh(block)
    assert block.status == "cancelled"


@pytest.mark.integration
async def test_disabling_class_prompts_cancels_existing_queue(
    session, mock_user, async_client: AsyncClient,
) -> None:
    response = await async_client.put("/api/v1/planning/profile", json={
        "timezone": "UTC", "data": {"class_capture_reminders": True},
    })
    assert response.status_code == 200, response.text
    notice = Notification(owner_user_id=mock_user.id, kind="class_recording_suggestion",
                          title="Class starts soon", scheduled_for=datetime(2027, 1, 1))
    session.add(notice)
    await session.commit()
    assert len((await async_client.get("/api/v1/notifications")).json()) == 1
    response = await async_client.put("/api/v1/planning/profile", json={
        "timezone": "UTC", "data": {"class_capture_reminders": False},
    })
    assert response.status_code == 200, response.text
    assert (await async_client.get("/api/v1/notifications")).json() == []
    await session.refresh(notice)
    assert notice.status == "cancelled"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_commitment_lifecycle_and_notification(mock_user, async_client: AsyncClient):
    due = datetime.now(UTC) + timedelta(days=1)
    response = await async_client.post(
        "/api/v1/commitments",
        json={"title": "Review the report", "due_at": due.isoformat()},
    )
    assert response.status_code == 201
    commitment = response.json()
    assert commitment["status"] == "planned"

    response = await async_client.post(
        f"/api/v1/commitments/{commitment['id']}/progress",
        json={"amount": 30, "unit": "minutes", "note": "Reviewed the introduction"},
    )
    assert response.status_code == 201
    assert response.json()["amount"] == 30

    response = await async_client.get(f"/api/v1/commitments/{commitment['id']}/progress")
    assert len(response.json()) == 1

    response = await async_client.get("/api/v1/notifications")
    assert response.status_code == 200
    assert response.json()[0]["commitment_id"] == commitment["id"]

    response = await async_client.patch(
        f"/api/v1/commitments/{commitment['id']}",
        json={"status": "completed"},
    )
    assert response.status_code == 200
    assert response.json()["completed_at"] is not None

    response = await async_client.get("/api/v1/notifications")
    assert response.json() == []


@pytest.mark.asyncio
async def test_commitments_require_authentication(async_client: AsyncClient):
    response = await async_client.get("/api/v1/commitments")
    assert response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.integration
async def test_planner_uses_estimate_and_recorded_progress(mock_user, async_client: AsyncClient):
    response = await async_client.post(
        "/api/v1/commitments",
        json={
            "title": "Prepare presentation",
            "due_at": "2026-09-03T17:00:00Z",
            "data": {"estimated_minutes": 90},
        },
    )
    commitment = response.json()
    await async_client.post(
        f"/api/v1/commitments/{commitment['id']}/progress",
        json={"amount": 30, "unit": "minutes"},
    )

    response = await async_client.post(
        "/api/v1/plan/generate",
        json={
            "start_at": "2026-09-01T09:00:00Z",
            "end_at": "2026-09-02T18:00:00Z",
            "daily_capacity_minutes": 60,
            "block_minutes": 30,
        },
    )
    assert response.status_code == 200
    blocks = response.json()
    assert len(blocks) == 2
    assert all(block["commitment_id"] == commitment["id"] for block in blocks)

    response = await async_client.patch(f"/api/v1/plan/{blocks[0]['id']}", json={"status": "accepted"})
    assert response.status_code == 200
    assert response.json()["status"] == "accepted"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_planner_lineage_breakdown_and_confirmed_focus_progress(
    mock_user,
    async_client: AsyncClient,
    session,
):
    profile = await async_client.put(
        "/api/v1/planning/profile",
        json={
            "timezone": "America/Vancouver",
            "daily_capacity_minutes": {"monday": 90},
            "preferred_block_minutes": [15, 25],
            "buffer_days": 1,
        },
    )
    assert profile.status_code == 200
    commitment = (
        await async_client.post(
            "/api/v1/commitments",
            json={"title": "Physics lab", "due_at": "2026-09-05T20:00:00Z"},
        )
    ).json()
    item = await async_client.post(
        f"/api/v1/commitments/{commitment['id']}/breakdown",
        json={"title": "Analyze results", "estimated_minutes": 40},
    )
    assert item.status_code == 201
    started = await async_client.post(
        "/api/v1/focus/start",
        json={
            "commitment_id": commitment["id"],
            "breakdown_item_id": item.json()["id"],
            "planned_minutes": 25,
        },
    )
    assert started.status_code == 201
    work_session = await session.get(WorkSession, uuid.UUID(started.json()["id"]))
    work_session.started_at -= timedelta(minutes=12)
    session.add(work_session)
    await session.commit()
    finished = await async_client.post(
        f"/api/v1/focus/{started.json()['id']}/finish",
        json={"status": "completed", "complete_breakdown_item": True},
    )
    assert finished.status_code == 200
    progress = (await session.execute(select(CommitmentProgress))).scalars().one()
    assert progress.origin == "timer"
    assert progress.confirmation_state == "confirmed"
    assert progress.amount >= 12

    generated = await async_client.post(
        "/api/v1/plan/generate",
        json={
            "start_at": "2026-09-01T16:00:00Z",
            "end_at": "2026-09-03T23:00:00Z",
            "daily_capacity_minutes": 60,
            "block_minutes": 20,
        },
    )
    assert generated.status_code == 200, generated.text
    blocks = (await session.execute(select(PlanBlock))).scalars().all()
    runs = (await session.execute(select(PlannerRun))).scalars().all()
    assert runs and runs[-1].status == "completed"
    assert all(block.planner_run_id is not None for block in blocks)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_focus_can_explicitly_finish_assignment(mock_user, async_client: AsyncClient, session):
    commitment = (
        await async_client.post(
            "/api/v1/commitments",
            json={"title": "English outline", "due_at": "2026-09-05T20:00:00Z"},
        )
    ).json()
    started = await async_client.post(
        "/api/v1/focus/start",
        json={"commitment_id": commitment["id"], "planned_minutes": 5},
    )
    finished = await async_client.post(
        f"/api/v1/focus/{started.json()['id']}/finish",
        json={"status": "completed", "complete_commitment": True},
    )
    assert finished.status_code == 200
    persisted = await session.get(Commitment, uuid.UUID(commitment["id"]))
    assert persisted is not None and persisted.status == "completed"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_blocked_focus_skips_linked_block_and_replans(
    mock_user,
    async_client: AsyncClient,
    session,
):
    now = datetime.now(UTC).replace(microsecond=0)
    commitment = (
        await async_client.post(
            "/api/v1/commitments",
            json={
                "title": "Calculus practice",
                "due_at": (now + timedelta(days=3)).isoformat(),
                "data": {"estimated_minutes": 60},
            },
        )
    ).json()
    generated = await async_client.post(
        "/api/v1/plan/generate",
        json={
            "start_at": now.isoformat(),
            "end_at": (now + timedelta(days=2)).isoformat(),
            "daily_capacity_minutes": 60,
            "block_minutes": 30,
        },
    )
    assert generated.status_code == 200, generated.text
    original = generated.json()[0]
    accepted = await async_client.patch(
        f"/api/v1/plan/{original['id']}",
        json={"status": "accepted"},
    )
    assert accepted.status_code == 200
    started = await async_client.post(
        "/api/v1/focus/start",
        json={"commitment_id": commitment["id"], "planned_minutes": 5},
    )
    assert started.status_code == 201, started.text
    finished = await async_client.post(
        f"/api/v1/focus/{started.json()['id']}/finish",
        json={"status": "blocked", "note": "Need the formula sheet"},
    )
    assert finished.status_code == 200, finished.text

    old_block = await session.get(PlanBlock, uuid.UUID(original["id"]))
    assert old_block is not None and old_block.status == "skipped"
    current = (
        await session.execute(
            select(PlanBlock).where(
                PlanBlock.commitment_id == uuid.UUID(commitment["id"]),
                PlanBlock.status == "suggested",
            )
        )
    ).scalars().all()
    assert current
    runs = (await session.execute(select(PlannerRun))).scalars().all()
    assert len(runs) >= 2


@pytest.mark.asyncio
@pytest.mark.integration
async def test_planner_honors_local_availability_weekday_capacity_and_buffer(
    mock_user,
    async_client: AsyncClient,
):
    await async_client.put(
        "/api/v1/planning/profile",
        json={
            "timezone": "America/Vancouver",
            "daily_capacity_minutes": {"monday": 30},
            "preferred_block_minutes": [15, 30],
            "buffer_days": 1,
        },
    )
    response = await async_client.post(
        "/api/v1/planning/availability",
        json={
            "weekday": 0,
            "starts_at": "16:00:00",
            "ends_at": "17:00:00",
            "kind": "available",
        },
    )
    assert response.status_code == 201
    commitment = (
        await async_client.post(
            "/api/v1/commitments",
            json={
                "title": "English draft",
                "due_at": "2026-09-09T23:00:00Z",
                "data": {"estimated_minutes": 90},
            },
        )
    ).json()
    response = await async_client.post(
        "/api/v1/plan/generate",
        json={
            "start_at": "2026-09-07T07:00:00Z",
            "end_at": "2026-09-09T23:00:00Z",
            "daily_capacity_minutes": 120,
            "block_minutes": 30,
        },
    )
    assert response.status_code == 200, response.text
    blocks = response.json()
    assert len(blocks) == 1
    assert blocks[0]["commitment_id"] == commitment["id"]
    assert blocks[0]["start_at"] == "2026-09-07T23:00:00"
    assert blocks[0]["end_at"] == "2026-09-07T23:30:00"
