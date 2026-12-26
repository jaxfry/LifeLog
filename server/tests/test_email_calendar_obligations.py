"""Email/calendar obligations and moved-deadline reconciliation (B7).

Sim-baseline examples (night-run/sim/data/comms.json): UBC application email
(comm-017), AP CS milestone email (comm-079), calendar UBC deadline
(comm-144), titration lab report moved Jan 12 -> Jan 14 (comm-026/048).
Synthetic data; dates relative to run day.
"""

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
from app.models.context import ContextLink, LifeArea, MemoryPolicy, ReviewItem
from app.models.files import Commitment, Notification
from app.services.commitments import ensure_due_reminder
from app.services.incremental import record_evidence_change
from tests.reader_fixtures import obligation, read_batch

ZONE = "America/Vancouver"


def _today():
    return datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date()


def _phrase(day) -> str:
    return f"due {day.strftime('%B')} {day.day}, {day.year}"


async def _capture(session, user, text, *, intent=None, hints=None):
    now = datetime.now(UTC).replace(tzinfo=None)
    capture = Capture(
        user_id=user.id, kind="note", status="ready", captured_at=now, timezone=ZONE,
        intent=intent, text_content=text, context_hints=hints or {},
    )
    session.add(capture)
    await session.flush()
    await record_evidence_change(
        session, owner=user.id, kind="capture", identifier=capture.id, occurred_at=now,
        immediate=True,
    )
    await session.commit()
    return capture


async def _source_items(session):
    return list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "source_obligation", ReviewItem.status == "pending",
    ))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_email_clip_obligation_reaches_inbox_and_bulk_accepts(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    due = _today() + timedelta(days=10)
    quote = f"AP Computer Science milestone 2 is {_phrase(due)} at midnight."
    text = f"From: Ms. Garcia <garcia@example>\nSubject: AP CS milestone 2\n\n{quote}"
    await _capture(session, mock_user, text, intent="AP CS milestone 2",
                   hints={"source": "clip", "source_app": "Mail"})
    await read_batch(session, {
        **obligation(quote, "Submit AP CS project milestone 2", _phrase(due)),
        "modality": "reported", "attribution": "Ms. Garcia",
    })
    items = await _source_items(session)
    assert len(items) == 1, "email obligation must reach the Inbox, not vanish"
    inbox = (await async_client.get("/api/v1/inbox")).json()
    row = next(r for r in inbox if r["id"] == str(items[0].id))
    preview = row["obligation"]
    assert preview["quote"] == quote
    assert preview["due_date"] == due.isoformat()
    assert preview["capture_id"]
    assert preview["confident"] is True, preview

    body = (await async_client.post("/api/v1/inbox/bulk-accept", json={})).json()
    assert [r["item_id"] for r in body["accepted"]] == [str(items[0].id)], body
    commitment = (await session.execute(select(Commitment))).scalars().one()
    assert commitment.title == "Submit AP CS project milestone 2"
    assert commitment.data["due_date"] == due.isoformat()
    notices = list((await session.execute(select(Notification).where(
        Notification.status == "pending"))).scalars())
    # AJ lead+main pair for source obligations.
    assert sorted(n.kind for n in notices) == [
        "commitment_due", "commitment_lead"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reported_obligation_in_plain_note_is_not_silently_dropped(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    due = _today() + timedelta(days=10)
    quote = f"UBC undergraduate admission applications close {_phrase(due)[4:]}."
    await _capture(session, mock_user, f"Forwarded reminder: {quote}")
    await read_batch(session, {
        **obligation(quote, "Submit UBC admission application", _phrase(due)[4:]),
        "modality": "reported", "attribution": "UBC Admissions",
    })
    items = await _source_items(session)
    assert len(items) == 1
    assert "UBC" in items[0].title
    # Third-party obligation is never auto-tracked without the user.
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_calendar_deadline_with_explicit_time_reaches_inbox(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    due_day = _today() + timedelta(days=10)
    stamp = f"{due_day.isoformat()}T23:59:00-08:00"
    quote = "UBC undergraduate admission application deadline."
    text = f"UBC admission deadline\n{stamp} - {stamp}\n{quote} Submit before midnight."
    await _capture(session, mock_user, text, intent="calendar")
    await read_batch(session, {
        **obligation(quote, "UBC admission deadline", None),
        "kind": "event", "modality": "reported", "attribution": "calendar",
    })
    items = await _source_items(session)
    assert len(items) == 1, "calendar deadline must reach the Inbox"
    inbox = (await async_client.get("/api/v1/inbox")).json()
    preview = next(r for r in inbox if r["id"] == str(items[0].id))["obligation"]
    assert preview["due_at"] is not None, preview
    assert preview["confident"] is True, preview
    response = await async_client.post(
        f"/api/v1/inbox/{items[0].id}/decision", json={"decision": "accept", "value": {}},
    )
    assert response.status_code == 200, response.text
    commitment = (await session.execute(select(Commitment))).scalars().one()
    assert commitment.due_at is not None
    notices = list((await session.execute(select(Notification).where(
        Notification.status == "pending"))).scalars())
    # AJ lead+main pair for source obligations.
    assert sorted(n.kind for n in notices) == [
        "commitment_due", "commitment_lead"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_user_voice_obligation_still_auto_tracks_without_inbox_item(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    due = _today() + timedelta(days=3)
    quote = f"Remind me to finish the UBC personal profile, {_phrase(due)}."
    await _capture(session, mock_user, quote, intent="voice_note")
    await read_batch(session, obligation(quote, "Finish UBC personal profile", _phrase(due)))
    commitments = list((await session.execute(select(Commitment))).scalars())
    assert [c.title for c in commitments] == ["Finish UBC personal profile"]
    assert await _source_items(session) == []


async def _seed_existing(session, user, title, due_day):
    record = Commitment(
        owner_user_id=user.id, title=title, status="planned",
        data={"due_date": due_day.isoformat(), "date_precision": "date",
              "deadline_timezone": ZONE, "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source"},
    )
    session.add(record)
    await session.flush()
    await ensure_due_reminder(session, record)
    await session.commit()
    return record


async def _seed_source_item(session, user, title, due_day, *, life_area_id=None):
    now = datetime.now(UTC).replace(tzinfo=None)
    capture = Capture(user_id=user.id, kind="note", status="ready", captured_at=now,
                      timezone=ZONE, intent="deadline moved",
                      context_hints={"source": "clip", "source_app": "Mail"},
                      text_content=f"{title} {_phrase(due_day)}.")
    session.add(capture)
    await session.flush()
    quote = capture.text_content
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={"quote": quote, "grounding_exact": True, "observed_at": now.isoformat(),
              "timezone": ZONE, "capture_id": str(capture.id),
              "proposed_action": {"title": title, "intent": "obligation",
                                  "operation": "track", "due_expression": _phrase(due_day),
                                  "deadline_quote": quote}},
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation", source_type="memory_claim",
        source_id=claim.id, capture_id=capture.id, life_area_id=life_area_id,
        title=f"Track this obligation? {title}", summary=quote,
        payload={"claim_id": str(claim.id)}, consequential=True,
        choices=[{"id": "accept", "label": "Track obligation"},
                 {"id": "reject", "label": "Keep as memory"}],
    )
    session.add(item)
    await session.commit()
    return item, claim


@pytest.mark.asyncio
@pytest.mark.integration
async def test_moved_deadline_updates_existing_instead_of_duplicating(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    old_due, new_due = _today() + timedelta(days=5), _today() + timedelta(days=7)
    existing = await _seed_existing(
        session, mock_user, "Submit Chemistry titration lab report", old_due)
    item, _ = await _seed_source_item(
        session, mock_user, "Chemistry titration lab report", new_due)

    inbox = (await async_client.get("/api/v1/inbox")).json()
    preview = next(r for r in inbox if r["id"] == str(item.id))["obligation"]
    moved = preview.get("moved_deadline")
    assert moved and moved["match"] == "confident", preview
    assert moved["commitment_id"] == str(existing.id)
    assert moved["from_due_date"] == old_due.isoformat()
    assert moved["to_due_date"] == new_due.isoformat()

    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision", json={"decision": "accept", "value": {}},
    )
    assert response.status_code == 200, response.text
    session.expire_all()
    commitments = list((await session.execute(select(Commitment))).scalars())
    assert len(commitments) == 1, "moved deadline must not duplicate"
    record = commitments[0]
    assert record.id == existing.id
    assert record.data["due_date"] == new_due.isoformat()
    assert record.data["due_history"][-1]["due_date"] == old_due.isoformat()
    notices = list((await session.execute(select(Notification).order_by(
        Notification.created_at))).scalars())
    pending = [n for n in notices if n.status == "pending"]
    cancelled = [n for n in notices if n.status == "cancelled"]
    # AJ lead+main pair moves together; superseded pair is cancelled.
    # AT: the provisional lead for the old date is cancelled too.
    assert sorted(n.kind for n in pending) == [
        "commitment_due", "commitment_lead"]
    assert sorted(n.kind for n in cancelled) == [
        "commitment_due", "commitment_lead", "provisional_lead"]
    assert min(n.scheduled_for for n in pending) > min(
        n.scheduled_for for n in cancelled)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_uncertain_match_is_flagged_and_never_auto_merged(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    old_due, new_due = _today() + timedelta(days=5), _today() + timedelta(days=7)
    existing = await _seed_existing(
        session, mock_user, "Chemistry titration lab report", old_due)
    item, _ = await _seed_source_item(
        session, mock_user, "Chemistry lab report summary", new_due)

    inbox = (await async_client.get("/api/v1/inbox")).json()
    preview = next(r for r in inbox if r["id"] == str(item.id))["obligation"]
    assert preview.get("moved_deadline", {}).get("match") == "uncertain", preview
    assert preview["confident"] is False
    assert "possible_duplicate" in preview["blockers"]

    body = (await async_client.post("/api/v1/inbox/bulk-accept", json={})).json()
    assert body["accepted"] == []
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision", json={"decision": "accept", "value": {}},
    )
    assert response.status_code == 200, response.text
    await session.refresh(existing)
    assert existing.data["due_date"] == old_due.isoformat(), "false merge is worse"
    assert len(list((await session.execute(select(Commitment))).scalars())) == 2


@pytest.mark.asyncio
@pytest.mark.integration
async def test_numbered_assignments_never_confidently_merge(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    await _seed_existing(session, mock_user,
                         "Physics rotational dynamics problem set 7",
                         _today() + timedelta(days=5))
    item, _ = await _seed_source_item(
        session, mock_user, "Physics rotational dynamics problem set 8",
        _today() + timedelta(days=7))
    inbox = (await async_client.get("/api/v1/inbox")).json()
    preview = next(r for r in inbox if r["id"] == str(item.id))["obligation"]
    moved = preview.get("moved_deadline") or {}
    assert moved.get("match") != "confident", preview


@pytest.mark.asyncio
@pytest.mark.integration
async def test_moved_match_respects_life_area_scoping(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(mock_user)
    await session.flush()
    school = LifeArea(user_id=mock_user.id, slug="school", name="School")
    personal = LifeArea(user_id=mock_user.id, slug="personal", name="Personal")
    session.add_all([school, personal])
    await session.commit()
    old_due, new_due = _today() + timedelta(days=5), _today() + timedelta(days=7)
    existing = await _seed_existing(
        session, mock_user, "Submit Chemistry titration lab report", old_due)
    session.add_all([
        ContextLink(life_area_id=personal.id, target_type="commitment",
                    target_id=existing.id),
        MemoryPolicy(user_id=mock_user.id, target_type="commitment",
                     target_id=existing.id, visibility="selected_areas",
                     allowed_area_ids=[str(personal.id)]),
    ])
    await session.commit()
    item, claim = await _seed_source_item(
        session, mock_user, "Chemistry titration lab report", new_due,
        life_area_id=school.id)
    session.add_all([
        ContextLink(life_area_id=school.id, target_type="memory_claim",
                    target_id=claim.id),
        MemoryPolicy(user_id=mock_user.id, target_type="memory_claim",
                     target_id=claim.id, visibility="selected_areas",
                     allowed_area_ids=[str(school.id)]),
    ])
    await session.commit()

    inbox = (await async_client.get("/api/v1/inbox")).json()
    preview = next(r for r in inbox if r["id"] == str(item.id))["obligation"]
    assert not preview.get("moved_deadline"), preview
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision", json={"decision": "accept", "value": {}},
    )
    assert response.status_code == 200, response.text
    await session.refresh(existing)
    assert existing.data["due_date"] == old_due.isoformat()
    assert len(list((await session.execute(select(Commitment))).scalars())) == 2
