"""Reminder reliability: sync visibility, delivery ledger, missed catch-up.

The trust gap: the server schedules a reminder, but delivery is an iOS local
notification that only exists if the phone syncs after accept. These tests pin
that the gap is visible (awaiting_phone_sync vs synced_to_phone), that every
reminder has a queryable lifecycle ledger, and that a reminder whose time
passes unsynced surfaces as missed instead of silently never firing.
Synthetic data only.
"""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from tests.test_inbox_trust import _phrase, _today, seed_obligation


async def _create(async_client: AsyncClient, **body) -> dict:
    response = await async_client.post("/api/v1/commitments", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def _register_iphone(async_client: AsyncClient) -> None:
    # Phone acks are device-bound: the install registers first.
    response = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": "iphone-1", "client_kind": "phone"},
    )
    assert response.status_code == 200, response.text


async def _reminder(async_client: AsyncClient, commitment_id: str) -> dict:
    response = await async_client.get(f"/api/v1/commitments/{commitment_id}/reminder")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sync_gap_is_visible_until_phone_acks(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = datetime.now(UTC) + timedelta(days=3)
    commitment = await _create(async_client, title="Physics problem set 7", due_at=due.isoformat())

    state = await _reminder(async_client, commitment["id"])
    assert state["state"] == "awaiting_phone_sync"
    assert state["synced_at"] is None
    assert "hasn't synced" in state["message"]

    work = (await async_client.get("/api/v1/workload")).json()["items"]
    assert work[0]["reminder_state"] == "awaiting_phone_sync"
    assert work[0]["reminder_synced_at"] is None

    # Fetching the schedule is recorded, but a fetch alone does not mean the
    # phone scheduled anything (permission may be denied) — still unsynced.
    schedule = await async_client.get("/api/v1/notifications/schedule?client_id=iphone-1")
    assert schedule.status_code == 200
    notice_id = schedule.json()[0]["id"]
    state = await _reminder(async_client, commitment["id"])
    assert state["state"] == "awaiting_phone_sync"

    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    clients = {c["client_id"]: c for c in ledger["clients"]}
    assert clients["iphone-1"]["last_schedule_fetch_at"] is not None
    assert clients["iphone-1"]["last_ack_at"] is None
    assert ledger["last_phone_sync_at"] is None

    # The ack (existing iOS endpoint) is what proves the phone has it.
    await _register_iphone(async_client)
    ack = await async_client.post(
        f"/api/v1/notifications/{notice_id}/delivered", json={"client_id": "iphone-1"},
    )
    assert ack.status_code == 200, ack.text
    state = await _reminder(async_client, commitment["id"])
    assert state["state"] == "synced_to_phone"
    assert state["synced_at"] is not None
    assert state["synced_client_id"] == "iphone-1"

    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    assert ledger["last_phone_sync_at"] is not None
    (entry,) = ledger["reminders"]
    assert entry["state"] == "synced_to_phone"
    assert [e["event"] for e in entry["events"]] == ["scheduled", "synced"]

    # A client that later reports the alert actually fired closes the loop.
    fired = await async_client.post(
        f"/api/v1/notifications/{notice_id}/fired", json={"client_id": "iphone-1"},
    )
    assert fired.status_code == 200, fired.text
    state = await _reminder(async_client, commitment["id"])
    assert state["state"] == "fired"
    assert state["fired_at"] is not None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_missed_reminder_surfaces_in_inbox_brief_and_ledger(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = datetime.now(UTC) + timedelta(days=1)
    commitment = await _create(async_client, title="Chemistry lab report", due_at=due.isoformat())
    notice = (await session.execute(select(Notification))).scalars().one()
    # Phone never synced; the reminder time passes.
    await session.refresh(notice)  # c4 version token
    notice.scheduled_for = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
    session.add(notice)
    await session.commit()

    state = await _reminder(async_client, commitment["id"])
    assert state["state"] == "missed"

    inbox = (await async_client.get("/api/v1/inbox")).json()
    missed = [i for i in inbox if i["kind"] == "missed_reminder"]
    assert len(missed) == 1
    assert missed[0]["priority"] == "high"
    assert "Missed reminder" in missed[0]["title"]
    assert "Chemistry lab report" in missed[0]["summary"]
    # Sweeping again does not duplicate the catch-up item.
    inbox = (await async_client.get("/api/v1/inbox")).json()
    assert len([i for i in inbox if i["kind"] == "missed_reminder"]) == 1

    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Solace", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert issued.status_code == 201, issued.text
    token = issued.json()["token"]
    # B14: bare moment=wake is the compact speakable shape, missed first;
    # the headline prose lives in explicit mode=full.
    brief = (await async_client.get(
        "/api/v1/clients/brief?moment=wake", headers={"Authorization": f"Bearer {token}"},
    )).json()
    assert brief["mode"] == "compact"
    assert brief["missed_reminders"], brief
    assert brief["missed_reminders"][0]["title"] == "Chemistry lab report"
    full = (await async_client.get(
        "/api/v1/clients/brief?moment=wake&mode=full",
        headers={"Authorization": f"Bearer {token}"},
    )).json()
    assert "Missed reminder" in full["headline"]

    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    assert [r["state"] for r in ledger["reminders"]] == ["missed"]
    assert len(ledger["missed"]) == 1

    # Acknowledging the catch-up ("Got it") is decoupled from the
    # reminder: it stays live so the phone still late-fires it on next
    # sync, and the item does not resurrect. Only the explicit
    # "Dismiss reminder too" choice dismisses the reminder itself.
    assert missed[0]["payload"]["accept_keeps_late_alert"] is True
    assert missed[0]["payload"]["dismiss_also_dismisses_reminder"] is True
    decision = await async_client.post(
        f"/api/v1/inbox/{missed[0]['id']}/decision", json={"decision": "accept"},
    )
    assert decision.status_code == 200, decision.text
    await session.refresh(notice)
    assert notice.status == "pending"
    inbox = (await async_client.get("/api/v1/inbox")).json()
    assert [i for i in inbox if i["kind"] == "missed_reminder"] == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_synced_reminder_past_due_is_presumed_fired_not_missed(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = datetime.now(UTC) + timedelta(days=1)
    commitment = await _create(async_client, title="English essay", due_at=due.isoformat())
    notice = (await session.execute(select(Notification))).scalars().one()
    await _register_iphone(async_client)
    ack = await async_client.post(
        f"/api/v1/notifications/{notice.id}/delivered", json={"client_id": "iphone-1"},
    )
    assert ack.status_code == 200
    await session.refresh(notice)  # c4 version token
    notice.scheduled_for = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=2)
    session.add(notice)
    await session.commit()

    state = await _reminder(async_client, commitment["id"])
    assert state["state"] == "presumed_fired"
    inbox = (await async_client.get("/api/v1/inbox")).json()
    assert [i for i in inbox if i["kind"] == "missed_reminder"] == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_late_accept_after_reminder_time_gets_immediate_catch_up(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    # Deadline in 2h, reminder was due 3h before it: already passed at accept.
    due = datetime.now(UTC) + timedelta(hours=2)
    commitment = await _create(
        async_client, title="History essay", due_at=due.isoformat(),
        data={"reminder_lead_minutes": 180, "explicit_reminder_requested": True},
    )
    state = await _reminder(async_client, commitment["id"])
    assert state["catch_up"] is True
    assert state["overdue"] is False
    scheduled = datetime.fromisoformat(state["scheduled_for"])
    assert abs((scheduled - datetime.now(UTC).replace(tzinfo=None)).total_seconds()) < 300
    assert state["state"] == "awaiting_phone_sync"  # grace before it counts missed
    schedule = (await async_client.get("/api/v1/notifications/schedule")).json()
    assert len(schedule) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accepting_past_deadline_surfaces_overdue_not_silence(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    item = await seed_obligation(
        session, mock_user, title="Quiz corrections",
        due_expression=_phrase(_today() - timedelta(days=2)),
    )
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision", json={"decision": "accept"},
    )
    assert response.status_code == 200, response.text
    commitment = (await session.execute(select(Commitment))).scalars().one()
    state = await _reminder(async_client, str(commitment.id))
    assert state["overdue"] is True
    assert state["catch_up"] is True
    assert state["state"] == "awaiting_phone_sync"
    work = (await async_client.get("/api/v1/workload")).json()["items"]
    assert work[0]["is_overdue"] is True
    assert work[0]["reminder_state"] == "awaiting_phone_sync"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_changed_deadline_cancels_old_and_ledger_shows_both(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = datetime.now(UTC) + timedelta(days=5)
    commitment = await _create(async_client, title="Physics lab", due_at=due.isoformat())
    notice = (await session.execute(select(Notification))).scalars().one()
    await _register_iphone(async_client)
    await async_client.post(
        f"/api/v1/notifications/{notice.id}/delivered", json={"client_id": "iphone-1"},
    )
    # Teacher moves the date.
    moved = await async_client.patch(
        f"/api/v1/commitments/{commitment['id']}",
        json={"due_at": (due + timedelta(days=2)).isoformat()},
    )
    assert moved.status_code == 200, moved.text
    # Duplicate re-syncs (title edit) must not double-remind.
    await async_client.patch(f"/api/v1/commitments/{commitment['id']}", json={"title": "Physics lab report"})

    schedule = (await async_client.get("/api/v1/notifications/schedule")).json()
    assert len(schedule) == 1
    assert schedule[0]["id"] != str(notice.id)

    ledger = (await async_client.get(
        f"/api/v1/notifications/ledger?commitment_id={commitment['id']}",
    )).json()
    assert len(ledger["reminders"]) == 2
    by_state = {r["state"]: r for r in ledger["reminders"]}
    assert set(by_state) == {"cancelled", "awaiting_phone_sync"}
    assert "cancelled" in [e["event"] for e in by_state["cancelled"]["events"]]
    assert by_state["cancelled"]["synced_at"] is not None  # it had reached the phone


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ledger_and_reminder_state_are_owner_scoped(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    other = User(username="other", hashed_password="x", is_active=True)
    session.add(other)
    await session.flush()
    theirs = Commitment(owner_user_id=other.id, title="Private thing", status="planned")
    session.add(theirs)
    await session.flush()
    session.add(Notification(
        owner_user_id=other.id, commitment_id=theirs.id, kind="commitment_due",
        title="Private thing", scheduled_for=datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=3),
    ))
    await session.commit()

    response = await async_client.get(f"/api/v1/commitments/{theirs.id}/reminder")
    assert response.status_code == 404
    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    assert ledger["reminders"] == []
    inbox = (await async_client.get("/api/v1/inbox")).json()
    assert [i for i in inbox if i["kind"] == "missed_reminder"] == []
    items = (await session.execute(select(ReviewItem))).scalars().all()
    assert items == []
