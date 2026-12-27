"""Cycle-1 lane B: sync provenance + caps/scale honesty.

Pins the failures from the sync/scale simulation: a web ack falsifying
phone sync into presumed_fired, every delivery cap truncating silently
(schedule window, brief counts, missed sweep, ledger), note-path
auto-tracked obligations getting no reminder under the standard default,
and clock-skewed fired reports being 422-dropped. Synthetic data only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.brief_quality import render_compact
from app.services.reminder_reliability import reminder_state, reminder_state_counts

PHONE = {"client_id": "ios-test", "client_kind": "phone"}
WEB = {"client_id": "web-browser", "client_kind": "web"}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _seed(
    session: AsyncSession, owner: uuid.UUID, count: int, *,
    scheduled_for: datetime, prefix: str, status: str = "pending",
    created_at: datetime | None = None, payload: dict | None = None,
    delivered_at: datetime | None = None,
) -> list[Notification]:
    rows = [
        Notification(
            owner_user_id=owner, kind="commitment_due",
            title=f"{prefix} {index}", status=status,
            scheduled_for=scheduled_for + timedelta(minutes=index),
            created_at=created_at or _now(),
            payload=payload or {}, delivered_at=delivered_at,
            idempotency_key=f"{prefix}-{index}-{uuid.uuid4()}",
        )
        for index in range(count)
    ]
    session.add_all(rows)
    await session.commit()
    return rows


async def _register_phone(async_client: AsyncClient, client_id: str = "ios-test") -> dict:
    # Phone acks are device-bound: the install registers first.
    response = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": client_id, "client_kind": "phone"},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _brief_token(async_client: AsyncClient) -> str:
    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Solace", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert issued.status_code == 201, issued.text
    return issued.json()["token"]


async def _brief(async_client: AsyncClient, token: str, mode: str) -> dict:
    response = await async_client.get(
        f"/api/v1/clients/brief?moment=wake&mode={mode}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_web_ack_never_falsifies_phone_sync(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = datetime.now(UTC) + timedelta(days=3)
    created = await async_client.post(
        "/api/v1/commitments", json={"title": "Physics set", "due_at": due.isoformat()},
    )
    assert created.status_code == 201, created.text
    commitment_id = created.json()["id"]
    notice = (await session.execute(select(Notification))).scalars().one()

    # A web ack is recorded as itself; the reminder stays awaiting and
    # last_phone_sync_at does not move.
    ack = await async_client.post(f"/api/v1/notifications/{notice.id}/synced", json=WEB)
    assert ack.status_code == 200, ack.text
    assert ack.json()["status"] == "pending"
    state = (await async_client.get(f"/api/v1/commitments/{commitment_id}/reminder")).json()
    assert state["state"] == "awaiting_phone_sync"
    assert state["synced_at"] is None
    assert state["last_phone_sync_at"] is None
    assert state["last_client_ack"]["client_kind"] == "web"
    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    assert ledger["last_phone_sync_at"] is None
    clients = {c["client_id"]: c for c in ledger["clients"]}
    assert clients["web-browser"]["is_phone"] is False
    assert clients["web-browser"]["last_client_ack_at"] is not None
    assert clients["web-browser"]["last_ack_at"] is None

    # An unidentified ack is likewise not a phone ack.
    ack = await async_client.post(f"/api/v1/notifications/{notice.id}/delivered")
    assert ack.status_code == 200
    assert ack.json()["status"] == "pending"

    # Time passes with the phone offline: missed, never presumed_fired,
    # and the phone can still fetch it late.
    await session.refresh(notice)  # c4 version token
    notice.scheduled_for = _now() - timedelta(hours=2)
    session.add(notice)
    await session.commit()
    state = (await async_client.get(f"/api/v1/commitments/{commitment_id}/reminder")).json()
    assert state["state"] == "missed"
    schedule = (await async_client.get(
        "/api/v1/notifications/schedule?client_id=ios-test&client_kind=phone")).json()
    assert [row["id"] for row in schedule] == [str(notice.id)]

    # The phone ack is the one that counts.
    await _register_phone(async_client)
    ack = await async_client.post(f"/api/v1/notifications/{notice.id}/synced", json=PHONE)
    assert ack.json()["status"] == "delivered"
    state = (await async_client.get(f"/api/v1/commitments/{commitment_id}/reminder")).json()
    assert state["state"] == "presumed_fired"
    assert state["last_phone_sync_at"] is not None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_legacy_web_acked_row_reads_missed_not_presumed(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    # Row falsified by the old code: delivered + synced by a web client.
    past = _now() - timedelta(hours=3)
    await _seed(
        session, mock_user.id, 1, scheduled_for=past, prefix="Legacy web",
        status="delivered", delivered_at=past,
        payload={"delivery": {"synced_at": past.isoformat(),
                              "synced_client_id": "web-browser"}},
    )
    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    assert ledger["reminders"][0]["state"] == "missed"
    assert ledger["reminders"][0]["synced_at"] is None
    assert ledger["counts"]["missed"] == 1
    assert ledger["counts"]["presumed_fired"] == 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_schedule_window_slides_and_backlog_does_not_block_future(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    past = await _seed(session, mock_user.id, 60,
                       scheduled_for=_now() - timedelta(days=2), prefix="Past due")
    future = await _seed(session, mock_user.id, 80,
                         scheduled_for=_now() + timedelta(days=1), prefix="Future")

    first = await async_client.get("/api/v1/notifications/schedule")
    assert first.status_code == 200
    page = first.json()
    # Truncation is signalled, and the 60 past-due do not block the future.
    assert first.headers["x-total-count"] == "140"
    assert first.headers["x-truncated"] == "true"
    assert first.headers["x-next-offset"] == "48"
    assert len(page) == 48
    assert {row["id"] for row in page} <= {str(row.id) for row in future}

    # Pagination reaches the rest: remaining future, then past-due.
    second = await async_client.get("/api/v1/notifications/schedule?offset=48")
    assert len(second.json()) == 48
    assert second.headers["x-truncated"] == "true"
    third = await async_client.get("/api/v1/notifications/schedule?offset=96")
    assert len(third.json()) == 44
    assert third.headers["x-truncated"] == "false"
    seen = {row["id"] for row in page + second.json() + third.json()}
    assert seen == {str(row.id) for row in past + future}

    # Acking the first page slides the window: the next fetch leads with
    # the 32 future alerts that were previously unreachable.
    await _register_phone(async_client)
    for row in page:
        ack = await async_client.post(
            f"/api/v1/notifications/{row['id']}/synced", json=PHONE)
        assert ack.status_code == 200
    refetch = (await async_client.get("/api/v1/notifications/schedule")).json()
    refetched = [row["id"] for row in refetch]
    remaining_future = {str(row.id) for row in future} - {row["id"] for row in page}
    assert set(refetched[:32]) == remaining_future


@pytest.mark.asyncio
@pytest.mark.integration
async def test_counts_are_real_at_backlog_scale(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    # Missed are older than awaiting, so a limit-then-filter ledger would
    # hide them behind the newer rows.
    await _seed(session, mock_user.id, 260,
                scheduled_for=_now() - timedelta(days=1), prefix="Missed",
                created_at=_now() - timedelta(days=2))
    await _seed(session, mock_user.id, 80,
                scheduled_for=_now() + timedelta(days=1), prefix="Awaiting")

    ledger = (await async_client.get("/api/v1/notifications/ledger?limit=10")).json()
    assert ledger["total"] == 340
    assert ledger["truncated"] is True
    assert len(ledger["reminders"]) == 10
    assert ledger["counts"]["missed"] == 260
    assert ledger["counts"]["awaiting_phone_sync"] == 80
    assert ledger["missed_count"] == 260
    assert ledger["missed_truncated"] is True

    filtered = (await async_client.get(
        "/api/v1/notifications/ledger?state=missed&limit=5")).json()
    assert filtered["total"] == 260
    assert len(filtered["reminders"]) == 5
    assert all(row["state"] == "missed" for row in filtered["reminders"])

    token = await _brief_token(async_client)
    compact = await _brief(async_client, token, "compact")
    assert compact["missed_count"] == 260
    assert compact["awaiting_phone_sync_count"] == 80
    assert "80 reminders not synced to your phone" in compact["awaiting_phone_sync_line"]
    # Unswept missed catch-ups are pending even before any Inbox GET.
    assert compact["pending_inbox_count"] == 260

    full = await _brief(async_client, token, "full")
    assert full["missed_count"] == 260
    assert full["awaiting_phone_sync_count"] == 80
    assert full["reminder_sync"]["missed_count"] == 260
    assert full["reminder_sync"]["awaiting_phone_sync_count"] == 80
    assert full["pending_inbox_count"] == 260


@pytest.mark.asyncio
@pytest.mark.integration
async def test_missed_sweep_pages_past_first_fifty(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _seed(session, mock_user.id, 120,
                scheduled_for=_now() - timedelta(days=1), prefix="Sweep")
    token = await _brief_token(async_client)
    assert (await _brief(async_client, token, "compact"))["pending_inbox_count"] == 120

    # EA: default inbox is the sized front; the sweep's full list is
    # pull-expandable via include_waiting, never truncated silently.
    front = (await async_client.get("/api/v1/inbox?limit=500")).json()
    assert len([i for i in front if i["kind"] == "missed_reminder"]) <= 10
    inbox = (await async_client.get(
        "/api/v1/inbox?limit=500&include_waiting=true")).json()
    missed = [item for item in inbox if item["kind"] == "missed_reminder"]
    assert len(missed) == 120
    # Idempotent: a second sweep creates nothing new, and the brief now
    # counts the surfaced items (still 120, not 240).
    inbox = (await async_client.get(
        "/api/v1/inbox?limit=500&include_waiting=true")).json()
    assert len([item for item in inbox if item["kind"] == "missed_reminder"]) == 120
    items = (await session.execute(select(ReviewItem))).scalars().all()
    assert len(items) == 120
    assert (await _brief(async_client, token, "compact"))["pending_inbox_count"] == 120


@pytest.mark.asyncio
@pytest.mark.integration
async def test_compact_brief_awaiting_sync_line_before_due(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = datetime.now(UTC) + timedelta(days=2)
    created = await async_client.post(
        "/api/v1/commitments", json={"title": "Essay", "due_at": due.isoformat()})
    assert created.status_code == 201, created.text
    token = await _brief_token(async_client)
    compact = await _brief(async_client, token, "compact")
    assert compact["awaiting_phone_sync_count"] == 1
    assert "1 reminder not synced to your phone" in compact["awaiting_phone_sync_line"]


def test_render_compact_missed_count_is_total_not_detail_length() -> None:
    brief = render_compact(
        moment="wake", due=[], needs_review=[], unreadable_captures=0,
        pending_inbox_count=260, max_chars=900,
        missed_reminders=[{"title": f"Missed {i}", "scheduled_for": None,
                           "commitment_id": None} for i in range(3)],
        missed_count=260, awaiting_phone_sync_count=80,
    )
    assert brief["missed_count"] == 260
    assert brief["awaiting_phone_sync_count"] == 80
    assert "awaiting_phone_sync_line" in brief


@pytest.mark.asyncio
@pytest.mark.integration
async def test_note_path_standard_default_gets_a_reminder(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    from app.services.commitments import apply_deadline_default, ensure_due_reminder

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        data={"deadline_reminder": "standard", "note_action_policy": "automatic"},
    ))
    record = Commitment(
        owner_user_id=mock_user.id, title="Note obligation", status="planned",
        data={"auto_activated": True, "source": "user_capture",
              "due_date": (_now() + timedelta(days=3)).date().isoformat(),
              "deadline_timezone": "America/Vancouver"},
    )
    session.add(record)
    await session.flush()
    await apply_deadline_default(session, record)
    notice = await ensure_due_reminder(session, record)
    await session.commit()
    assert record.data["reminder_default"] == "standard"
    assert notice is not None
    assert notice.status == "pending"
    state = (await async_client.get(f"/api/v1/commitments/{record.id}/reminder")).json()
    assert state["state"] == "awaiting_phone_sync"
    assert state["tracked_without_reminder"] is False


@pytest.mark.asyncio
@pytest.mark.integration
async def test_legacy_unstamped_auto_tracked_gets_reminder_on_ensure(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    from app.services.commitments import ensure_due_reminder

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        data={"deadline_reminder": "standard"},
    ))
    record = Commitment(
        owner_user_id=mock_user.id, title="Legacy note obligation",
        status="planned",
        data={"auto_activated": True, "source": "user_capture",
              "due_date": (_now() + timedelta(days=3)).date().isoformat()},
    )
    session.add(record)
    await session.flush()
    notice = await ensure_due_reminder(session, record)
    await session.commit()
    assert notice is not None
    assert record.data["reminder_default"] == "standard"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_tracked_without_reminder_is_a_visible_decision(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    from app.services.commitments import apply_deadline_default, ensure_due_reminder

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        data={"deadline_reminder": "instructions"},
    ))
    record = Commitment(
        owner_user_id=mock_user.id, title="Instruction-only obligation",
        status="planned",
        data={"auto_activated": True, "source": "user_capture",
              "due_date": (_now() + timedelta(days=3)).date().isoformat()},
    )
    session.add(record)
    await session.flush()
    await apply_deadline_default(session, record)
    assert await ensure_due_reminder(session, record) is None
    await session.commit()
    assert record.data["reminder_decision"]["state"] == "none"

    state = (await async_client.get(f"/api/v1/commitments/{record.id}/reminder")).json()
    assert state["state"] == "none"
    assert state["tracked_without_reminder"] is True
    assert "no reminder is set" in state["message"]
    work = (await async_client.get("/api/v1/workload")).json()["items"]
    item = next(row for row in work if row["id"] == str(record.id))
    assert item["tracked_without_reminder"] is True
    assert "no reminder is set" in item["reminder_message"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_clock_skewed_fired_report_is_recorded_not_dropped(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    rows = await _seed(session, mock_user.id, 2,
                       scheduled_for=_now() + timedelta(hours=2), prefix="Skew")
    skewed, web_claim = rows
    await _register_phone(async_client)
    await async_client.post(f"/api/v1/notifications/{skewed.id}/synced", json=PHONE)
    # Device clock +2h: it fired "early" and reports a future fired_at.
    # c3 contract: a claim >1h ahead of receipt is recorded flagged
    # (fired_future_claim), never dropped — but it no longer closes the
    # ledger before the reminder's time.
    claimed = _now() + timedelta(hours=2)
    fired = await async_client.post(
        f"/api/v1/notifications/{skewed.id}/fired",
        json={**PHONE, "fired_at": claimed.isoformat() + "Z"},
    )
    assert fired.status_code == 200, fired.text
    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    entry = next(row for row in ledger["reminders"] if row["id"] == str(skewed.id))
    assert entry["state"] != "fired"
    assert entry["fired_at"] is None
    assert entry["future_fired_claim"]["at"] == claimed.isoformat()
    assert entry["future_fired_claim"]["received_at"] is not None
    assert entry["future_fired_claim"]["clock_skew"] is True
    assert abs(entry["future_fired_claim"]["clock_skew_seconds"] - 7200) < 120

    # A web fired claim is recorded distinctly and does not close the ledger.
    claim = await async_client.post(
        f"/api/v1/notifications/{web_claim.id}/fired",
        json={**WEB, "fired_at": _now().isoformat() + "Z"},
    )
    assert claim.status_code == 200
    assert claim.json()["status"] == "pending"
    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    entry = next(row for row in ledger["reminders"] if row["id"] == str(web_claim.id))
    assert entry["state"] == "awaiting_phone_sync"
    assert entry["fired_at"] is None
    assert entry["last_client_ack"]["event"] == "client_fired_claim"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sql_counts_match_python_states(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    past = _now() - timedelta(hours=3)
    future = _now() + timedelta(days=1)
    await _seed(session, mock_user.id, 3, scheduled_for=past, prefix="Missed")
    await _seed(session, mock_user.id, 2, scheduled_for=future, prefix="Awaiting")
    await _seed(session, mock_user.id, 1, scheduled_for=past, prefix="Presumed",
                status="delivered", delivered_at=past - timedelta(hours=1),
                payload={"delivery": {"synced_at": past.isoformat(),
                                      "synced_client_id": "ios-1",
                                      "synced_client_kind": "phone"}})
    await _seed(session, mock_user.id, 1, scheduled_for=past, prefix="Fired",
                status="delivered", delivered_at=past,
                payload={"delivery": {"fired_at": past.isoformat(),
                                      "fired_client_id": "ios-1",
                                      "fired_client_kind": "phone"}})
    await _seed(session, mock_user.id, 1, scheduled_for=future, prefix="Synced",
                status="delivered", delivered_at=_now(),
                payload={"delivery": {"synced_at": _now().isoformat(),
                                      "synced_client_id": "ios-1",
                                      "synced_client_kind": "phone"}})
    await _seed(session, mock_user.id, 1, scheduled_for=future, prefix="Cancelled",
                status="cancelled")
    rows = list((await session.execute(select(Notification))).scalars())
    expected: dict[str, int] = {}
    for row in rows:
        expected[reminder_state(row)] = expected.get(reminder_state(row), 0) + 1
    counts = await reminder_state_counts(session, mock_user.id)
    for state, count in counts.items():
        assert count == expected.get(state, 0), (state, counts, expected)
