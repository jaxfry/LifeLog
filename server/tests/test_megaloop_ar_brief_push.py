"""Megaloop CYCLE11 impl AR: brief due recall + push S1 recall.

Sim c5 diagnosis (RESULTS-c5.md evidence, typical actor): every brief
miss and every S1 push miss was one obligation lost upstream of the
brief/push surfaces, never admission or scheduling:

- student Calculus 5 / retiree choir 1: reader extracted nothing; the
  abstention hint fired but named no obligation and its accept meant
  "nothing to track" -> coverage rescue card (verbatim dated line).
- nurse overtime 2 / parent payroll 1: dated source card(s) rejected
  in one blind triage tap; nothing tracked, nothing pushed ->
  corroboration auto-track (two independent sources) + named digest.
- retiree cardiology 2: reader title-swapped to follow-up 3 on a quote
  naming 2; push named nonexistent work -> quote-governs title snap.
- Lead alert = main - 24h could land in post-night-shift sleep on a
  different roster day -> sleep-shifted lead.

Synthetic data only.
"""

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.abstention import (
    maybe_surface_abstention,
    rescue_obligations,
)
from app.services.commitments import ensure_due_reminder
from app.services.escalation import (
    provisional_entries_for_items,
    sweep_inbox_escalations,
)
from app.services.inbox import (
    decide_review_item,
    review_source_obligation_claim,
    snap_title_to_quote,
)

NOW = datetime(2027, 1, 20, 15, 0)


async def _claim(
    session: AsyncSession, user: User, *, title: str, due: date,
    quote: str | None = None, capture: Capture | None = None,
) -> MemoryClaim:
    quote = quote or f"Reminder: {title} is due {due.isoformat()}"
    if capture is None:
        capture = Capture(user_id=user.id, kind="note", status="ready",
                          captured_at=NOW, text_content=quote,
                          timezone="UTC")
        session.add(capture)
        await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9, interpretation_confidence=0.9,
        data={"statement": quote, "quote": quote, "grounding_exact": True,
              "observed_at": NOW.isoformat(), "timezone": "UTC",
              "capture_id": str(capture.id),
              "observation_kind": "commitment",
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track", "due_expression": due.isoformat(),
                  "deadline_quote": quote}},
    )
    session.add(claim)
    await session.commit()
    return claim


async def _commitments(session: AsyncSession) -> list[Commitment]:
    return list((await session.execute(select(Commitment))).scalars())


# ------------------------------------------------------------- title snap

@pytest.mark.unit
def test_snap_title_to_quote_digit_swap() -> None:
    quote = "Reminder: Book Anne cardiology follow-up 2 is due 2027-01-29"
    assert snap_title_to_quote(
        "Book Anne cardiology follow-up 3", quote
    ) == "Book Anne cardiology follow-up 2"
    # Verbatim already: no snap. Paraphrase far from quote: no snap.
    assert snap_title_to_quote(
        "Book Anne cardiology follow-up 2", quote) is None
    assert snap_title_to_quote("Call the clinic soon", quote) is None
    assert snap_title_to_quote("Book Anne cardiology follow-up 3", "") is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_swapped_title_card_and_commitment_use_quote(
    session: AsyncSession, mock_user: User,
) -> None:
    due = date(2027, 1, 29)
    claim = await _claim(
        session, mock_user, title="Book Anne cardiology follow-up 3",
        due=due,
        quote="Reminder: Book Anne cardiology follow-up 2 is due 2027-01-29")
    item = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim)
    await session.commit()
    assert item is not None
    assert item.title == (
        "Track this obligation? Book Anne cardiology follow-up 2")
    await decide_review_item(session, item, "accept")
    await session.commit()
    rows = await _commitments(session)
    assert [r.title for r in rows] == ["Book Anne cardiology follow-up 2"]
    notices = list((await session.execute(select(Notification))).scalars())
    assert notices and all(
        n.title == "Book Anne cardiology follow-up 2" for n in notices)


# ---------------------------------------------------------- corroboration

@pytest.mark.asyncio
@pytest.mark.integration
async def test_two_independent_sources_track_without_tap(
    session: AsyncSession, mock_user: User,
) -> None:
    due = NOW.date() + timedelta(days=6)
    title = "Submit overtime claim form 2"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    assert first is not None and first.status == "pending"
    assert await _commitments(session) == []

    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    assert second is not None and second.status == "accepted"
    await session.refresh(first)
    assert first.status == "accepted"
    assert (first.payload or {}).get("resolved_by") == "corroboration"
    rows = await _commitments(session)
    assert len(rows) == 1 and rows[0].title == title
    # Honest provenance: corroborated, never claimed user-confirmed.
    assert rows[0].data.get("corroboration_tracked") is True
    assert rows[0].data.get("user_confirmed") is False
    notices = list((await session.execute(
        select(Notification).order_by(Notification.scheduled_for)
    )).scalars())
    assert [n.kind for n in notices] == ["commitment_lead", "commitment_due"]
    assert all(n.title == title for n in notices)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_prior_rejection_vetoes_corroboration(
    session: AsyncSession, mock_user: User,
) -> None:
    due = date(2027, 1, 29)
    title = "Submit Hartman Dental payroll summary 1"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    assert first is not None
    await decide_review_item(session, first, "reject")
    await session.commit()

    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    third = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    # Fresh evidence may ask again; it may not override the owner's no.
    assert second is not None and second.status == "pending"
    assert third is not None and third.status == "pending"
    assert await _commitments(session) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_review_policy_never_auto_tracks(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        data={"note_action_policy": "review"}))
    await session.commit()
    due = date(2027, 1, 29)
    title = "Submit overtime claim form 2"
    for _ in range(2):
        item = await review_source_obligation_claim(
            session, owner=mock_user.id,
            claim=await _claim(session, mock_user, title=title, due=due))
        await session.commit()
        assert item is not None and item.status == "pending"
    assert await _commitments(session) == []


# ----------------------------------------------------------- coverage rescue

@pytest.mark.unit
def test_rescue_obligations_verbatim_only() -> None:
    lines = [
        "Reminder: Finish Calculus problem set 5 is due 2027-01-27 (Wednesday).",
        "Bring choir sheet music folder 1 due Jan 8, 2027",
        "The final exam is due Friday",
        "Cancelled: Bring choir sheet music folder 1 is due 2027-01-08",
        "Is the lab report due 2027-01-27?",
    ]
    found = rescue_obligations(lines, anchor=date(2027, 1, 4))
    assert [(r["title"], r["due_date"]) for r in found] == [
        ("Finish Calculus problem set 5", "2027-01-27"),
        ("Bring choir sheet music folder 1", "2027-01-08"),
    ]


async def _rescue_item(
    session: AsyncSession, user: User, *, due: date,
) -> ReviewItem:
    text = (f"From: reminders@example.org\n"
            f"Subject: Finish Calculus problem set 5\n\n"
            f"Reminder: Finish Calculus problem set 5 is due "
            f"{due.isoformat()}.\n")
    capture = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=NOW, text_content=text, timezone="UTC")
    session.add(capture)
    await session.commit()
    item = await maybe_surface_abstention(
        session, capture, tracked_count=0, text=text)
    await session.commit()
    assert item is not None
    return item


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rescue_card_provisional_digest_and_accept(
    session: AsyncSession, mock_user: User,
) -> None:
    due = NOW.date() + timedelta(days=1)
    item = await _rescue_item(session, mock_user, due=due)
    assert item.title == (
        "Track this obligation? Finish Calculus problem set 5")
    assert (item.payload or {}).get("rescue_obligations")

    entries = await provisional_entries_for_items(
        session, [item], now=NOW, today=NOW.date())
    assert [(e["title"], e["due_date"], e["bucket"]) for e in entries] == [
        ("Finish Calculus problem set 5", due.isoformat(), "due_tomorrow")]

    result = await sweep_inbox_escalations(session, mock_user.id, now=NOW)
    await session.commit()
    assert result["notification_id"]
    digest = (await session.execute(select(Notification).where(
        Notification.kind == "inbox_escalation"))).scalars().one()
    # Push title names the deadline + due date; hedge in title+body
    # (AT _digest_title superseded AR's inline title at integration).
    assert digest.title == (
        "Possible deadline (not confirmed): "
        "Finish Calculus problem set 5 due " + due.isoformat())
    assert "not confirmed" in digest.body

    await decide_review_item(session, item, "accept")
    await session.commit()
    rows = await _commitments(session)
    assert [r.title for r in rows] == ["Finish Calculus problem set 5"]
    assert rows[0].data.get("source") == "coverage_rescue"
    notices = list((await session.execute(select(Notification).where(
        Notification.commitment_id == rows[0].id))).scalars())
    assert {n.kind for n in notices} == {"commitment_lead", "commitment_due"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rescue_dismiss_is_respected(
    session: AsyncSession, mock_user: User,
) -> None:
    item = await _rescue_item(
        session, mock_user, due=NOW.date() + timedelta(days=1))
    await decide_review_item(session, item, "dismiss")
    await session.commit()
    assert await _commitments(session) == []
    entries = await provisional_entries_for_items(
        session, [item], now=NOW, today=NOW.date())
    assert entries == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_plain_hint_stays_quiet(
    session: AsyncSession, mock_user: User,
) -> None:
    text = "Homework assignment: the lab report is due Friday, don't forget."
    capture = Capture(user_id=mock_user.id, kind="note", status="ready",
                      captured_at=NOW, text_content=text, timezone="UTC")
    session.add(capture)
    await session.commit()
    item = await maybe_surface_abstention(
        session, capture, tracked_count=0, text=text)
    await session.commit()
    if item is not None:
        assert not (item.payload or {}).get("rescue_obligations")
        entries = await provisional_entries_for_items(
            session, [item], now=NOW, today=NOW.date())
        assert entries == []


# ------------------------------------------------------------- lead timing

@pytest.mark.asyncio
@pytest.mark.integration
async def test_lead_alert_shifted_out_of_roster_sleep(
    session: AsyncSession, mock_user: User,
) -> None:
    due = NOW.date() + timedelta(days=10)
    # Nights until due day (sleep 08:00-16:00), then days off
    # (sleep 23:00-07:00): main 09:00 due day is awake, lead 09:00 the
    # day before is post-shift sleep and must move to wake (16:00).
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        data={"personal_day": {
            "boundary_time": "17:00",
            "segments": [
                {"from_date": (due - timedelta(days=5)).isoformat(),
                 "boundary_time": "17:00", "label": "nights",
                 "sleep_start": "08:00", "sleep_end": "16:00"},
                {"from_date": due.isoformat(),
                 "boundary_time": "07:00", "label": "days off",
                 "sleep_start": "23:00", "sleep_end": "07:00"},
            ],
            "source": "ratified",
        }}))
    row = Commitment(
        owner_user_id=mock_user.id, title="Submit overtime claim form 2",
        status="planned",
        data={"due_date": due.isoformat(), "deadline_timezone": "UTC",
              "date_status": "resolved", "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source",
              "reminder_default": "standard"})
    session.add(row)
    await session.commit()
    await ensure_due_reminder(session, row)
    await session.commit()
    notices = list((await session.execute(
        select(Notification).order_by(Notification.scheduled_for)
    )).scalars())
    assert [n.kind for n in notices] == ["commitment_lead", "commitment_due"]
    lead, main = notices
    assert main.scheduled_for == datetime.combine(
        due, datetime.min.time()) + timedelta(hours=9)
    assert lead.scheduled_for == datetime.combine(
        due - timedelta(days=1), datetime.min.time()) + timedelta(hours=16)
    assert lead.scheduled_for < main.scheduled_for


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rescue_plus_source_card_corroborates(
    session: AsyncSession, mock_user: User,
) -> None:
    """Parent shape: email reader miss (rescue) + chat source card."""
    due = NOW.date() + timedelta(days=6)
    title = "Submit Hartman Dental payroll summary 1"
    card = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    assert card is not None and card.status == "pending"

    text = f"Reminder: {title} is due {due.isoformat()}."
    capture = Capture(user_id=mock_user.id, kind="note", status="ready",
                      captured_at=NOW, text_content=text, timezone="UTC")
    session.add(capture)
    await session.commit()
    rescue = await maybe_surface_abstention(
        session, capture, tracked_count=0, text=text)
    await session.commit()
    # EO: rescue corroborates the one owning card, no twin minted.
    assert rescue is not None and rescue.id == card.id
    assert rescue.status == "accepted"
    await session.refresh(card)
    assert card.status == "accepted"
    rows = await _commitments(session)
    assert len(rows) == 1 and rows[0].title == title
    assert rows[0].data.get("corroboration_tracked") is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_two_rescue_cards_corroborate(
    session: AsyncSession, mock_user: User,
) -> None:
    """Student shape: calendar + email both reader-missed, distinct text."""
    due = NOW.date() + timedelta(days=6)
    sentence = (f"Reminder: Finish Calculus problem set 5 is due "
                f"{due.isoformat()}.")
    texts = [
        f"Finish Calculus problem set 5\n{due.isoformat()} 09:00 - 10:00\n"
        f"{sentence}",
        f"From: reminders@example.org\n"
        f"Subject: Finish Calculus problem set 5\n\n{sentence}",
    ]
    items = []
    for text in texts:
        capture = Capture(user_id=mock_user.id, kind="note", status="ready",
                          captured_at=NOW, text_content=text,
                          timezone="UTC")
        session.add(capture)
        await session.commit()
        item = await maybe_surface_abstention(
            session, capture, tracked_count=0, text=text)
        await session.commit()
        assert item is not None
        items.append(item)
    # EO: second rescue corroborates the first card, no twin.
    assert items[0].id == items[1].id
    assert items[1].status == "accepted"
    await session.refresh(items[0])
    assert items[0].status == "accepted"
    rows = await _commitments(session)
    assert len(rows) == 1
    assert rows[0].title == "Finish Calculus problem set 5"
    assert rows[0].data.get("corroboration_tracked") is True
