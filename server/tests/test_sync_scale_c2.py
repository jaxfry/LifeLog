"""Cycle-2 lane B: sync/scale harder-attack fixes.

Pins the c2 verdicts: acked-by-a-phone-that-dies silent loss (per-client
ack tracking + re-offer + presumed-fired expiry), self-declared phone
provenance spoof (device-bound acks), stale fires erased by 409
(fired_after_cancel), no snooze, client-registry eviction rewriting sync
history, full brief silently switching to compact shape, and Inbox
catch-up dismissal silently killing the late phone alert.
Synthetic data only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.files import Commitment, Notification
from app.services.brief_quality import render_compact
from app.services.reminder_reliability import reminder_state, reminder_state_counts


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _register(async_client: AsyncClient, client_id: str) -> dict:
    response = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": client_id, "client_kind": "phone"},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _seed(
    session: AsyncSession, owner: uuid.UUID, *,
    scheduled_for: datetime, title: str = "Seeded", status: str = "pending",
    payload: dict | None = None, delivered_at: datetime | None = None,
    commitment_id: uuid.UUID | None = None,
) -> Notification:
    row = Notification(
        owner_user_id=owner, kind="commitment_due", title=title, status=status,
        scheduled_for=scheduled_for, payload=payload or {},
        delivered_at=delivered_at, commitment_id=commitment_id,
        idempotency_key=f"c2-{uuid.uuid4()}",
    )
    session.add(row)
    await session.commit()
    return row


async def _ledger_entry(async_client: AsyncClient, notice_id: uuid.UUID) -> dict:
    ledger = (await async_client.get("/api/v1/notifications/ledger?limit=500")).json()
    return next(row for row in ledger["reminders"] if row["id"] == str(notice_id))


async def _schedule_ids(async_client: AsyncClient, client_id: str) -> list[str]:
    response = await async_client.get(
        f"/api/v1/notifications/schedule?client_id={client_id}&client_kind=phone&limit=500")
    assert response.status_code == 200, response.text
    return [row["id"] for row in response.json()]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ack_then_lost_phone_reoffers_to_never_acked_phone(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    await _register(async_client, "ios-phone-b")
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(hours=2), title="Two phone")
    # Phone B acks, then is lost before the alert time.
    ack = await async_client.post(
        f"/api/v1/notifications/{notice.id}/synced",
        json={"client_id": "ios-phone-b", "client_kind": "phone"})
    assert ack.json()["status"] == "delivered"
    await session.refresh(notice)  # c4 version token
    notice.scheduled_for = _now() - timedelta(hours=2)
    session.add(notice)
    await session.commit()

    entry = await _ledger_entry(async_client, notice.id)
    assert entry["state"] == "presumed_fired"
    assert set(entry["client_acks"]) == {"ios-phone-b"}

    # The surviving phone, which never acked it, is re-offered the
    # delivered past-due alert so it can late-fire; B is not re-offered
    # its own ack.
    assert str(notice.id) in await _schedule_ids(async_client, "ios-phone-a")
    assert str(notice.id) not in await _schedule_ids(async_client, "ios-phone-b")

    # A acks the re-offer: per-client ack recorded alongside B's (the
    # second phone's ack used to be invisible).
    ack = await async_client.post(
        f"/api/v1/notifications/{notice.id}/synced",
        json={"client_id": "ios-phone-a", "client_kind": "phone"})
    assert ack.status_code == 200
    entry = await _ledger_entry(async_client, notice.id)
    assert set(entry["client_acks"]) == {"ios-phone-a", "ios-phone-b"}
    # Once A acked, it is not re-offered again (no repeat late-fire).
    assert str(notice.id) not in await _schedule_ids(async_client, "ios-phone-a")

    # A fires it late; a third phone is not re-offered a fired alert.
    await _register(async_client, "ios-phone-c")
    fired = await async_client.post(
        f"/api/v1/notifications/{notice.id}/fired",
        json={"client_id": "ios-phone-a", "client_kind": "phone"})
    assert fired.status_code == 200
    entry = await _ledger_entry(async_client, notice.id)
    assert entry["state"] == "fired"
    assert str(notice.id) not in await _schedule_ids(async_client, "ios-phone-c")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reoffer_is_bounded_by_age(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    stale = await _seed(
        session, mock_user.id, scheduled_for=_now() - timedelta(days=8),
        title="Ancient", status="delivered", delivered_at=_now() - timedelta(days=8),
        payload={"delivery": {"synced_at": (_now() - timedelta(days=8)).isoformat(),
                              "synced_client_id": "ios-lost",
                              "synced_client_kind": "phone"}},
    )
    assert str(stale.id) not in await _schedule_ids(async_client, "ios-phone-a")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_presumed_fired_expires_to_missed_without_fired_report(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(hours=1), title="Expiring")
    await async_client.post(
        f"/api/v1/notifications/{notice.id}/synced",
        json={"client_id": "ios-phone-a", "client_kind": "phone"})
    # Within the window: presumed. Past it with no fired report: missed.
    await session.refresh(notice)  # c4 version token
    notice.scheduled_for = _now() - timedelta(hours=47)
    session.add(notice)
    await session.commit()
    assert (await _ledger_entry(async_client, notice.id))["state"] == "presumed_fired"

    await session.refresh(notice)  # c4 version token
    notice.scheduled_for = _now() - timedelta(hours=49)
    session.add(notice)
    await session.commit()
    entry = await _ledger_entry(async_client, notice.id)
    assert entry["state"] == "missed"
    assert entry["missed_reason"] == "presumed_expired"
    assert "no fired report" in entry["message"]

    # SQL counts mirror the Python state.
    counts = await reminder_state_counts(session, mock_user.id)
    assert counts["missed"] == 1
    assert counts["presumed_fired"] == 0
    assert reminder_state(notice) == "missed"

    # The catch-up surfaces with honest wording (it WAS synced).
    inbox = (await async_client.get("/api/v1/inbox")).json()
    missed = [item for item in inbox if item["kind"] == "missed_reminder"]
    assert len(missed) == 1
    assert missed[0]["payload"]["missed_reason"] == "presumed_expired"
    assert "never synced" not in missed[0]["summary"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_self_declared_phone_provenance_never_falsifies_sync(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(days=1), title="Spoof target")
    # The c2 spoofs: web id claiming phone kind, phone-looking id with no
    # registered device behind it. Neither proves anything now.
    for claim in ({"client_id": "web-browser", "client_kind": "phone"},
                  {"client_id": "ios-not-a-phone", "client_kind": "phone"},
                  {"client_id": "ios-unregistered", "client_kind": "phone"}):
        ack = await async_client.post(
            f"/api/v1/notifications/{notice.id}/synced", json=claim)
        assert ack.status_code == 200
        assert ack.json()["status"] == "pending", claim
    entry = await _ledger_entry(async_client, notice.id)
    assert entry["state"] == "awaiting_phone_sync"
    assert entry["synced_at"] is None
    assert entry["last_client_ack"]["provenance"] == "self_declared"
    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    assert ledger["last_phone_sync_at"] is None

    # Registered id without the key: credited, recorded as the weaker tier.
    registration = await _register(async_client, "ios-real")
    assert registration["created"] is True
    assert registration["api_key"]
    ack = await async_client.post(
        f"/api/v1/notifications/{notice.id}/synced",
        json={"client_id": "ios-real", "client_kind": "phone"})
    assert ack.json()["status"] == "delivered"
    entry = await _ledger_entry(async_client, notice.id)
    assert entry["synced_provenance"] == "registered"
    assert entry["client_acks"]["ios-real"]["provenance"] == "registered"

    # With the device key: device-bound, the strongest tier. A second
    # alert acked only via the key (no client_id claim) still binds.
    other = await _seed(session, mock_user.id,
                        scheduled_for=_now() + timedelta(days=1), title="Key bound")
    ack = await async_client.post(
        f"/api/v1/notifications/{other.id}/synced",
        json={"client_kind": "phone"},
        headers={"X-API-Key": registration["api_key"]})
    assert ack.json()["status"] == "delivered"
    entry = await _ledger_entry(async_client, other.id)
    assert entry["synced_provenance"] == "device_bound"
    assert entry["synced_client_id"] == "ios-real"

    # A wrong key proves nothing on its own.
    third = await _seed(session, mock_user.id,
                        scheduled_for=_now() + timedelta(days=1), title="Wrong key")
    ack = await async_client.post(
        f"/api/v1/notifications/{third.id}/synced",
        json={"client_id": "ios-unregistered", "client_kind": "phone"},
        headers={"X-API-Key": "not-the-device-key"})
    assert ack.json()["status"] == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_register_is_idempotent_and_key_rotates(
    async_client: AsyncClient, mock_user: User,
) -> None:
    first = await _register(async_client, "ios-real")
    again = await _register(async_client, "ios-real")
    assert again["created"] is False
    assert again["api_key"] is None
    rotated = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": "ios-real", "client_kind": "phone", "rotate_key": True})
    assert rotated.json()["api_key"]
    assert rotated.json()["api_key"] != first["api_key"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_fired_after_cancel_is_recorded_not_erased(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    for status in ("cancelled", "dismissed"):
        notice = await _seed(session, mock_user.id,
                             scheduled_for=_now() - timedelta(hours=1),
                             title=f"Stale {status}", status=status)
        fired = await async_client.post(
            f"/api/v1/notifications/{notice.id}/fired",
            json={"client_id": "ios-phone-a", "client_kind": "phone"})
        # Not 409-erasure: the user really saw this stale alert.
        assert fired.status_code == 200, fired.text
        assert fired.json()["status"] == status
        entry = await _ledger_entry(async_client, notice.id)
        assert entry["state"] == status
        assert entry["fired_after_cancel"]["client_id"] == "ios-phone-a"
        assert entry["fired_after_cancel"]["status_at_report"] == status
        assert [e["event"] for e in entry["events"]].count("fired_after_cancel") == 1
        # iOS re-reports delivered notifications every reconcile: the
        # repeat must not duplicate the event.
        again = await async_client.post(
            f"/api/v1/notifications/{notice.id}/fired",
            json={"client_id": "ios-phone-a", "client_kind": "phone"})
        assert again.status_code == 200
        entry = await _ledger_entry(async_client, notice.id)
        assert [e["event"] for e in entry["events"]].count("fired_after_cancel") == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_snooze_creates_new_alert_and_survives_reensure(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    commitment = Commitment(owner_user_id=mock_user.id, title="Snoozable",
                            status="planned", due_at=_now() + timedelta(days=1))
    session.add(commitment)
    await session.flush()
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() - timedelta(minutes=5),
                         title="Snoozable", status="delivered",
                         delivered_at=_now() - timedelta(minutes=6),
                         commitment_id=commitment.id)
    await async_client.post(
        f"/api/v1/notifications/{notice.id}/fired",
        json={"client_id": "ios-phone-a", "client_kind": "phone"})

    snoozed = await async_client.post(
        f"/api/v1/notifications/{notice.id}/snooze",
        json={"minutes": 10, "client_id": "ios-phone-a", "client_kind": "phone",
              "idempotency_key": "snooze:test:10:1"})
    assert snoozed.status_code == 201, snoozed.text
    snooze_row = snoozed.json()
    assert snooze_row["id"] != str(notice.id)
    assert snooze_row["status"] == "pending"
    assert snooze_row["commitment_id"] == str(commitment.id)
    until = datetime.fromisoformat(snooze_row["scheduled_for"])
    assert timedelta(minutes=9) < until - _now() <= timedelta(minutes=10)

    # Double-tap with the same idempotency key: same row, no duplicate.
    repeat = await async_client.post(
        f"/api/v1/notifications/{notice.id}/snooze",
        json={"minutes": 10, "client_id": "ios-phone-a", "client_kind": "phone",
              "idempotency_key": "snooze:test:10:1"})
    assert repeat.json()["id"] == snooze_row["id"]

    # Original ledger names the snooze; the snooze row is a normal
    # reminder in the schedule and the ledger.
    entry = await _ledger_entry(async_client, notice.id)
    snoozed_events = [e for e in entry["events"] if e["event"] == "snoozed"]
    assert snoozed_events[0]["snooze_notification_id"] == snooze_row["id"]
    assert snooze_row["id"] in await _schedule_ids(async_client, "ios-phone-a")
    snooze_entry = await _ledger_entry(async_client, uuid.UUID(snooze_row["id"]))
    assert snooze_entry["snooze_of"] == str(notice.id)
    assert snooze_entry["state"] == "awaiting_phone_sync"

    # Deadline re-ensure (title edit) must not cancel the snooze as
    # superseded.
    await async_client.patch(
        f"/api/v1/commitments/{commitment.id}", json={"title": "Snoozable renamed"})
    snooze_entry = await _ledger_entry(async_client, uuid.UUID(snooze_row["id"]))
    assert snooze_entry["status"] == "pending"

    # Snoozing closed work is a 409, and ambiguous timing is a 422.
    cancelled = await _seed(session, mock_user.id,
                            scheduled_for=_now() - timedelta(hours=1),
                            title="Closed", status="cancelled")
    refused = await async_client.post(
        f"/api/v1/notifications/{cancelled.id}/snooze", json={"minutes": 10})
    assert refused.status_code == 409
    ambiguous = await async_client.post(
        f"/api/v1/notifications/{notice.id}/snooze",
        json={"minutes": 10, "snooze_until": (_now() + timedelta(hours=1)).isoformat()})
    assert ambiguous.status_code == 422


@pytest.mark.asyncio
@pytest.mark.integration
async def test_registry_never_evicts_acking_install(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-acking")
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(days=1), title="Pinned")
    await async_client.post(
        f"/api/v1/notifications/{notice.id}/synced",
        json={"client_id": "ios-acking", "client_kind": "phone"})
    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    assert ledger["last_phone_sync_at"] is not None

    # Ten reinstall fetch-only syncs used to evict the acking install
    # from the 8-client registry and rewrite last_phone_sync_at to None.
    for index in range(10):
        await async_client.get(
            f"/api/v1/notifications/schedule?client_id=ios-reinstall-{index}"
            "&client_kind=phone")
    ledger = (await async_client.get("/api/v1/notifications/ledger")).json()
    assert ledger["last_phone_sync_at"] is not None
    clients = {c["client_id"]: c for c in ledger["clients"]}
    assert clients["ios-acking"]["last_ack_at"] is not None
    assert (await _ledger_entry(async_client, notice.id))["state"] == "synced_to_phone"


def test_render_compact_shape_switch_flag_keeps_reminder_sync() -> None:
    brief = render_compact(
        moment="general", due=[], needs_review=[], unreadable_captures=0,
        pending_inbox_count=0, max_chars=900, missed_count=3,
        awaiting_phone_sync_count=2, shape_switched=True,
        reminder_sync={"last_phone_sync_at": "2027-01-09T20:00:00",
                       "awaiting_phone_sync_count": 2, "missed_count": 3},
    )
    assert brief["mode"] == "compact"
    assert brief["shape_switched"] is True
    assert brief["requested_mode"] == "full"
    assert brief["reminder_sync"]["missed_count"] == 3
    assert brief["reminder_sync"]["last_phone_sync_at"] == "2027-01-09T20:00:00"
    # Requested-compact carries no switch flag.
    plain = render_compact(
        moment="wake", due=[], needs_review=[], unreadable_captures=0,
        pending_inbox_count=0, max_chars=900)
    assert "shape_switched" not in plain


@pytest.mark.asyncio
@pytest.mark.integration
async def test_full_brief_shape_switch_is_flagged_under_load(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    for index in range(15):
        session.add(Commitment(
            owner_user_id=mock_user.id, status="planned",
            title=f"Load obligation {index} with a reasonably long title",
            due_at=_now() + timedelta(hours=index + 1),
        ))
    await session.commit()
    await _seed(session, mock_user.id, scheduled_for=_now() - timedelta(days=1),
                title="Missed under load")
    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Solace", "scope_all_areas": True, "capabilities": ["read"]})
    token = issued.json()["token"]
    brief = (await async_client.get(
        "/api/v1/clients/brief?moment=general&mode=full&max_chars=900",
        headers={"Authorization": f"Bearer {token}"})).json()
    assert brief["mode"] == "compact", brief
    # The flag itself never yields, even when this budget forces the
    # requested_mode/reminder_sync detail out (retention at sane budgets
    # is pinned by the render_compact unit test above).
    assert brief["shape_switched"] is True
    assert brief["missed_count"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbox_catchup_dismiss_is_explicit_and_accept_keeps_late_alert(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    kept = await _seed(session, mock_user.id,
                       scheduled_for=_now() - timedelta(hours=3), title="Kept late")
    killed = await _seed(session, mock_user.id,
                         scheduled_for=_now() - timedelta(hours=3), title="Killed late")
    inbox = (await async_client.get("/api/v1/inbox")).json()
    items = {item["payload"]["notification_id"]: item
             for item in inbox if item["kind"] == "missed_reminder"}
    assert set(items) == {str(kept.id), str(killed.id)}
    for item in items.values():
        assert item["payload"]["accept_keeps_late_alert"] is True
        assert item["payload"]["dismiss_also_dismisses_reminder"] is True
        labels = {choice["id"]: choice["label"] for choice in item["choices"]}
        assert "keep late phone alert" in labels["accept"]
        assert labels["dismiss"] == "Dismiss reminder too"
        assert "Dismiss reminder too" in item["summary"]

    # Accept: catch-up decided, reminder still late-fires on phone sync.
    decision = await async_client.post(
        f"/api/v1/inbox/{items[str(kept.id)]['id']}/decision",
        json={"decision": "accept"})
    assert decision.status_code == 200
    await session.refresh(kept)
    assert kept.status == "pending"
    assert str(kept.id) in await _schedule_ids(async_client, "ios-phone-a")

    # Dismiss: the explicit choice also dismisses the reminder.
    decision = await async_client.post(
        f"/api/v1/inbox/{items[str(killed.id)]['id']}/decision",
        json={"decision": "dismiss"})
    assert decision.status_code == 200
    await session.refresh(killed)
    assert killed.status == "dismissed"
    assert str(killed.id) not in await _schedule_ids(async_client, "ios-phone-a")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_second_phone_ack_and_duplicate_fire_are_recorded(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    await _register(async_client, "ios-phone-b")
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(hours=1), title="Both phones")
    for client in ("ios-phone-a", "ios-phone-b"):
        await async_client.post(
            f"/api/v1/notifications/{notice.id}/synced",
            json={"client_id": client, "client_kind": "phone"})
    entry = await _ledger_entry(async_client, notice.id)
    assert set(entry["client_acks"]) == {"ios-phone-a", "ios-phone-b"}
    assert [e["event"] for e in entry["events"]].count("synced") == 2
    # Same phone re-acking every reconcile adds no event.
    await async_client.post(
        f"/api/v1/notifications/{notice.id}/synced",
        json={"client_id": "ios-phone-a", "client_kind": "phone"})
    entry = await _ledger_entry(async_client, notice.id)
    assert [e["event"] for e in entry["events"]].count("synced") == 2

    for client in ("ios-phone-a", "ios-phone-b"):
        await async_client.post(
            f"/api/v1/notifications/{notice.id}/fired",
            json={"client_id": client, "client_kind": "phone"})
    entry = await _ledger_entry(async_client, notice.id)
    assert entry["state"] == "fired"
    assert entry["client_acks"]["ios-phone-a"]["fired_at"]
    assert entry["client_acks"]["ios-phone-b"]["fired_at"]
    fired_events = [e for e in entry["events"] if e["event"] == "fired"]
    assert len(fired_events) == 2
    assert fired_events[1].get("duplicate") is True
