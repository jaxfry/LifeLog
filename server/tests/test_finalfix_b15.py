"""B15 final-fix: abstention spam, compact completeness, board rephoto.

Sim-final (cf2ee41) trust-breakers:
1. 23 reader_abstention items/14d, never self-clear, pending 14-28,
   accept -> 409 loop.
2. Compact wake brief named 34/42 due-today; UBC deadline absent Jan 15.
3. Board rephoto with moved date duplicated the commitment (exact title,
   similarity 1.0, possible_duplicate_of set) and the stale Jan 13
   reminder fired.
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
from app.models.context import ContextLink, LifeArea, ReviewItem
from app.models.files import Commitment, Notification
from app.services.abstention import maybe_surface_abstention, obligation_like
from app.services.brief_quality import render_compact
from app.services.commitments import ensure_due_reminder

ZONE = "America/Vancouver"
NOW = datetime.now(UTC).replace(tzinfo=None)


def _today() -> date:
    return datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date()


def _phrase(day: date) -> str:
    return f"due {day.strftime('%B')} {day.day}, {day.year}"


async def _capture(session: AsyncSession, user: User, text: str) -> Capture:
    capture = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=NOW, timezone=ZONE, text_content=text)
    session.add(capture)
    await session.commit()
    return capture


# ------------------------------------------------------------- 1. abstention


def test_obligation_like_requires_due_or_task_plus_action() -> None:
    # Strong: due phrase + date, or task noun + action verb + date.
    assert obligation_like("Chemistry titration lab due Fri Jan 8, submit on Canvas")
    assert obligation_like("Reminder: physics assignment deadline tomorrow")
    assert obligation_like("Finish the worksheet by Friday")
    assert obligation_like("Submit UBC application Jan 15")
    assert obligation_like("Remember to hand in the permission slip tomorrow")
    # Weak mentions must not nag: noun+weekday or modal+weekday alone.
    assert not obligation_like("The final exam schedule for Friday is posted")
    assert not obligation_like("Project showcase Monday in the gym, bring snacks")
    assert not obligation_like("Must be nice out there, see you Friday")
    assert not obligation_like("Physics final is on Friday, good luck everyone")
    assert not obligation_like("Due to the rain we stayed in and watched a film")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_abstention_not_created_when_commitment_tracks_capture(
    session: AsyncSession, mock_user: User,
) -> None:
    """Reprocessing after accept: commitment stores capture_ids (list).

    The old _already_tracked checked data['capture_id'] (singular), which
    commitments never store, so every re-read of an accepted capture
    spawned a 'nothing tracked' hint for work that was tracked.
    """
    capture = await _capture(
        session, mock_user, "Lab report: centripetal force due Wed Jan 13")
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Lab report: centripetal force",
        status="planned",
        data={"capture_ids": [str(capture.id)], "due_date": "2027-01-13"},
    ))
    await session.commit()
    item = await maybe_surface_abstention(session, capture, tracked_count=0)
    await session.commit()
    assert item is None or item.status != "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_abstention_self_clears_when_later_processing_tracks(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(
        session, mock_user, "Essay draft due Friday, submit on Canvas")
    item = await maybe_surface_abstention(session, capture, tracked_count=0)
    await session.commit()
    assert item is not None and item.status == "pending"
    # Later run tracks it via a commitment linked by capture_ids.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Essay draft", status="planned",
        data={"capture_ids": [str(capture.id)]},
    ))
    await session.commit()
    await maybe_surface_abstention(session, capture, tracked_count=0)
    await session.commit()
    await session.refresh(item)
    assert item.status != "pending", "hint must self-clear once tracked"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_abstention_not_created_after_obligation_decided(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(
        session, mock_user, "Club form due Monday, hand in to office")
    session.add(ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        capture_id=capture.id, title="Track this obligation? Club form",
        status="rejected",
    ))
    await session.commit()
    item = await maybe_surface_abstention(session, capture, tracked_count=0)
    await session.commit()
    assert item is None or item.status != "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_abstention_dedupes_same_text_across_captures(
    session: AsyncSession, mock_user: User,
) -> None:
    text = "Essay draft due Friday, submit on Canvas"
    first = await _capture(session, mock_user, text)
    second = await _capture(session, mock_user, text)
    item1 = await maybe_surface_abstention(session, first, tracked_count=0)
    await session.commit()
    item2 = await maybe_surface_abstention(session, second, tracked_count=0)
    await session.commit()
    assert item1 is not None and item1.status == "pending"
    assert item2 is None or item2.id == item1.id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_abstention_accept_is_clean_not_409(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    capture = await _capture(
        session, mock_user, "Essay draft due Friday, submit on Canvas")
    item = await maybe_surface_abstention(session, capture, tracked_count=0)
    await session.commit()
    assert item is not None
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision", json={"decision": "accept", "value": {}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] in {"accepted", "dismissed"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_dismiss_abstention_hints_only(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    for text in ("Essay draft due Friday, submit on Canvas",
                 "Lab report due Monday, hand in by noon"):
        capture = await _capture(session, mock_user, text)
        await maybe_surface_abstention(session, capture, tracked_count=0)
    obligation_item = ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Track this obligation? Real deadline", status="pending",
    )
    session.add(obligation_item)
    await session.commit()
    response = await async_client.post(
        "/api/v1/inbox/bulk-dismiss", json={"kind": "reader_abstention"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["dismissed_count"] == 2, body
    session.expire_all()
    await session.refresh(obligation_item)
    assert obligation_item.status == "pending", "bulk-dismiss must not eat obligations"
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "reader_abstention",
        ReviewItem.status == "pending"))).scalars())
    assert pending == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_abstention_expires_after_seven_days(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.abstention import expire_stale_abstentions

    capture = await _capture(
        session, mock_user, "Essay draft due Friday, submit on Canvas")
    item = await maybe_surface_abstention(session, capture, tracked_count=0)
    await session.commit()
    assert item is not None and item.expires_at is not None
    assert await expire_stale_abstentions(
        session, mock_user.id, now=NOW + timedelta(days=6)) == 0
    assert await expire_stale_abstentions(
        session, mock_user.id, now=NOW + timedelta(days=8)) == 1
    await session.commit()
    await session.refresh(item)
    assert item.status == "dismissed"


# ------------------------------------------------------------- 2. compact brief


def _due_entry(title: str, due: date, *, protected: bool = True) -> dict:
    return {"id": str(uuid.uuid4()), "title": title,
            "due_date": due.isoformat(), "protected": protected,
            "source_ref": str(uuid.uuid4())}


def test_compact_names_all_due_today_on_heavy_morning() -> None:
    """Jan 15 sim shape: 8 due today incl. UBC, cap 900 named only 5."""
    today = date(2027, 1, 15)
    titles = [
        "AP practice FRQ", "Confirm scholarship nomination interest with counselling",
        "Equilibrium worksheet", "Lab report: centripetal force",
        "PCB design draft", "Reload Compass card",
        "Submit UBC admission application", "UBC admission deadline",
    ]
    due = [_due_entry(title, today) for title in titles]
    due += [_due_entry("Problem set 6.4", today + timedelta(days=1)),
            _due_entry("Reading pp.120-126", today + timedelta(days=1))]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=3, max_chars=900, today=today, adaptive=True,
    )
    named = [entry["title"] for entry in brief["open_commitments"]
             if entry["due"] == today.isoformat()]
    assert len(named) == 8, brief
    assert any("UBC admission" in title for title in named), brief
    assert not (brief.get("overflow") or {}).get("due_today"), brief
    assert brief["budget"]["bytes"] <= 1600, brief["budget"]


def test_compact_tiny_explicit_budget_still_respected() -> None:
    today = date(2027, 1, 15)
    due = [_due_entry(f"Assignment number {i} with a long title", today)
           for i in range(8)]
    brief = render_compact(
        moment="wake", due=due, needs_review=[], unreadable_captures=0,
        pending_inbox_count=0, max_chars=500, today=today,
    )
    assert brief["budget"]["bytes"] <= 500, brief["budget"]
    assert brief["open_commitments"], brief


def test_compact_abstention_count_separate_from_pending() -> None:
    brief = render_compact(
        moment="wake", due=[], needs_review=[], unreadable_captures=0,
        pending_inbox_count=2, abstention_count=9, max_chars=900,
        today=date(2027, 1, 15),
    )
    assert brief["pending_inbox_count"] == 2
    assert brief["abstention_count"] == 9


# ------------------------------------------------------------- 3. board rephoto


@pytest.mark.asyncio
@pytest.mark.integration
async def test_board_rephoto_moved_date_updates_school_commitment(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    """Exact-title rephoto, item untagged, capture+commitment School-linked.

    Sim-final: match downgraded to uncertain by the untagged-source guard
    (item.life_area_id None) even though both captures and the existing
    commitment are linked to School, so accept duplicated the commitment
    and the stale reminder fired.
    """
    session.add(mock_user)
    await session.flush()
    school = LifeArea(user_id=mock_user.id, slug="school", name="School")
    session.add(school)
    await session.commit()
    old_due, new_due = _today() + timedelta(days=5), _today() + timedelta(days=7)
    existing = Commitment(
        owner_user_id=mock_user.id, title="Lab report: centripetal force",
        status="planned",
        data={"due_date": old_due.isoformat(), "date_precision": "date",
              "deadline_timezone": ZONE, "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source",
              "capture_ids": [str(uuid.uuid4())]},
    )
    session.add(existing)
    await session.flush()
    await ensure_due_reminder(session, existing)
    session.add(ContextLink(life_area_id=school.id, target_type="commitment",
                            target_id=existing.id))
    await session.commit()

    capture = Capture(
        user_id=mock_user.id, kind="photo", status="ready", captured_at=NOW,
        timezone=ZONE, text_content=f"UPDATE: Lab report: centripetal force {_phrase(new_due)}",
    )
    session.add(capture)
    await session.flush()
    session.add(ContextLink(life_area_id=school.id, target_type="capture",
                            target_id=capture.id))
    quote = capture.text_content
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": NOW.isoformat(), "timezone": ZONE,
              "capture_id": str(capture.id),
              "proposed_action": {
                  "title": "Lab report: centripetal force",
                  "intent": "obligation", "operation": "track",
                  "due_expression": _phrase(new_due), "deadline_quote": quote}},
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id, capture_id=capture.id,
        life_area_id=None,  # the sim shape: untagged item, linked capture
        title="Track this obligation? Lab report: centripetal force",
        summary=quote, payload={"claim_id": str(claim.id)}, consequential=True,
        choices=[{"id": "accept", "label": "Track obligation"},
                 {"id": "reject", "label": "Keep as memory"}],
    )
    session.add(item)
    await session.commit()

    inbox = (await async_client.get("/api/v1/inbox")).json()
    preview = next(r for r in inbox if r["id"] == str(item.id))["obligation"]
    moved = preview.get("moved_deadline") or {}
    assert moved.get("match") == "confident", preview
    assert moved.get("commitment_id") == str(existing.id)
    assert "possible_duplicate" not in preview["blockers"], preview

    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision", json={"decision": "accept", "value": {}},
    )
    assert response.status_code == 200, response.text
    session.expire_all()
    commitments = list((await session.execute(select(Commitment))).scalars())
    assert len(commitments) == 1, "rephoto must not duplicate"
    assert commitments[0].id == existing.id
    assert commitments[0].data["due_date"] == new_due.isoformat()
    notices = list((await session.execute(select(Notification))).scalars())
    pending = [n for n in notices if n.status == "pending"]
    # AJ lead+main pair: one active pair, stale pair superseded.
    assert sorted(n.kind for n in pending) == [
        "commitment_due", "commitment_lead"], [
        (n.status, n.scheduled_for) for n in notices]
    assert any(n.status == "cancelled" for n in notices), "stale reminder superseded"
