"""B16 last fix: exact-time calendar deadline + stale moved reminder.

Sim-final2 remaining trust-breakers 1-2:
1. UBC admission deadline (calendar, 2027-01-15T23:59:00-08:00) absent
   from its due-day brief (not overflow-counted), reminder Jan 16 11:00.
   Exact due_at commitments must bucket by their local due date, appear
   in full+compact due-day briefs, and remind morning-of the local due
   day (not after, not the previous night via a blind 24h lead).
2. Centripetal moved Jan 13 -> Jan 15: single commitment, but the stale
   Jan 13 reminder row stayed pending. Superseded-date reminder rows
   must cancel on move/accept/reconcile; exactly one pending remains.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ContextLink, LifeArea, ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.mcp_server import compile_context_brief

ZONE = "America/Vancouver"
# Jan 15 07:00 PST (pinned -08:00) as naive UTC.
JAN15_MORNING_UTC = datetime(2027, 1, 15, 15, 0)


async def _profile(session: AsyncSession, user: User) -> None:
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE,
        quiet_hours={"start": "22:00", "end": "07:00"},
        data={"deadline_reminder": "standard"},
    ))
    await session.commit()


async def _grant(session: AsyncSession, user_id: uuid.UUID) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user_id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=True, area_ids=[],
    )
    session.add(grant)
    await session.commit()
    return grant


async def _obligation_item(
    session: AsyncSession, user_id: uuid.UUID, *, title: str, text: str,
    due_expression: str, observed_at: datetime,
    area_id: uuid.UUID | None = None, kind: str = "note",
) -> ReviewItem:
    capture = Capture(
        user_id=user_id, kind=kind, status="ready",
        captured_at=observed_at, timezone=ZONE, text_content=text,
    )
    session.add(capture)
    await session.flush()
    if area_id is not None:
        session.add(ContextLink(
            life_area_id=area_id, target_type="capture", target_id=capture.id))
    claim = MemoryClaim(
        owner_user_id=user_id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={"quote": text, "grounding_exact": True,
              "observed_at": observed_at.isoformat(), "timezone": ZONE,
              "capture_id": str(capture.id),
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track", "due_expression": due_expression,
                  "deadline_quote": text}},
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user_id, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        capture_id=capture.id, life_area_id=None,
        title=f"Track this obligation? {title}", summary=text,
        payload={"claim_id": str(claim.id)}, consequential=True,
        choices=[{"id": "accept", "label": "Track obligation"},
                 {"id": "reject", "label": "Keep as memory"}],
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return item


async def _accept(client: AsyncClient, item: ReviewItem) -> None:
    response = await client.post(
        f"/api/v1/inbox/{item.id}/decision",
        json={"decision": "accept", "value": {}},
    )
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_calendar_exact_deadline_brief_and_morning_reminder(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    """Calendar capture exact Jan 15 23:59-08:00, accepted before Jan 15.

    The Jan 15 morning brief (full + compact, heavy morning) must name
    it as due today, and its reminder must land the morning of Jan 15
    local — not Jan 16, not Jan 14 night.
    """
    session.add(mock_user)
    await session.flush()
    uid = mock_user.id
    await _profile(session, mock_user)
    # Heavy Jan 15 morning, sim shape: 7 date-only due today + 2 tomorrow.
    for title in ("AP practice FRQ", "Equilibrium worksheet",
                  "Lab report: centripetal force", "PCB design draft",
                  "Reload Compass card", "Submit UBC admission application",
                  "Confirm scholarship nomination interest with counselling"):
        session.add(Commitment(
            owner_user_id=uid, title=title, status="planned",
            data={"due_date": "2027-01-15", "due_local_date": "2027-01-15",
                  "date_precision": "date", "date_status": "resolved",
                  "deadline_timezone": ZONE, "user_confirmed": True,
                  "capture_ids": [str(uuid.uuid4())]},
        ))
    for title in ("Sorting lab", "Attend hackathon prep session"):
        session.add(Commitment(
            owner_user_id=uid, title=title, status="planned",
            data={"due_date": "2027-01-16", "due_local_date": "2027-01-16",
                  "date_precision": "date", "date_status": "resolved",
                  "deadline_timezone": ZONE, "user_confirmed": True,
                  "capture_ids": [str(uuid.uuid4())]},
        ))
    await session.commit()

    text = ("UBC admission deadline\n"
            "2027-01-15T23:59:00-08:00 - 2027-01-15T23:59:00-08:00\n"
            "UBC undergraduate admission application deadline. "
            "Submit before midnight.")
    item = await _obligation_item(
        session, uid, title="UBC admission deadline", text=text,
        due_expression="2027-01-15T23:59:00-08:00",
        observed_at=datetime(2027, 1, 10, 18, 0),  # Jan 10 10:00 PST
    )
    await _accept(async_client, item)
    session.expunge_all()

    ubc = next(c for c in (await session.execute(
        select(Commitment))).scalars() if c.title == "UBC admission deadline")
    assert ubc.due_at == datetime(2027, 1, 16, 7, 59)  # naive UTC instant
    assert (ubc.data or {}).get("due_local_date") == "2027-01-15", ubc.data

    notices = [n for n in (await session.execute(
        select(Notification))).scalars() if n.commitment_id == ubc.id]
    pending = [n for n in notices if n.status == "pending"]
    # AJ: source deadline gets the day-before lead + due-day main pair.
    assert {n.kind for n in pending} == {"commitment_lead", "commitment_due"}, [
        (n.kind, n.status, n.scheduled_for) for n in notices]
    main = next(n for n in pending if n.kind == "commitment_due")
    local = main.scheduled_for.replace(tzinfo=UTC).astimezone(
        ZoneInfo(ZONE))
    # Morning of the local due day: Jan 15, before noon local, and no
    # later than the Jan 15 morning brief.
    assert local.date() == date(2027, 1, 15), local
    assert local.hour < 12, local
    assert main.scheduled_for <= JAN15_MORNING_UTC + timedelta(
        hours=5), pending[0].scheduled_for

    grant = await _grant(session, uid)
    full = await compile_context_brief(
        session, grant, moment="wake", max_chars=6000,
        now=JAN15_MORNING_UTC)
    full_titles = [e["title"] for e in full["open_commitments"]]
    assert "UBC admission deadline" in full_titles, full
    assert full["counts"]["due_today"] == 8, full["counts"]

    compact = await compile_context_brief(
        session, grant, moment="wake", mode="compact", max_chars=900,
        now=JAN15_MORNING_UTC)
    compact_titles = [e["title"] for e in compact["open_commitments"]]
    assert any("UBC admission deadline" in t for t in compact_titles), compact
    assert not (compact.get("overflow") or {}).get("due_today"), compact


@pytest.mark.asyncio
@pytest.mark.integration
async def test_moved_deadline_accept_cancels_stale_reminder(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    """Accept Jan 13, then accept the moved Jan 15 board update.

    Exactly one pending reminder (Jan 15) may remain; the superseded
    Jan 13 row must show cancelled in the ledger, not pending.
    """
    session.add(mock_user)
    await session.flush()
    uid = mock_user.id
    await _profile(session, mock_user)
    school = LifeArea(user_id=uid, slug="school", name="School")
    session.add(school)
    await session.commit()
    school_id = school.id

    first = await _obligation_item(
        session, uid, title="Lab report: centripetal force",
        text="Lab report: centripetal force due Wed Jan 13",
        due_expression="due Wed Jan 13",
        observed_at=datetime(2027, 1, 6, 19, 20), area_id=school_id, kind="photo",
    )
    await _accept(async_client, first)
    session.expunge_all()
    commitments = list((await session.execute(select(Commitment))).scalars())
    assert len(commitments) == 1
    assert commitments[0].data["due_date"] == "2027-01-13"
    before = list((await session.execute(select(Notification))).scalars())
    assert {n.kind for n in before if n.status == "pending"} == {
        "commitment_lead", "commitment_due"}, [
        (n.kind, n.status, n.scheduled_for, n.idempotency_key) for n in before]

    moved = await _obligation_item(
        session, uid, title="Lab report: centripetal force",
        text="UPDATE: Lab report: centripetal force due Fri Jan 15",
        due_expression="due Fri Jan 15",
        observed_at=datetime(2027, 1, 11, 17, 19), area_id=school_id, kind="photo",
    )
    await _accept(async_client, moved)
    session.expunge_all()

    commitments = list((await session.execute(select(Commitment))).scalars())
    assert len(commitments) == 1, "moved deadline must not duplicate"
    assert commitments[0].data["due_date"] == "2027-01-15"
    notices = list((await session.execute(select(Notification))).scalars())
    pending = [n for n in notices if n.status == "pending"]
    # The moved deadline's lead+main pair is pending; the old pair retired.
    assert {n.kind for n in pending} == {"commitment_lead", "commitment_due"}, [
        (n.kind, n.status, n.scheduled_for, n.idempotency_key) for n in notices]
    main = next(n for n in pending if n.kind == "commitment_due")
    local = main.scheduled_for.replace(tzinfo=UTC).astimezone(
        ZoneInfo(ZONE))
    assert local.date() == date(2027, 1, 15), local
    stale = [n for n in notices if n.id not in {p.id for p in pending}]
    assert stale and all(n.status == "cancelled" for n in stale), [
        (n.kind, n.status, n.scheduled_for, n.idempotency_key) for n in notices]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_restatement_accept_cancels_superseded_reminder_row(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    """Moved commitment + stale Jan 13 row: any later accept/reconcile
    touching the commitment must cancel the superseded-date row, even
    when the accepted restatement does not itself move the date again.
    Exactly one pending reminder remains; the ledger shows cancelled.
    """
    session.add(mock_user)
    await session.flush()
    uid = mock_user.id
    await _profile(session, mock_user)
    school = LifeArea(user_id=uid, slug="school", name="School")
    session.add(school)
    await session.commit()
    school_id = school.id

    existing = Commitment(
        owner_user_id=uid, title="Lab report: centripetal force",
        status="planned",
        data={"due_date": "2027-01-15", "due_local_date": "2027-01-15",
              "date_precision": "date", "date_status": "resolved",
              "deadline_timezone": ZONE, "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source",
              "capture_ids": [str(uuid.uuid4())]},
    )
    session.add(existing)
    await session.flush()
    existing_id = existing.id
    session.add(ContextLink(
        life_area_id=school_id, target_type="commitment",
        target_id=existing_id))
    for day in (13, 15):
        session.add(Notification(
            owner_user_id=uid, commitment_id=existing_id,
            kind="commitment_due", title=existing.title,
            scheduled_for=datetime(2027, 1, day, 17, 0),  # 09:00 Vancouver
            status="pending",
            idempotency_key=(
                f"due:{existing_id}:date:2027-01-{day}:{ZONE}"),
        ))
    await session.commit()
    session.expunge_all()

    item = await _obligation_item(
        session, uid, title="Lab report: centripetal force",
        text="Lab report: centripetal force due Fri Jan 15",
        due_expression="due Fri Jan 15",
        observed_at=datetime(2027, 1, 12, 17, 19),
        area_id=school_id, kind="photo",
    )
    await _accept(async_client, item)
    session.expunge_all()

    notices = list((await session.execute(select(Notification))).scalars())
    pending = [n for n in notices if n.status == "pending"]
    assert {n.kind for n in pending} == {"commitment_lead", "commitment_due"}, [
        (n.kind, n.status, n.scheduled_for, n.idempotency_key) for n in notices]
    main = next(n for n in pending if n.kind == "commitment_due")
    assert main.scheduled_for.date() == date(2027, 1, 15)
    stale = [n for n in notices if n.id not in {p.id for p in pending}]
    assert stale and all(n.status == "cancelled" for n in stale), [
        (n.status, n.scheduled_for, n.idempotency_key) for n in notices]

    ledger = (await async_client.get(
        f"/api/v1/notifications/ledger?commitment_id={existing_id}")).json()
    states = {entry["scheduled_for"][:10]: entry["status"]
              for entry in ledger["reminders"]}
    assert states.get("2027-01-13") == "cancelled", ledger
    assert states.get("2027-01-15") == "pending", ledger
