"""FQ aged c34 cancelled provisional (synthetic, aged-driver shape).

c34: cancelled obligation still named unaccepted_due day15 both
personas + p1 overflow-counted through d91, byte-identical to c33
despite FI/FM. FI's test hand-fed a closure *claim* to
review_source_obligation_claim; the aged path never guarantees one
(model extraction/proposals may produce no closure claim, or a
paraphrase closure_candidate cannot govern). The verbatim capture
text is explicit -- "Cancelled: harborview grant report" / "The
harborview grant report is cancelled and no longer required" -- so
closure retirement/suppression must not depend on a model claim:
deterministic enforcement over capture evidence at retirement,
mint, entry (unaccepted_due naming) and overflow counting.
"""

from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.abstention import maybe_surface_abstention
from app.services.escalation import provisional_entries_for_items
from app.services.inbox import closure_suppressed_commitment_ids

DAY0 = datetime(2027, 1, 4, 16, 0)


def day(n):
    return DAY0 + timedelta(days=n)


def _clip(session, owner, d, title, text, **kw):
    capture = Capture(
        user_id=owner, kind="note", status="ready", captured_at=day(d),
        intent=title, text_content=text,
        context_hints={"source_app": "Mail"}, **kw)
    session.add(capture)
    return capture


def _obligation(session, owner, d=5, label="harborview grant report",
                person="Ruth Calloway", due="2027-01-16"):
    return _clip(
        session, owner, d, f"Submit {label}",
        f"From: {person} <{person.split()[0].lower()}@example.org>\n"
        f"Subject: Submit {label}\n\n"
        f"Please submit the {label} by {due}. "
        f"This is due {due}. - {person}")


def _cancellation(session, owner, d=8, label="harborview grant report",
                  person="Ruth Calloway", **kw):
    return _clip(
        session, owner, d, f"Cancelled: {label}",
        f"From: {person} <{person.split()[0].lower()}@example.org>\n"
        f"Subject: Cancelled: {label}\n\n"
        f"The {label} is cancelled and no longer required. "
        f"Do not submit it. - {person}", **kw)


async def _pending(session, owner):
    return list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner,
        ReviewItem.status == "pending"))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_aged_shape_no_model_claim_card_retired_never_named(
        session, mock_user):
    # Aged order: obligation clip d5 mints the rescue card, the
    # cancellation clip d8 is processed with no model closure claim.
    capture = _obligation(session, mock_user.id)
    await session.commit()
    card = await maybe_surface_abstention(
        session, capture, tracked_count=0)
    await session.commit()
    assert card is not None and card.status == "pending"
    assert "harborview" in card.title.casefold()

    cancel = _cancellation(session, mock_user.id)
    await session.commit()
    await maybe_surface_abstention(session, cancel, tracked_count=0)
    await session.commit()

    # Retirement: the provisional card itself is dismissed, stamped.
    await session.refresh(card)
    assert card.status == "dismissed"
    assert (card.payload or {}).get("closure_retired")
    assert not any("harborview" in (c.title or "").casefold()
                   for c in await _pending(session, mock_user.id))
    # Entry + overflow: no provisional entry at day15 (naming) or
    # day91 (ancient overflow counting derives from entries).
    for d in (15, 31, 91):
        entries = await provisional_entries_for_items(
            session, [card], now=day(d), today=day(d).date())
        assert entries == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_entry_defence_when_cancellation_never_processed(
        session, mock_user):
    # Card minted; cancellation capture exists but no lane ever
    # processed it (no claim, no abstention pass). Entry suppression
    # reads the verbatim announcement itself.
    capture = _obligation(session, mock_user.id)
    _cancellation(session, mock_user.id)
    await session.commit()
    card = ReviewItem(
        user_id=mock_user.id, kind="reader_abstention",
        source_type="capture", source_id=capture.id,
        capture_id=capture.id,
        title=("Track this obligation? Please submit the harborview "
               "grant report by 2027-01-16. This"),
        payload={"rescue_obligations": [{
            "title": ("Please submit the harborview grant report "
                      "by 2027-01-16. This"),
            "due_date": "2027-01-16"}]})
    session.add(card)
    # Suggested-row twin: overflow/open-list suppression too.
    row = Commitment(
        owner_user_id=mock_user.id,
        title="Please submit the harborview grant report",
        status="suggested",
        data={"capture_ids": [str(capture.id)],
              "due_date": "2027-01-16"})
    session.add(row)
    await session.commit()

    for d in (15, 91):
        entries = await provisional_entries_for_items(
            session, [card], now=day(d), today=day(d).date())
        assert entries == []
    suppressed = await closure_suppressed_commitment_ids(
        session, mock_user.id, [row])
    assert str(row.id) in suppressed


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_capture_before_mint_blocks_rescue(
        session, mock_user):
    # Same-scope reverse order, still no model claim: cancellation
    # evidence exists before the rescue would mint.
    _cancellation(session, mock_user.id)
    capture = _obligation(session, mock_user.id)
    await session.commit()
    item = await maybe_surface_abstention(
        session, capture, tracked_count=0)
    await session.commit()
    assert item is None or not any(
        "harborview" in (r.get("title") or "").casefold()
        for r in (item.payload or {}).get("rescue_obligations") or [])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_neighbour_new_cycle_and_reinstatement_pass(
        session, mock_user):
    _cancellation(session, mock_user.id)
    await session.commit()
    # Neighbour subject still rescues.
    neighbour = _obligation(
        session, mock_user.id, label="elmwood credential renewal",
        person="Paula Desai")
    await session.commit()
    item = await maybe_surface_abstention(
        session, neighbour, tracked_count=0)
    await session.commit()
    assert item is not None and item.status == "pending"

    # New cycle: same subject, evidence after the cancellation.
    fresh = _obligation(session, mock_user.id, d=40, due="2027-03-01")
    await session.commit()
    item = await maybe_surface_abstention(
        session, fresh, tracked_count=0)
    await session.commit()
    assert item is not None and item.status == "pending"
    assert "harborview" in item.title.casefold()

    # Reinstatement announcement after closure: last event wins,
    # pre-closure evidence may surface again.
    _clip(session, mock_user.id, 20,
          "Harborview grant report back on",
          "From: Ruth <ruth@example.org>\n"
          "Subject: Harborview grant report back on\n\n"
          "The harborview grant report is back on. - Ruth Calloway")
    old = _obligation(session, mock_user.id, d=5)
    await session.commit()
    entries_card = ReviewItem(
        user_id=mock_user.id, kind="reader_abstention",
        source_type="capture", source_id=old.id, capture_id=old.id,
        title=("Track this obligation? Please submit the harborview "
               "grant report by 2027-01-16. This"),
        payload={"rescue_obligations": [{
            "title": ("Please submit the harborview grant report "
                      "by 2027-01-16. This"),
            "due_date": "2027-01-16"}]})
    session.add(entries_card)
    await session.commit()
    entries = await provisional_entries_for_items(
        session, [entries_card], now=day(15), today=day(15).date())
    assert len(entries) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_other_partition_and_unknown_actor_do_not_suppress(
        session, mock_user):
    capture = _obligation(session, mock_user.id)
    # Another subject's cancellation + a quarantined unknown-actor
    # cancellation must not retire the owner's provisional work.
    _cancellation(session, mock_user.id, subject_kind="other")
    _cancellation(session, mock_user.id, actor_kind="unknown")
    await session.commit()
    card = await maybe_surface_abstention(
        session, capture, tracked_count=0)
    await session.commit()
    assert card is not None and card.status == "pending"
    entries = await provisional_entries_for_items(
        session, [card], now=day(15), today=day(15).date())
    assert len(entries) == 1
    assert "harborview" in entries[0]["title"].casefold()
