"""Integration-18 cross-wall tests (DA attribution door).

DA (e2c0a75, smoke c17 fix) adds one coalesced, ask-charged
``attribution_correction`` Inbox card per quarantined pile and makes
acceptance promote non-held suggested twins. Its interactions:

- DA x BW: pile cards charge the structure budget; the cold daily
  cap (structure <=1/day) defers the second pile invisibly, largest
  pile first, ledger never exceeds the cap, re-ensure never
  double-charges, and a deferred pile is never released by silence.
- DA x CV: ratification priority (school > roster > timetable >
  attribution > structure) is unchanged by the new Inbox card;
  ratifying school/roster releases no held work; accepting the DA
  card afterwards removes the per-capture ratification attribution
  asks for that pile. A stale DA card must never override an
  explicit ratification correction already made for a capture in
  its pile (corrections stick, CV).
- DA x CZ1: releasing a held row whose plain paraphrase twin
  already exists mints no duplicate and names/pushes the work once.
- Robin wall: accepting the owner pile never releases the
  separately-named Robin pile (brief/push/reminder), and bulk
  triage never sweeps attribution cards.

Synthetic only; ``now`` injected where the API takes it. Ask-ledger
charging uses wall-clock now in ``ensure_attribution_review_cards``
(no ``now`` parameter), so cap tests rely on the cold phase of a
freshly created mock user, exactly like the DA lane tests.
"""

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.api.inbox import list_inbox
from app.models.ask_ledger import AskLedgerEntry
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import ask_load_summary
from app.services.escalation import pending_escalations
from app.services.inbox import bulk_triage, decide_review_item
from app.services.mcp_server import compile_context_brief
from app.services.ratification import (
    decide_ratification,
    list_ratification_proposals,
)
from app.services.school_support import SchoolCaptureObserver
from app.services.shared_device import (
    ensure_attribution_review_cards,
    quarantine_proposal,
    track_owner_obligation,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)  # naive UTC; owner-local Jan 6 07:00
GRID = "\n".join([
    "N = 19:00-07:00", "D = 07:00-19:00",
    "2027-01-04 2027-01-05 2027-01-06",
    "Robin Ashford N N OFF",
    "Sam Lee D OFF D",
])


async def _profile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()


async def _brief_titles(session, user, now=BASE):
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace",
        token_prefix="llg_i18", token_hash=uuid.uuid4().hex,
        scope_all_areas=True, capabilities=["read"])
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=4000, now=now)
    titles = [e.get("title") or e.get("t")
              for e in brief.get("open_commitments") or []]
    titles += [e.get("title") for e in brief.get("unaccepted_due") or []]
    return [t for t in titles if t]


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


async def _pending_notices(session, title):
    rows = list((await session.execute(select(Notification))).scalars())
    return [n for n in rows
            if n.status == "pending" and title in (n.title or "")]


async def _ledger_cards(session, user):
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == user.id))).scalars())
    return ask_load_summary(ledger)["cards"]


# -------------------------------------------------------------- DA x BW

@pytest.mark.asyncio
@pytest.mark.integration
async def test_both_piles_surface_ranked_inbox_shows_both(
        session, mock_user):
    """DG: two piles both surface, each recorded once; inbox shows
    both ranked; re-ensure double-charges nothing and releases
    nothing (silence is not consent)."""
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    await _quarantined_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=due, greeting="Maya Chen")
    await _quarantined_capture(
        session, mock_user, title="Pay chemistry textbook invoice",
        due=due, greeting="Maya Chen")
    _robin_cap, robin_held = await _quarantined_capture(
        session, mock_user, title="Pay Robin Ashford car insurance",
        due=due, greeting="Robin Ashford")

    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 2
    by_label = {(c.payload or {}).get("guessed_label"): c for c in cards}
    maya, robin = by_label["Maya Chen"], by_label["Robin Ashford"]
    assert not (maya.payload or {}).get("ask_deferred"), maya.payload
    assert not (robin.payload or {}).get("ask_deferred"), robin.payload
    assert await _ledger_cards(session, mock_user) == 2

    # Inbox shows both, attribution ranked first, waiting count 0.
    from fastapi import Response

    response = Response()
    visible = await list_inbox(
        response, status="pending", limit=100, capture_id=None,
        digest_batch_id=None, session=session, user=mock_user)
    visible_ids = {str(i.id) for i in visible}
    assert str(maya.id) in visible_ids
    assert str(robin.id) in visible_ids
    assert response.headers["x-inbox-waiting"] == "0"
    assert await _ledger_cards(session, mock_user) == 2

    # Re-ensure neither double-charges nor releases anything.
    again = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert {c.id for c in again} == {maya.id, robin.id}
    assert await _ledger_cards(session, mock_user) == 2
    await session.refresh(robin)
    assert not (robin.payload or {}).get("ask_deferred")
    await session.refresh(robin_held)
    assert robin_held.status == "suggested"
    assert (robin_held.data or {}).get("quarantined") is True


# -------------------------------------------------------------- DA x CV

@pytest.mark.asyncio
@pytest.mark.integration
async def test_cv_priority_intact_and_da_accept_clears_attribution(
        session, mock_user):
    """School > roster > attribution order survives the DA card;
    ratifying school/roster releases no held work; the DA accept
    then releases the pile and the per-capture ratification
    attribution asks for it disappear (one decision, both doors)."""
    await _profile(session, mock_user)
    session.add(Capture(
        user_id=mock_user.id, kind="photo", text_content=GRID,
        captured_at=datetime(2027, 1, 4, 15, 0), timezone=ZONE))
    for i, text in enumerate(
            ["homework due Friday", "quiz tomorrow",
             "assignment posted"]):
        capture = Capture(
            user_id=mock_user.id, kind="note", text_content=text,
            captured_at=datetime(2027, 1, 4, 15, 0)
            + timedelta(days=i % 2, hours=i),
            timezone=ZONE)
        session.add(capture)
        await session.flush()
        await SchoolCaptureObserver().note_context(session, capture, text)
    await session.commit()
    cap, held = await _quarantined_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 8), greeting="Maya Chen")
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 1

    listed = await list_ratification_proposals(session, mock_user)
    kinds = [p["kind"] for p in listed["proposals"]]
    assert kinds.index("school_activation") < kinds.index("roster"), kinds
    assert kinds.index("roster") < kinds.index("attribution"), kinds

    roster = next(p for p in listed["proposals"] if p["kind"] == "roster")
    decided = await decide_ratification(
        session, mock_user, kind="roster",
        proposal_id=roster["proposal_id"], decision="right",
        value={"row_label": "Robin Ashford"})
    assert decided["applied"] is True
    school = next(
        p for p in listed["proposals"] if p["kind"] == "school_activation")
    decided = await decide_ratification(
        session, mock_user, kind="school_activation",
        proposal_id=school["proposal_id"], decision="right")
    assert decided["applied"] is True
    await session.commit()
    # Higher-priority ratifications released/promoted nothing held.
    await session.refresh(held)
    assert held.status == "suggested"
    assert (held.data or {}).get("quarantined") is True
    assert "Submit Physics lab report 1" not in await _brief_titles(
        session, mock_user)

    await decide_review_item(session, cards[0], "attribution_mine",
                             {"claim_confirmation": "Maya Chen"})  # FJ typed name
    await session.commit()
    await session.refresh(held)
    assert held.status == "planned"
    assert not (held.data or {}).get("quarantined")
    listed = await list_ratification_proposals(session, mock_user)
    # The released pile's per-capture attribution ask is gone
    # (unrelated legacy attribution asks may remain).
    assert str(cap.id) not in [
        p["proposal_id"] for p in listed["proposals"]
        if p["kind"] == "attribution"], listed


@pytest.mark.asyncio
@pytest.mark.integration
async def test_stale_da_card_never_overrides_explicit_correction(
        session, mock_user):
    """CV correction-stickiness vs DA stale payload: one capture in
    the Maya pile is explicitly corrected to Maya (other) on the
    ratification surface after the DA card was minted. Accepting
    the stale DA card must release only the still-undecided
    capture, never flip the explicit correction or its held row."""
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    cap_other, held_other = await _quarantined_capture(
        session, mock_user, title="Renew Maya Chen parking permit",
        due=due, greeting="Maya Chen")
    _cap_mine, held_mine = await _quarantined_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=due, greeting="Maya Chen")
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    assert str(cap_other.id) in (cards[0].payload or {})["capture_ids"]

    # Explicit ratification decision: this one really is Maya's.
    decided = await decide_ratification(
        session, mock_user, kind="attribution",
        proposal_id=str(cap_other.id), decision="right")
    assert decided["applied"] is True
    await session.commit()
    await session.refresh(cap_other)
    assert cap_other.actor_kind == "other"
    assert cap_other.attribution_source == "explicit"

    await decide_review_item(session, cards[0], "attribution_mine",
                             {"claim_confirmation": "Maya Chen"})  # FJ typed name
    await session.commit()

    await session.refresh(cap_other)
    assert cap_other.actor_kind == "other", (
        "stale DA accept overrode an explicit correction")
    await session.refresh(held_other)
    assert held_other.status == "suggested"
    assert (held_other.data or {}).get("quarantined") is True
    titles = await _brief_titles(session, mock_user)
    assert "Renew Maya Chen parking permit" not in titles
    assert not await _pending_notices(
        session, "Renew Maya Chen parking permit")
    # The undecided capture in the pile still releases normally.
    await session.refresh(held_mine)
    assert held_mine.status == "planned"
    assert "Submit Physics lab report 1" in titles


# ------------------------------------------------------------- DA x CZ1

@pytest.mark.asyncio
@pytest.mark.integration
async def test_release_with_plain_identity_twin_no_duplicate(
        session, mock_user):
    """Legacy plain paraphrase twin + held row: DA release promotes
    the held row, mints nothing, and brief/push name the work once
    (CZ1 identity dedupe across the release boundary)."""
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    _cap, held = await _quarantined_capture(
        session, mock_user,
        title="Chemistry titration lab report", due=due,
        greeting="Maya Chen")
    plain = Commitment(
        owner_user_id=mock_user.id,
        title="Submit Chemistry titration lab report",
        status="suggested",
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "confidence_word": "high", "source": "extraction"})
    session.add(plain)
    await session.commit()
    before = list((await session.execute(select(Commitment))).scalars())
    assert len(before) == 2
    # Held twin suppresses the plain twin pre-release (int-17 wall).
    assert not any("titration" in t for t in await _brief_titles(
        session, mock_user))

    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    await decide_review_item(session, cards[0], "attribution_mine",
                             {"claim_confirmation": "Maya Chen"})  # FJ typed name
    await session.commit()

    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 2, [(r.title, r.status) for r in rows]
    await session.refresh(held)
    assert held.status == "planned"
    titles = await _brief_titles(session, mock_user)
    assert sum("titration" in t for t in titles) == 1, titles
    entries = await pending_escalations(session, mock_user.id, now=BASE)
    assert sum("titration" in e["title"] for e in entries) <= 1, entries
    notices = await _pending_notices(session, "titration")
    assert len(notices) == 1, [(n.kind, n.title) for n in notices]


# ----------------------------------------------------------- Robin wall

@pytest.mark.asyncio
@pytest.mark.integration
async def test_owner_pile_accept_and_bulk_never_release_robin(
        session, mock_user):
    """Owner-name pile accept (alias learned) + a bulk triage sweep
    leave the Robin pile held, unnamed and unpushed; its card is
    still pending for its own explicit decision."""
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    await _quarantined_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=due, greeting="Maya Chen")
    await _quarantined_capture(
        session, mock_user, title="Pay chemistry textbook invoice",
        due=due, greeting="Maya Chen")
    robin_cap, robin_held = await _quarantined_capture(
        session, mock_user, title="Pay Robin Ashford car insurance",
        due=due, greeting="Robin Ashford")
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    by_label = {(c.payload or {}).get("guessed_label"): c for c in cards}

    await bulk_triage(session, user_id=mock_user.id)
    await session.commit()
    await session.refresh(robin_held)
    assert robin_held.status == "suggested"
    assert (robin_held.data or {}).get("quarantined") is True

    await decide_review_item(session, by_label["Maya Chen"], "attribution_mine",
                             {"claim_confirmation": "Maya Chen"})  # FJ typed name
    await session.commit()

    await session.refresh(robin_cap)
    assert robin_cap.actor_kind == "unknown"
    assert robin_cap.attribution_source != "explicit"
    await session.refresh(robin_held)
    assert robin_held.status == "suggested"
    assert (robin_held.data or {}).get("quarantined") is True
    titles = await _brief_titles(session, mock_user)
    assert "Submit Physics lab report 1" in titles
    assert "Pay Robin Ashford car insurance" not in titles
    assert not await _pending_notices(
        session, "Pay Robin Ashford car insurance")
    entries = await pending_escalations(session, mock_user.id, now=BASE)
    assert not any("Robin" in e["title"] for e in entries), entries
    robin_card = await session.get(ReviewItem, by_label["Robin Ashford"].id)
    assert robin_card.status == "pending"
