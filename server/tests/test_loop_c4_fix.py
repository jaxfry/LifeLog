"""Cycle-4 fixes for the c3 sync/scale ledger gaps.

Pins: (1) two-phone duplicate alerting -> primary alert device with
per-device opt-in, first fired report suppresses everywhere;
(2) admin floor -> numbered-work possible-duplicate false gate,
exact-duplicate auto-merge, bulk-triage group action;
(3) schedule page refill starvation for one-page clients;
(4) future captured_at flag + relative-date basis;
(5) fired-vs-dismiss / ack-vs-ack event preservation under race.
Synthetic data only; dates relative to the run day.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.services.reminder_reliability import effective_observed_at

ZONE = "America/Vancouver"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _day(offset: int):
    return datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date() + timedelta(days=offset)


async def _register(async_client: AsyncClient, client_id: str, **extra) -> dict:
    response = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": client_id, "client_kind": "phone", **extra})
    assert response.status_code == 200, response.text
    return response.json()


async def _seed(session: AsyncSession, owner: uuid.UUID, *,
                scheduled_for: datetime, title: str = "Seeded",
                status: str = "pending", payload: dict | None = None,
                ) -> Notification:
    row = Notification(
        owner_user_id=owner, kind="commitment_due", title=title, status=status,
        scheduled_for=scheduled_for, payload=payload or {},
        idempotency_key=f"c4-{uuid.uuid4()}")
    session.add(row)
    await session.commit()
    return row


async def _schedule(async_client: AsyncClient, client_id: str, **params):
    query = "&".join([f"client_id={client_id}", "client_kind=phone",
                      *[f"{k}={v}" for k, v in params.items()]])
    response = await async_client.get(f"/api/v1/notifications/schedule?{query}")
    assert response.status_code == 200, response.text
    return response


async def _ledger(async_client: AsyncClient) -> dict:
    return (await async_client.get("/api/v1/notifications/ledger?limit=500")).json()


async def _card(session: AsyncSession, user: User, *, title: str,
                due_offset: int = 3) -> ReviewItem:
    capture = Capture(user_id=user.id, kind="photo", status="ready",
                      captured_at=_now(), timezone=ZONE)
    session.add(capture)
    await session.flush()
    due = _day(due_offset)
    quote = f"{title} due {due.strftime('%B')} {due.day}, {due.year}"
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.99,
        interpretation_confidence=0.99,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": _now().isoformat(), "timezone": ZONE,
              "capture_id": str(capture.id),
              "proposed_action": {
                  "title": title, "context": "Physics", "intent": "obligation",
                  "operation": "track",
                  "due_expression": f"{due.strftime('%B')} {due.day}, {due.year}",
                  "deadline_quote": quote}})
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation", source_type="memory_claim",
        source_id=claim.id, capture_id=capture.id,
        title=f"Track this obligation? {title}", summary=quote,
        payload={"claim_id": str(claim.id)}, consequential=True,
        choices=[{"id": "accept", "label": "Track obligation"}])
    session.add(item)
    await session.commit()
    return item


# --- (1) primary alert device ------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_primary_device_suppresses_secondary_until_opt_in(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    first = await _register(async_client, "ios-phone-a", name="Phone A")
    assert first["is_primary_alert_device"] is True
    assert first["alerts_enabled"] is True
    second = await _register(async_client, "ios-phone-b", name="Phone B")
    assert second["is_primary_alert_device"] is False
    assert second["alerts_enabled"] is False
    assert second["primary_alert_device"]["client_id"] == "ios-phone-a"

    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(hours=2))
    assert [r["id"] for r in (await _schedule(async_client, "ios-phone-a")).json()] \
        == [str(notice.id)]
    suppressed = await _schedule(async_client, "ios-phone-b")
    assert suppressed.json() == []
    assert suppressed.headers["x-alert-device"] == "secondary_not_opted_in"
    assert suppressed.headers["x-primary-alert-device"] == "ios-phone-a"
    # An unregistered claimant is suppressed too once a primary exists.
    assert (await _schedule(async_client, "ios-stranger")).json() == []

    ledger = await _ledger(async_client)
    assert ledger["primary_alert_device"]["client_id"] == "ios-phone-a"
    assert [d["client_id"] for d in ledger["alert_devices"]] == ["ios-phone-a"]

    # Per-device opt-in: B now receives alerts as well (explicit choice).
    opted = await async_client.patch(
        "/api/v1/notifications/clients/ios-phone-b",
        json={"alerts_opt_in": True})
    assert opted.status_code == 200, opted.text
    assert opted.json()["alerts_enabled"] is True
    assert [r["id"] for r in (await _schedule(async_client, "ios-phone-b")).json()] \
        == [str(notice.id)]

    # Moving primary (reinstall/new phone) demotes the old primary.
    moved = await async_client.patch(
        "/api/v1/notifications/clients/ios-phone-b",
        json={"make_primary": True, "alerts_opt_in": False})
    assert moved.json()["is_primary_alert_device"] is True
    assert (await _schedule(async_client, "ios-phone-a")).json() == []
    assert [r["id"] for r in (await _schedule(async_client, "ios-phone-b")).json()] \
        == [str(notice.id)]
    ledger = await _ledger(async_client)
    assert ledger["primary_alert_device"]["client_id"] == "ios-phone-b"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_first_fired_report_suppresses_schedule_everywhere(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    await _register(async_client, "ios-phone-b", alerts_opt_in=True)
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(hours=2))
    for client in ("ios-phone-a", "ios-phone-b"):
        assert str(notice.id) in [
            r["id"] for r in (await _schedule(async_client, client)).json()]
        ack = await async_client.post(
            f"/api/v1/notifications/{notice.id}/synced",
            json={"client_id": client, "client_kind": "phone"})
        assert ack.status_code == 200
    fired = await async_client.post(
        f"/api/v1/notifications/{notice.id}/fired",
        json={"client_id": "ios-phone-a", "client_kind": "phone"})
    assert fired.status_code == 200
    # Fired (even early, scheduled_for still future): no phone is
    # offered it again — re-adding would fire a second time.
    for client in ("ios-phone-a", "ios-phone-b"):
        assert str(notice.id) not in [
            r["id"] for r in (await _schedule(async_client, client)).json()]


# --- (3) one-page refill ------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_one_page_client_acking_page_one_surfaces_page_two(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    rows = []
    for i in range(60):
        rows.append(await _seed(
            session, mock_user.id, title=f"Future {i:02d}",
            scheduled_for=_now() + timedelta(days=1, minutes=i)))
    # Unregistered legacy client (no primary elected): its acks are
    # client_ack only, which used to refill page 1 forever (c3 caps).
    page1 = (await _schedule(async_client, "iphone-legacy", limit=48)).json()
    assert len(page1) == 48
    for row in page1:
        ack = await async_client.post(
            f"/api/v1/notifications/{row['id']}/synced",
            json={"client_id": "iphone-legacy"})
        assert ack.status_code == 200
    page2 = (await _schedule(async_client, "iphone-legacy", limit=48)).json()
    ids1 = {r["id"] for r in page1}
    new = [r["id"] for r in page2 if r["id"] not in ids1]
    assert len(new) == 12
    # Unacked rows come first on the refill page.
    assert {r["id"] for r in page2[:12]} == set(new)


# --- (5) races ----------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_concurrent_fired_vs_dismiss_preserves_both_events(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() - timedelta(minutes=5))
    ack = await async_client.post(
        f"/api/v1/notifications/{notice.id}/synced",
        json={"client_id": "ios-phone-a", "client_kind": "phone"})
    assert ack.status_code == 200
    fired, dismissed = await asyncio.gather(
        async_client.post(f"/api/v1/notifications/{notice.id}/fired",
                          json={"client_id": "ios-phone-a",
                                "client_kind": "phone"}),
        async_client.post(f"/api/v1/notifications/{notice.id}/dismiss"),
    )
    assert fired.status_code == 200, fired.text
    assert dismissed.status_code == 200, dismissed.text
    entry = next(r for r in (await _ledger(async_client))["reminders"]
                 if r["id"] == str(notice.id))
    events = [e["event"] for e in entry["events"]]
    assert entry["state"] == "dismissed"
    assert "dismissed" in events
    assert "fired" in events or "fired_after_cancel" in events


@pytest.mark.asyncio
@pytest.mark.integration
async def test_concurrent_acks_from_two_phones_both_recorded(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    await _register(async_client, "ios-phone-b", alerts_opt_in=True)
    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(hours=2))
    results = await asyncio.gather(*[
        async_client.post(f"/api/v1/notifications/{notice.id}/synced",
                          json={"client_id": client, "client_kind": "phone"})
        for client in ("ios-phone-a", "ios-phone-b")])
    assert [r.status_code for r in results] == [200, 200]
    entry = next(r for r in (await _ledger(async_client))["reminders"]
                 if r["id"] == str(notice.id))
    assert set(entry["client_acks"]) == {"ios-phone-a", "ios-phone-b"}
    synced = [e for e in entry["events"] if e["event"] == "synced"]
    assert {e["client_id"] for e in synced} == {"ios-phone-a", "ios-phone-b"}


# --- (2) admin floor ----------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_numbered_work_is_not_a_possible_duplicate(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    existing = Commitment(owner_user_id=mock_user.id,
                          title="Comm obligation D01-0", status="planned",
                          data={"due_date": _day(3).isoformat()})
    session.add(existing)
    await session.commit()
    item = await _card(session, mock_user, title="Comm obligation D01-1")
    rows = (await async_client.get("/api/v1/inbox?limit=100")).json()
    preview = next(r["obligation"] for r in rows if r["id"] == str(item.id))
    assert "possible_duplicate" not in preview["flags"]
    result = (await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"limit": 500})).json()
    assert [a["item_id"] for a in result["accepted"]] == [str(item.id)]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_exact_duplicates_auto_merge_in_bulk(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    first = await _card(session, mock_user, title="Physics essay")
    second = await _card(session, mock_user, title="Physics essay")
    result = (await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"limit": 500})).json()
    assert {a["item_id"] for a in result["accepted"]} == {str(first.id), str(second.id)}
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id,
        Commitment.title == "Physics essay"))).scalars())
    assert len(commitments) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_triage_confirms_duplicates_and_dismisses_missed(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    existing = Commitment(owner_user_id=mock_user.id,
                          title="Physics essay draft", status="planned",
                          data={"due_date": _day(3).isoformat()})
    session.add(existing)
    await session.commit()
    item = await _card(session, mock_user, title="Physics essay")
    missed = await _seed(session, mock_user.id, title="Missed thing",
                         scheduled_for=_now() - timedelta(hours=3))
    # Surface the missed catch-up, then one triage action for both.
    await async_client.get("/api/v1/inbox?limit=100")
    bulk = (await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"limit": 500})).json()
    assert bulk["skipped"] == [{"item_id": str(item.id),
                                "reasons": ["possible_duplicate"]}]
    result = (await async_client.post("/api/v1/inbox/bulk-triage", json={
        "confirm_duplicates": True, "dismiss_missed": True})).json()
    assert [a["item_id"] for a in result["confirm_duplicates"]["accepted"]] \
        == [str(item.id)]
    assert result["dismiss_missed"]["dismissed_count"] == 1
    await session.refresh(missed)
    assert missed.status == "dismissed"
    pending = (await async_client.get("/api/v1/inbox?limit=100")).json()
    assert pending == []


# --- (4) future captured_at ---------------------------------------------------

@pytest.mark.unit
def test_effective_observed_at_clamps_future_capture() -> None:
    received = datetime(2027, 1, 10, 23, 0)
    basis, skew = effective_observed_at(
        received + timedelta(hours=2), received,
        {"clock_skew": {"seconds": 7200,
                        "received_at": received.isoformat()}})
    assert basis == received
    assert skew == 7200
    # No server stamp: future-dated capture keeps its basis (imports /
    # source sync are not clock skew).
    future = received + timedelta(hours=2)
    assert effective_observed_at(future, received) == (future, None)
    # Past capture (offline backfill) is untouched and unflagged.
    past = received - timedelta(days=2)
    assert effective_observed_at(past, received) == (past, None)
    # Within the 5-minute flag window: untouched.
    near = received + timedelta(minutes=3)
    assert effective_observed_at(near, received) == (near, None)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_future_captured_at_flagged_in_capture_response(
    async_client: AsyncClient, mock_user: User,
) -> None:
    captured = datetime.now(UTC) + timedelta(hours=2)
    response = await async_client.post("/api/v1/captures/notes", json={
        "text": "Juliett skewcapture essay due tomorrow",
        "captured_at": captured.isoformat(),
        "timezone": ZONE, "privacy": {},
        "idempotency_key": f"c4-skew-{uuid.uuid4()}"})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["clock_skew"] is True
    assert 7000 <= body["clock_skew_seconds"] <= 7400
    hints = body["capture"]["context_hints"]
    assert hints["clock_skew"]["seconds"] == body["clock_skew_seconds"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_stale_ledger_writer_raises_instead_of_overwriting(
    session: AsyncSession, mock_user: User,
) -> None:
    """Deterministic race core: second writer on a stale copy raises."""
    from sqlalchemy.orm.exc import StaleDataError

    from app.services.reminder_reliability import record_event
    from tests.conftest import TestAsyncSessionLocal

    notice = await _seed(session, mock_user.id,
                         scheduled_for=_now() + timedelta(hours=1))
    async with TestAsyncSessionLocal() as other:
        stale = await other.get(Notification, notice.id)
        fresh = await session.get(Notification, notice.id)
        record_event(fresh, "dismissed")
        fresh.status = "dismissed"
        session.add(fresh)
        await session.commit()
        record_event(stale, "fired", client_id="ios-phone-a",
                     client_kind="phone", provenance="device_bound")
        other.add(stale)
        with pytest.raises(StaleDataError):
            await other.commit()
        await other.rollback()
