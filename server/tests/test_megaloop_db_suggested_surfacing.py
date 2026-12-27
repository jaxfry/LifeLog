"""Megaloop DB: suggested-commitment surfacing (smoke c18).

c18 evidence correction: the stuck pile is not non-held -- every
suggested row in both cells (13/13 p1, 11/11 p2) is quarantined, so
CZ2/brief/push correctly exclude it. DA minted one attribution card
per cell; after that decision new held captures kept arriving, but
no second card ever became visible: the re-ask is structure-class
and cold-phase BW caps (structure <=2/7d, all <=3/7d) were already
spent by commitment digests + inferred-structure asks, so the card
sat ask_deferred/invisible (brief pending counts rose to 11 while
the Inbox showed nothing to decide). Separately, ordinary non-held
suggested rows with no card (extraction) brief/push hedged via CZ2
but have no acceptance surface at all, and the compact wake brief
strips their provisional hedge.

Fix policy pinned here: ordinary suggested surfaces hedged in
brief, digest/lead push under caps, and one BW-digest-coalesced
acceptance card (bulk-acceptable on explicit expansion); held
never names, but its attribution re-ask reserves the last
structure slot instead of starving behind inferred-structure asks.
Silence never ratifies. Synthetic only; ``now`` injected.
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
    record_ask_verdict,
)
from app.services.escalation import pending_escalations, sweep_inbox_escalations
from app.services.inbox import bulk_accept_confident, decide_review_item
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    ensure_attribution_review_cards,
    quarantine_proposal,
    track_owner_obligation,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)  # naive UTC; owner-local Jan 6 07:00


async def _profile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()


async def _grant(session, user):
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return grant


def _suggested(user, title, due, **data):
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        data={"due_date": due.isoformat(), "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "source": "extraction", **data})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ordinary_suggested_brief_hedged_card_and_bulk_accept(
    session, mock_user,
):
    """No-card suggested: hedged brief/digest + acceptance surface."""
    from app.services.inbox import ensure_suggested_commitment_cards

    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    rows = [
        _suggested(mock_user, "Submit overtime claim form 4", due,
                   consequential=True, interpretation_confidence=0.78),
        _suggested(mock_user, "Pay transit pass renewal 4", due,
                   consequential=True, interpretation_confidence=0.8),
    ]
    session.add_all(rows)
    await session.commit()

    # Brief names them hedged in the compact wake shape too.
    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200, now=BASE)
    named = {e["title"]: e for e in brief["open_commitments"]}
    assert "Submit overtime claim form 4" in named
    assert named["Submit overtime claim form 4"].get("provisional") is True

    # Push digest names hedged; silence ratifies nothing.
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "not confirmed" in (digest.title or "")
    for row in rows:
        await session.refresh(row)
        assert row.status == "suggested"

    # Acceptance surface: one coalesced BW digest card charge for
    # both members, expandable by batch, bulk-acceptable explicitly.
    cards = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert len(cards) == 2
    assert all(c.kind == "commitment_acceptance" for c in cards)
    assert all(not (c.payload or {}).get("ask_deferred") for c in cards)
    batches = {(c.payload or {})["ask_ledger"]["digest_batch_id"]
               for c in cards}
    assert len(batches) == 1
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert ask_load_summary(ledger)["cards"] == 1
    # Re-ensure is idempotent: no new cards, no new charge.
    again = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert {c.id for c in again} == {c.id for c in cards}

    bulk = await bulk_accept_confident(
        session, user_id=mock_user.id,
        item_ids=[c.id for c in cards])
    await session.commit()
    assert len(bulk["accepted"]) == 2, bulk
    for row in rows:
        await session.refresh(row)
        assert row.status == "planned"
        assert (row.data or {}).get("user_confirmed") is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_suggested_card_gates_held_conditional_sensitive_twin(
    session, mock_user,
):
    """Only ordinary suggested rows get an acceptance card."""
    from app.services.inbox import ensure_suggested_commitment_cards

    await _profile(session, mock_user)
    due = date(2027, 1, 9)
    ordinary = _suggested(mock_user, "Return library book bundle 4", due,
                          interpretation_confidence=0.85)
    twin = _suggested(mock_user, "Return library book bundle 4", due,
                      interpretation_confidence=0.85)
    held = _suggested(mock_user, "Pay Robin Ashford invoice", due,
                      attribution_pending=True, quarantined=True)
    conditional = _suggested(mock_user, "Maybe book dentist", due,
                             modality="possible",
                             interpretation_confidence=0.9)
    negated = _suggested(mock_user, "Do not pay invoice", due,
                         polarity="negative",
                         interpretation_confidence=0.9)
    sensitive = _suggested(mock_user, "Therapy Tuesdays booking", due,
                           interpretation_confidence=0.9)
    carded = _suggested(mock_user, "Finish Calculus problem set 4", due,
                        interpretation_confidence=0.85)
    session.add_all([ordinary, twin, held, conditional, negated,
                     sensitive, carded])
    await session.flush()
    # A pending source card already asks about the carded row's twin.
    session.add(ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Track this obligation? Finish Calculus problem set 4",
        payload={"due_date": due.isoformat()},
        consequential=True, confidence=0.7))
    await session.commit()

    cards = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    # DL: the owner's own sensitive row gets an acceptance card too,
    # labelled owner-only; held/conditional/negated still do not.
    assert [c.title for c in cards] == [
        "Review discovered work: Return library book bundle 4",
        "Review discovered work: Therapy Tuesdays booking"]
    assert cards[1].payload["sensitive_category"] == "health"
    assert cards[1].payload["owner_only"] is True
    assert cards[1].payload["broadcast_safe"] is False
    # Held/conditional/negated never name; sensitive names hedged
    # on the owner surface only.
    entries = await pending_escalations(
        session, mock_user.id, now=BASE, window_days=14)
    titles = {e["title"] for e in entries}
    assert "Pay Robin Ashford invoice" not in titles
    assert "Maybe book dentist" not in titles
    assert "Do not pay invoice" not in titles
    sensitive_entry = next(
        e for e in entries if e["title"] == "Therapy Tuesdays booking")
    assert sensitive_entry["owner_only"] is True
    assert "not confirmed" in sensitive_entry["hedge"]
    # CZ1 identity: the duplicate twin names once.
    assert [e["title"] for e in entries].count(
        "Return library book bundle 4") == 1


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


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attribution_reask_reserves_structure_slot(session, mock_user):
    """Smoke c18 shape: caps spent, held pile grows, re-ask starves.

    Cold account: first attribution card (structure) + two commitment
    digest cards fill all<=3/7d. DD: a new held pile's card surfaces
    anyway (cold attribution exemption, max 1 outstanding, charged
    exactly); an inferred-structure ask must not jump ahead of the
    pending attribution decision; its accept releases the pile.
    Held titles never name meanwhile.
    """
    await _profile(session, mock_user)
    mock_user.created_at = BASE - timedelta(days=2)
    session.add(mock_user)
    await session.commit()

    _cap, held1 = await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), greeting="Physics", at=BASE)
    cards = await ensure_attribution_review_cards(session, mock_user.id, now=BASE)
    await session.commit()
    assert len(cards) == 1
    assert not (cards[0].payload or {}).get("ask_deferred")
    await decide_review_item(session, cards[0], "reject")
    await session.commit()

    # Two commitment digest cards on later days spend the all-cap.
    for offset in (2, 4):
        at = BASE + timedelta(days=offset)
        item = ReviewItem(
            user_id=mock_user.id, kind="source_obligation",
            source_type="memory_claim", source_id=uuid.uuid4(),
            title=f"Track this obligation? Filler {offset}",
            payload={"due_date": (at + timedelta(days=3)).date().isoformat()},
            consequential=True, confidence=0.9)
        session.add(item)
        await session.flush()
        entry, reason = await charge_review_item_ask(session, item, now=at)
        assert entry is not None, reason
        await record_ask_verdict(
            session, mock_user.id, subject_type="review_item",
            subject_id=item.id, verdict="ratified",
            now=at + timedelta(hours=1))
        await session.commit()

    # New held pile arrives while caps are spent: DD surfaces it
    # the same day instead of the c18 deferred/invisible starvation.
    _cap2, held2 = await _held_capture(
        session, mock_user, title="Finish Calculus problem set 2",
        due=date(2027, 1, 14), greeting="Maya Chen",
        at=BASE + timedelta(days=5))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(days=5))
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert not (pending[0].payload or {}).get("ask_deferred"), pending[0].payload
    assert "Calculus" not in (pending[0].title or "")
    entries = await pending_escalations(
        session, mock_user.id, now=BASE + timedelta(days=5),
        window_days=14)
    assert all("Calculus" not in e["title"] for e in entries)

    # Day 8: inferred structure may not jump ahead of the pending
    # attribution decision (DD reserve covers visible cards).
    at = BASE + timedelta(days=8)
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=at)
    await session.commit()
    assert entry is None and reason == "attribution_reserve", reason

    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=at)
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert not (pending[0].payload or {}).get("ask_deferred")
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    # Charges measured exactly: 2 structure + 2 commitment cards
    # (the second attribution charge is the named cold exemption).
    assert ask_load_summary(ledger)["cards"] == 4

    await decide_review_item(session, pending[0], "accept")
    await session.commit()
    await session.refresh(held2)
    assert held2.status == "planned"
    assert not (held2.data or {}).get("quarantined")
    # The rejected Physics pile stays held, never released by Maya's yes.
    await session.refresh(held1)
    assert held1.status == "suggested"
    assert (held1.data or {}).get("quarantined") is True
