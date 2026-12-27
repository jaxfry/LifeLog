"""Megaloop DA: suggested-promotion / brief-push recovery (smoke c17).

Smoke c17 (bd38632): duplicates fixed, brief due 0.143/0.0, push S1
0/0. Obligations extracted (recall/effR 1.0) but stuck ``suggested``
13/14 + 12/14, brief open counts 0 from day 5, inbox all accepted.
Evidence shape: every stuck row is quarantined
(attribution_pending/quarantined). Two mechanisms stack:

1. Corroboration auto-accepts two-source obligations into planned
   (user_confirmed=False, corroboration_tracked=True); the BX/CB
   shared-source sweep later quarantines their captures and demotes
   them planned -> suggested, cancelling pushes, because only
   explicit user confirmation outranks the inferred sweep. CZ2's
   direct suggested path correctly excludes held rows, so brief/push
   starve. The only release door was the ratification surface --
   no Inbox card ever asked the one batched attribution question,
   so the pile (and the owner's real-name alias) never resolved.
2. Accepting a card whose suggested twin already exists does not
   always promote it: claim_confirmation match/canonical paths and
   the held commitment_acceptance path leave status/flags such that
   brief/push still exclude the accepted work.

Semantics: user acceptance = ratification, must surface (planned +
reminder + brief). Held never promotes by acceptance of an
obligation card, silence, corroboration or digest -- only an
explicit attribution decision releases it, and that decision must
be askable in the Inbox as one coalesced, ask-charged card per
pile. Unaccepted non-held suggested stays provisional hedged
(CZ2/AT). Synthetic only; ``now`` injected where the API takes it.
"""

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import ask_load_summary
from app.services.escalation import pending_escalations, sweep_inbox_escalations
from app.services.inbox import decide_review_item, review_source_obligation_claim
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    ensure_attribution_review_cards,
    load_owner_labels,
    quarantine_proposal,
    sweep_shared_sources,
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


def _brief_titles(brief):
    titles = [e.get("title") or e.get("t")
              for e in brief.get("open_commitments") or []]
    titles += [e.get("title") for e in brief.get("unaccepted_due") or []]
    return titles


async def _brief(session, user, now=BASE):
    grant = await _grant(session, user)
    return await compile_context_brief(
        session, grant, moment="wake", max_chars=1200, now=now)


async def _pending_notices(session, title):
    rows = list((await session.execute(select(Notification))).scalars())
    return [n for n in rows
            if n.status == "pending" and title in (n.title or "")]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accept_claim_confirmation_promotes_suggested_twin(
    session, mock_user,
):
    """Acceptance = ratification: suggested twin -> planned + push."""
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    row = Commitment(
        owner_user_id=mock_user.id, title="Pay daycare invoice 4",
        status="suggested",
        data={"due_date": due.isoformat(), "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "source": "extraction"})
    session.add(row)
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment",
        predicate="obligation", extractor="test", extraction_version=1,
        ontology_version="test", derivation_key=uuid.uuid4().hex,
        interpretation_confidence=0.9, conclusion_confidence=0.8,
        value={"title": "Pay daycare invoice 4",
               "resolved_date": due.isoformat()},
        data={"quote": f"Pay daycare invoice 4 due {due.isoformat()}"})
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=mock_user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=claim.id,
        title="Confirm this task: Pay daycare invoice 4",
        payload={"claim_id": str(claim.id), "due_date": due.isoformat()},
        consequential=True, confidence=0.8)
    session.add(item)
    await session.commit()

    await decide_review_item(session, item, "accept")
    await session.commit()

    await session.refresh(row)
    assert row.status == "planned"
    assert (row.data or {}).get("user_confirmed") is True
    # No duplicate mint (CZ1 identity).
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1
    assert "Pay daycare invoice 4" in _brief_titles(
        await _brief(session, mock_user))
    assert await _pending_notices(session, "Pay daycare invoice 4")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_commitment_acceptance_never_promotes(session, mock_user):
    """Held never promotes by an obligation-card accept (BX wall)."""
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    row = Commitment(
        owner_user_id=mock_user.id, title="Renew Robin Ashford licence",
        status="suggested",
        data={"due_date": due.isoformat(), "deadline_timezone": ZONE,
              "attribution_pending": True, "quarantined": True})
    session.add(row)
    await session.flush()
    item = ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        source_type="commitment", source_id=row.id,
        title="Review discovered work: Renew Robin Ashford licence",
        payload={"commitment_id": str(row.id),
                 "due_date": due.isoformat()},
        consequential=True, confidence=0.9)
    session.add(item)
    await session.commit()

    await decide_review_item(session, item, "accept")
    await session.commit()
    await session.refresh(row)
    assert row.status == "suggested"
    assert (row.data or {}).get("quarantined") is True
    assert "Renew Robin Ashford licence" not in _brief_titles(
        await _brief(session, mock_user))
    assert await pending_escalations(session, mock_user.id, now=BASE) == []
    assert not await _pending_notices(session, "Robin Ashford")


async def _quarantined_capture(session, user, *, title, due, greeting):
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE, intent=title,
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
async def test_attribution_card_releases_held_pile_and_learns_alias(
    session, mock_user,
):
    """The missing door: one coalesced Inbox ask per held pile.

    Owner greeted by real name (username ``regular``): captures
    quarantine, obligation held dateless in brief/push. Accepting
    the attribution card is the explicit decision that releases
    the pile, promotes held -> planned, re-arms the reminder and
    learns the alias. Re-ensuring never double-charges the ask.
    """
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    _cap, held = await _quarantined_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=due, greeting="Maya Chen")
    assert held is not None and held.status == "suggested"
    assert "Submit Physics lab report 1" not in _brief_titles(
        await _brief(session, mock_user))

    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    card = cards[0]
    assert card.kind == "attribution_correction"
    assert card.status == "pending"
    assert not (card.payload or {}).get("ask_deferred")
    # Held obligation titles are not named on the ask itself.
    assert "Physics lab" not in (card.title or "")
    assert "Physics lab" not in (card.summary or "")

    again = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert [c.id for c in again] == [card.id]
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert ask_load_summary(ledger)["cards"] == 1

    await decide_review_item(session, card, "accept")
    await session.commit()
    await session.refresh(held)
    assert held.status == "planned"
    assert not (held.data or {}).get("quarantined")
    assert "Maya Chen" in await load_owner_labels(session, mock_user)
    assert "Submit Physics lab report 1" in _brief_titles(
        await _brief(session, mock_user))
    assert await _pending_notices(session, "Submit Physics lab report 1")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attribution_reject_and_dismiss_keep_held(session, mock_user):
    """Silence/dismissal never ratifies; reject keeps held tracked."""
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    _cap, held = await _quarantined_capture(
        session, mock_user, title="Pay Robin Ashford car insurance",
        due=due, greeting="Robin Ashford")
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 1

    await decide_review_item(session, cards[0], "dismiss")
    await session.commit()
    await session.refresh(held)
    assert held.status == "suggested"
    assert (held.data or {}).get("quarantined") is True
    # Dismissed pile is not immediately re-asked.
    assert await ensure_attribution_review_cards(
        session, mock_user.id) == []
    await session.commit()
    assert "Pay Robin Ashford car insurance" not in _brief_titles(
        await _brief(session, mock_user))


async def _claim(session, user, *, title, due, app="Mail"):
    quote = f"Reminder: {title} is due {due.isoformat()}"
    capture = Capture(
        user_id=user.id, kind="note", status="ready", captured_at=BASE,
        timezone=ZONE, intent=title, text_content=quote,
        context_hints={"source": "clip", "source_app": app})
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9, interpretation_confidence=0.9,
        data={"statement": quote, "quote": quote, "grounding_exact": True,
              "observed_at": BASE.isoformat(), "timezone": ZONE,
              "capture_id": str(capture.id),
              "observation_kind": "commitment",
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track", "due_expression": due.isoformat(),
                  "deadline_quote": quote}})
    session.add(claim)
    await session.commit()
    return claim


@pytest.mark.asyncio
@pytest.mark.integration
async def test_corroboration_sweep_hold_then_attribution_accept_restores(
    session, mock_user,
):
    """Harness shape end to end (smoke c17 p1/p2).

    Two sources corroborate -> planned + pushes. Shared-source
    sweep quarantines the captures and demotes to suggested/held
    (brief/push correctly exclude held). The sweep must surface
    the attribution ask; accepting it restores planned + brief +
    push, without releasing the separately-named Robin pile.
    """
    await _profile(session, mock_user)
    due = date(2027, 1, 9)
    title = "Submit overtime claim form 1"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    assert first is not None and second is not None
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1 and rows[0].status == "planned"
    assert (rows[0].data or {}).get("corroboration_tracked") is True
    assert await _pending_notices(session, title)

    # The mailbox turns out to name multiple actors (owner + Robin).
    session.add(Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=BASE + timedelta(days=1), timezone=ZONE,
        intent="Renew library card",
        text_content="Hi regular,\n\nRenew library card due 2027-01-12.",
        context_hints={"source": "clip", "source_app": "Mail"}))
    _robin_cap, robin_held = await _quarantined_capture(
        session, mock_user, title="Pay Robin Ashford car insurance",
        due=date(2027, 1, 10), greeting="Robin Ashford")
    result = await sweep_shared_sources(
        session, mock_user.id, owner_labels=["regular"])
    await session.commit()
    assert result["quarantined"] >= 2

    row = rows[0]
    await session.refresh(row)
    assert row.status == "suggested"
    assert (row.data or {}).get("quarantined") is True
    assert title not in _brief_titles(await _brief(session, mock_user))
    assert not await _pending_notices(session, title)

    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "attribution_correction",
        ReviewItem.status == "pending"))).scalars())
    # Cue-less/shared pile and Robin-named pile are separate asks:
    # accepting one must never release the other.
    assert len(cards) == 2, [(c.title, c.payload) for c in cards]
    shared_card = next(
        c for c in cards if not (c.payload or {}).get("guessed_label"))
    await decide_review_item(session, shared_card, "accept")
    await session.commit()

    await session.refresh(row)
    assert row.status == "planned"
    assert not (row.data or {}).get("quarantined")
    assert title in _brief_titles(await _brief(session, mock_user))
    assert await _pending_notices(session, title)
    # Robin pile untouched by the shared-pile decision.
    await session.refresh(robin_held)
    assert robin_held.status == "suggested"
    assert (robin_held.data or {}).get("quarantined") is True
    assert "Pay Robin Ashford car insurance" not in _brief_titles(
        await _brief(session, mock_user))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ignorer_unaccepted_suggested_hedged_not_ratified(
    session, mock_user,
):
    """Ignorer protection: hedged brief/digest, status stays suggested."""
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    row = Commitment(
        owner_user_id=mock_user.id, title="Book Noah dentist appointment 1",
        status="suggested",
        data={"due_date": due.isoformat(), "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "source": "extraction", "confidence_word": "high"})
    session.add(row)
    await session.commit()

    entries = await pending_escalations(session, mock_user.id, now=BASE)
    assert [e["title"] for e in entries] == [
        "Book Noah dentist appointment 1"]
    assert entries[0]["provisional"] is True
    assert "Book Noah dentist appointment 1" in _brief_titles(
        await _brief(session, mock_user))
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "Book Noah dentist appointment 1" in (digest.title or "")
    assert "not confirmed" in (digest.title or "")
    await session.refresh(row)
    assert row.status == "suggested"  # silence never ratifies
