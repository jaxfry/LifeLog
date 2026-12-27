"""Integration-19 cross-wall tests (DB suggested surfacing, smoke c18).

DB (ae68b85) adds a BW-digest-coalesced ``commitment_acceptance``
card for ordinary suggested rows, bulk-accept for explicit digest
expansion, an attribution re-ask reserve on the structure budget,
sweep-triggered ensuring, and the compact-brief provisional hedge.
Its interactions, beyond the DB lane tests:

- DB x BW: the reserve blocks inferred structure (not commitment
  digests, and digests cannot steal the reserved slot); caps stay
  exact; a deferred acceptance card surfaces on a later sweep once
  the window rolls instead of staying invisible forever.
- DB x DA: a pile resolved elsewhere (explicit correction) must
  lift the reserve -- a stale deferred card cannot block structure
  asks forever; a row quarantined after its acceptance card was
  minted is hidden again and neither bulk, accept, nor reject on
  that card promotes/cancels held work.
- DB x CZ1: paraphrase twins get one acceptance ask; accepting the
  representative never re-asks the twin and brief names it once.
- Held never surfaces: the new sweep minting names ordinary
  suggested work hedged and never names the held row.

Synthetic only; ``now`` injected.
"""

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import (
    ask_load_summary,
    charge_review_item_ask,
    check_and_record_ask,
)
from app.services.escalation import pending_escalations, sweep_inbox_escalations
from app.services.inbox import (
    bulk_accept_confident,
    decide_review_item,
    ensure_suggested_commitment_cards,
)
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    ensure_attribution_review_cards,
    quarantine_proposal,
    track_owner_obligation,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)  # naive UTC; owner-local Jan 6 07:00


async def _profile(session, user, *, cold=False):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    if cold:
        user.created_at = BASE - timedelta(days=2)
        session.add(user)
    await session.commit()


def _suggested(user, title, due, **data):
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        data={"due_date": due.isoformat(), "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "source": "extraction", **data})


async def _held_capture(session, user, *, title, due, greeting, at):
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=at, timezone=ZONE, intent=title,
        text_content=f"Hi {greeting},\n\nReminder: {title} is due "
                     f"{due.isoformat()}.",
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label=greeting,
        evidence=["addressed to a named person"], reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(session, capture, user.username)
    await session.commit()
    return capture, held


async def _ledger_cards(session, user):
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == user.id))).scalars())
    return ask_load_summary(ledger)["cards"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reserve_blocks_structure_not_commitment_caps_exact(
    session, mock_user,
):
    """DB x BW: reserve priority without breaking caps or digests."""
    await _profile(session, mock_user, cold=True)
    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), greeting="Physics", at=BASE)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert not (cards[0].payload or {}).get("ask_deferred")
    await decide_review_item(session, cards[0], "reject")
    await session.commit()

    # Second pile same day: DD cold exemption surfaces it (the
    # first pile is decided, so max-1-outstanding is satisfied).
    _cap, held2 = await _held_capture(
        session, mock_user, title="Finish Calculus problem set 2",
        due=date(2027, 1, 14), greeting="Maya Chen", at=BASE)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert not (pending[0].payload or {}).get("ask_deferred")

    # Commitment digest is not reserve-blocked and cannot steal the
    # reserved structure slot (AB partition): it surfaces charged.
    row = _suggested(mock_user, "Return library book bundle 4",
                     date(2027, 1, 12), interpretation_confidence=0.85)
    session.add(row)
    await session.commit()
    accept_cards = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert len(accept_cards) == 1
    assert not (accept_cards[0].payload or {}).get("ask_deferred")
    assert await _ledger_cards(session, mock_user) == 3

    # Inferred structure waits behind the pending attribution card.
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=1))
    await session.commit()
    assert entry is None and reason == "attribution_reserve", reason

    # Decision lifts the reserve; structure resumes next day (the
    # attribution charge counts against the structure daily cap on
    # decision day -- caps exact).
    at = BASE + timedelta(days=8)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=at)
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert not (pending[0].payload or {}).get("ask_deferred")
    assert await _ledger_cards(session, mock_user) == 3
    await decide_review_item(session, pending[0], "dismiss")
    await session.commit()
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=at + timedelta(days=1))
    await session.commit()
    assert entry is not None, reason
    await session.refresh(held2)
    assert held2.status == "suggested"
    assert (held2.data or {}).get("quarantined") is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_stale_deferred_card_reserve_lifts_after_correction(
    session, mock_user,
):
    """DB x DA/CV: pile resolved elsewhere; no permanent reserve."""
    await _profile(session, mock_user, cold=True)
    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), greeting="Physics", at=BASE)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    await decide_review_item(session, cards[0], "reject")
    await session.commit()

    capture2, _held2 = await _held_capture(
        session, mock_user, title="Finish Calculus problem set 2",
        due=date(2027, 1, 14), greeting="Maya Chen", at=BASE)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert not (pending[0].payload or {}).get("ask_deferred")

    # Explicit correction on another door decides the whole pile.
    capture2.actor_kind = "owner"
    capture2.attribution_source = "explicit"
    session.add(capture2)
    await session.commit()

    # Reserve lifted (denial is the ordinary structure weekly cap
    # from the two attribution charges, not attribution_reserve).
    _entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=1))
    await session.commit()
    assert reason != "attribution_reserve", reason

    # Sweep ensuring retires the stale card instead of leaving a
    # pending deferred ask behind.
    await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(days=1))
    await session.commit()
    stale = await session.get(ReviewItem, pending[0].id)
    assert stale.status != "pending" or not (
        stale.payload or {}).get("ask_deferred")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_after_mint_never_surfaces_promotes_or_cancels(
    session, mock_user,
):
    """DB x DA: quarantine after mint re-hides the acceptance card."""
    await _profile(session, mock_user)
    row = _suggested(mock_user, "Pay Robin Ashford invoice",
                     date(2027, 1, 8), interpretation_confidence=0.85,
                     consequential=True)
    session.add(row)
    await session.commit()
    cards = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert len(cards) == 1
    assert not (cards[0].payload or {}).get("ask_deferred")

    # Shared-source sweep quarantines the row after the card minted.
    row.data = {**(row.data or {}), "attribution_pending": True,
                "quarantined": True}
    session.add(row)
    await session.commit()

    # Re-ensure (sweep trigger) re-hides it; held title not visible.
    cards = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert (cards[0].payload or {}).get("ask_deferred"), cards[0].payload
    _entry, reason = await charge_review_item_ask(
        session, cards[0], now=BASE)
    await session.commit()
    assert reason == "attribution_quarantined", reason
    entries = await pending_escalations(
        session, mock_user.id, now=BASE, window_days=14)
    assert all("Robin Ashford" not in e["title"] for e in entries)

    # Explicit bulk expansion skips it; reject does not cancel held.
    bulk = await bulk_accept_confident(
        session, user_id=mock_user.id, item_ids=[cards[0].id])
    await session.commit()
    assert bulk["accepted"] == [], bulk
    await decide_review_item(session, cards[0], "reject")
    await session.commit()
    await session.refresh(row)
    assert row.status == "suggested"
    assert (row.data or {}).get("quarantined") is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cz1_paraphrase_twins_one_card_accept_no_reask(
    session, mock_user,
):
    """DB x CZ1: one ask per obligation identity, brief names once."""
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    rows = [
        _suggested(mock_user, "Chemistry titration lab report", due,
                   interpretation_confidence=0.85),
        _suggested(mock_user, "Submit Chemistry titration lab report",
                   due, interpretation_confidence=0.85),
    ]
    session.add_all(rows)
    await session.commit()
    cards = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert len(cards) == 1, [c.title for c in cards]

    await decide_review_item(session, cards[0], "accept")
    await session.commit()
    # Twin is not re-asked: the planned representative owns it.
    again = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert [c for c in again if c.status == "pending"] == []
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace",
        token_prefix="llg_i19", token_hash=uuid.uuid4().hex,
        scope_all_areas=True, capabilities=["read"])
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200, now=BASE)
    named = [e["title"] for e in brief["open_commitments"]
             if "titration" in e["title"]]
    assert len(named) == 1, named
    all_rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert len(all_rows) == 2
    assert sorted(r.status for r in all_rows) == ["planned", "suggested"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_deferred_acceptance_card_surfaces_on_later_sweep(
    session, mock_user,
):
    """DB x BW: deferred digest member retries when window rolls."""
    await _profile(session, mock_user, cold=True)
    # Spend cold commitment <=2/7d with two earlier digest charges
    # (answered, so the outstanding-depth cap is not what binds).
    from app.services.amendments import record_ask_verdict

    for offset in (0, 2):
        subject_id = uuid.uuid4()
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="commitment",
            subject_type="review_item", subject_id=subject_id,
            surface="inbox", value_score=0.9,
            batch_id=uuid.uuid4(), now=BASE + timedelta(days=offset))
        assert entry is not None, reason
        await record_ask_verdict(
            session, mock_user.id, subject_type="review_item",
            subject_id=subject_id, verdict="ratified",
            now=BASE + timedelta(days=offset, hours=1))
    await session.commit()

    row = _suggested(mock_user, "Submit overtime claim form 4",
                     date(2027, 1, 15), interpretation_confidence=0.85)
    session.add(row)
    await session.commit()
    cards = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE + timedelta(days=4))
    await session.commit()
    assert len(cards) == 1
    assert (cards[0].payload or {}).get("ask_deferred"), cards[0].payload

    # Sweep trigger after the window rolls surfaces it, charged once.
    await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(days=8))
    await session.commit()
    card = await session.get(ReviewItem, cards[0].id)
    assert not (card.payload or {}).get("ask_deferred"), card.payload
    assert await _ledger_cards(session, mock_user) == 3
    await session.refresh(row)
    assert row.status == "suggested"  # surfacing ratifies nothing


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sweep_names_ordinary_hedged_never_held(session, mock_user):
    """Held never surfaces through DB's new sweep minting/push."""
    await _profile(session, mock_user)
    ordinary = _suggested(mock_user, "Submit overtime claim form 4",
                          date(2027, 1, 7), consequential=True,
                          interpretation_confidence=0.85)
    held = _suggested(mock_user, "Pay Robin Ashford invoice",
                      date(2027, 1, 7), consequential=True,
                      interpretation_confidence=0.85,
                      attribution_pending=True, quarantined=True)
    session.add_all([ordinary, held])
    await session.commit()

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "commitment_acceptance"))).scalars())
    assert [c.title for c in cards] == [
        "Review discovered work: Submit overtime claim form 4"]
    if result["notification_id"] is not None:
        note = await session.get(
            Notification, uuid.UUID(result["notification_id"]))
        text = f"{note.title or ''} {note.body or ''}"
        assert "Robin Ashford" not in text
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace",
        token_prefix="llg_i19b", token_hash=uuid.uuid4().hex,
        scope_all_areas=True, capabilities=["read"])
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200, now=BASE)
    # AB swap: once the acceptance card exists, hedged card naming
    # (unaccepted_due) wins over the open suggested entry; the work
    # is named exactly once, provisional, and held names nowhere.
    import json

    assert "Robin Ashford" not in json.dumps(brief)
    named = [e for e in brief.get("unaccepted_due") or []
             if e["title"] == "Submit overtime claim form 4"]
    assert len(named) == 1, brief
    assert named[0].get("provisional") is True
    assert all(e["title"] != "Submit overtime claim form 4"
               for e in brief["open_commitments"])
