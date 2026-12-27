"""INTEGRATION-34 cross-walls: FH+FI+FJ+FK+FL+FM on 39119fa.

Each test crosses at least two lanes; lane-local behaviour is
pinned by the lane files. Walls that must not weaken: privacy
(held/sensitive count-only, zero egress cold), silence ratifies
nothing, push budget 1/day, Inbox uncapped, gate 0/20.
Synthetic only.
"""

import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.escalation import (
    provisional_entries_for_items,
    schedule_provisional_leads,
)
from app.services.inbox import (
    decide_review_item,
    review_source_obligation_claim,
)
from app.services.local_protection import local_protection_sweep
from app.services.mcp_server import compile_context_brief
from app.services.push_plan_scheduler import run_push_plan_sweep
from app.services.shared_device import (
    AttributionClaimConfirmationRequired,
    capture_quarantined,
    ensure_attribution_review_cards,
    load_owner_alias_records,
    quarantine_proposal,
    track_owner_obligation,
)

ZONE = "America/Toronto"
# Jan 13 22:30 UTC = 17:30 Toronto: FL catch-up shape, due Jan 16.
NOW = datetime(2027, 1, 13, 22, 30)


async def _card(session, user, title, due, *, status="pending",
                capture=None):
    card = ReviewItem(
        user_id=user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        capture_id=capture.id if capture else None,
        title=f"Track this obligation? {title}",
        summary=f"Reminder: {title} is due {due}",
        payload={"obligation_title": title, "due_date": due},
        status=status, consequential=True)
    session.add(card)
    await session.commit()
    return card


async def _rows(session, user):
    return list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())


async def _egress(session, user):
    return list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == user.id,
        AgentAuditEvent.action == "model_egress"))).scalars())


async def _grant(session, user):
    session.add(PlanningProfile(owner_user_id=user.id, timezone=ZONE))
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace",
        token_prefix="llg_x", token_hash=uuid.uuid4().hex,
        capabilities=["read"], scope_all_areas=True, area_ids=[])
    session.add(grant)
    await session.commit()
    return grant


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cold_twin_and_catchup_lead_one_push_zero_egress(
        session, mock_user):
    """FH x FL: the overtime-2 card surfacing inside the lead
    window gets BOTH an FH suggested twin (push rung) and an FL
    provisional catch-up lead -- one obligation must not become
    two named pushes; budget is 1/day and cold egress stays 0."""
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    title = "Submit overtime claim form 2"
    # FL's exact surfacing shape: claim-backed provisional card
    # created Jan 13 17:30 Toronto, due Jan 16.
    from app.models.claims import MemoryClaim

    capture = Capture(
        user_id=mock_user.id, kind="photo", status="ready",
        captured_at=NOW, timezone=ZONE,
        text_content=f"{title} due 2027-01-16")
    session.add(capture)
    await session.flush()
    quote = f"{title} due January 16, 2027."
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment",
        predicate="obligation", extractor="test",
        extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex,
        conclusion_confidence=0.81, interpretation_confidence=0.81,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": "2027-01-13T22:30:00",
              "timezone": ZONE,
              "capture_id": str(capture.id),
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track",
                  "due_expression": "due January 16",
                  "deadline_quote": quote}})
    session.add(claim)
    await session.flush()
    card = ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        capture_id=capture.id,
        title=f"Track this obligation? {title}",
        summary=quote,
        payload={"claim_id": str(claim.id),
                 "due_date": "2027-01-16",
                 "due_local_date": "2027-01-16"},
        consequential=True, confidence=0.81)
    session.add(card)
    await session.commit()
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["minted"] == 1
    rows = await _rows(session, mock_user)
    assert len(rows) == 1 and rows[0].status == "suggested"
    assert (rows[0].data or {})["provisional_card_id"] == str(card.id)
    # FL catch-up lead for the same card + FH twin push rung.
    await schedule_provisional_leads(session, mock_user.id, now=NOW)
    await session.commit()
    sweep = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id])
    assert sweep["errors"] == 0
    notes = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id))).scalars())
    named = [n for n in notes if title in (n.title or "")]
    assert len(named) == 1, [
        (n.kind, n.title, n.scheduled_for) for n in notes]
    # Silence ratified nothing; cold lane made zero model calls.
    await session.refresh(card)
    assert card.status == "pending"
    assert await _egress(session, mock_user) == []


def _closure_claim(title="harborview grant report", observed=None):
    observed = observed or datetime(2027, 1, 12, 16, 0)
    return SimpleNamespace(
        id=uuid.uuid4(), conclusion_confidence=0.9,
        data={
            "statement": f"The {title} is cancelled and no longer "
                         "required. Do not submit it.",
            "quote": f"The {title} is cancelled and no longer "
                     "required. Do not submit it.",
            "observed_at": observed.isoformat(),
        })


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_tombstone_blocks_twin_mint_and_entry(
        session, mock_user):
    """FI x FH: closure announced before any card exists; a
    legacy pending card + pre-closure capture afterwards mint
    no FH twin, and a pre-existing twin yields no provisional
    entry (named or counted)."""
    await review_source_obligation_claim(
        session, owner=mock_user.id, claim=_closure_claim())
    await session.commit()
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 9, 16, 0), timezone=ZONE,
        text_content="Reminder: Submit harborview grant report "
                     "is due 2027-01-16")
    session.add(capture)
    await session.commit()
    card = await _card(
        session, mock_user, "Submit harborview grant report",
        "2027-01-16", capture=capture)
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["minted"] == 0, result
    assert await _rows(session, mock_user) == []
    entries = await provisional_entries_for_items(
        session, [card], now=NOW, today=NOW.date())
    assert entries == []
    # Pre-existing twin (minted before the announcement in a
    # prior life): entry-time tombstone filters it too.
    twin = Commitment(
        owner_user_id=mock_user.id,
        title="Submit harborview grant report", status="suggested",
        due_at=datetime(2027, 1, 16),
        data={"due_date": "2027-01-16", "source": "local_protection",
              "provisional_card_id": str(card.id),
              "capture_id": str(capture.id),
              "capture_ids": [str(capture.id)], "hedged": True})
    session.add(twin)
    await session.commit()
    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=NOW)
    named = json.dumps({
        "open": brief.get("open_commitments"),
        "unaccepted": brief.get("unaccepted_due"),
        "highlights": brief.get("highlights"),
        "overflow": brief.get("overflow"),
    }).casefold()
    assert "harborview" not in named


@pytest.mark.asyncio
@pytest.mark.integration
async def test_invented_obligation_no_card_no_twin(session, mock_user):
    """FK x FH: invented title on a borrowed real quote mints
    no card (FK) and the cold sweep mints no twin naming it
    (FH) -- only the evidenced obligation is tracked."""
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=NOW - timedelta(days=1), timezone=ZONE,
        text_content="Reminder: Prepare union bargaining notes 1 "
                     "is due 2027-01-16")
    session.add(capture)
    await session.commit()
    claim = SimpleNamespace(
        id=uuid.uuid4(), conclusion_confidence=0.92,
        data={
            "statement": "Submit invented quarterly report",
            "quote": "Reminder: Prepare union bargaining notes 1 "
                     "is due 2027-01-16",
            "observed_at": (NOW - timedelta(days=1)).isoformat(),
            "capture_id": str(capture.id),
            "observation_kind": "obligation",
            "proposed_action": {
                "title": "Submit invented quarterly report",
                "intent": "obligation", "operation": "track",
                "due_expression": "2027-01-16",
            },
        })
    item = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim,
        capture_id=capture.id)
    await session.commit()
    assert item is None
    await local_protection_sweep(session, now=NOW)
    await session.commit()
    rows = await _rows(session, mock_user)
    assert not any("invented" in r.title.casefold()
                   or "quarterly" in r.title.casefold()
                   for r in rows), [r.title for r in rows]
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id))).scalars())
    assert not any("invented" in (c.title or "").casefold()
                   for c in cards)
    assert await _egress(session, mock_user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_claim_friction_held_pile_never_locally_minted_undo(
        session, mock_user):
    """FJ x FH: bare attribution_mine refuses and the pile
    stays held; the cold local sweep must not mint an owner
    twin out of the held pile either. Typed claim releases;
    undo re-holds and the sweep still mints nothing."""
    user_id, username = mock_user.id, mock_user.username
    user = SimpleNamespace(id=user_id)
    session.add(PlanningProfile(
        owner_user_id=user_id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    capture = Capture(
        user_id=user_id, kind="note", status="ready",
        captured_at=NOW - timedelta(days=1), timezone=ZONE,
        intent="Renew Robin Ashford dental hygienist licence",
        text_content="Hi Robin Ashford,\n\nReminder: Renew Robin "
                     "Ashford dental hygienist licence is due "
                     "2027-01-15.",
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Robin Ashford",
        evidence=["addressed to a named person"],
        reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(
        session, capture, username)
    await session.commit()
    cards = await ensure_attribution_review_cards(
        session, user_id)
    await session.commit()
    assert len(cards) == 1
    card = cards[0]
    card_id, held_title = card.id, held.title
    capture_id = capture.id
    # Hostile bare tap (harness shape: value={}) refuses.
    with pytest.raises(AttributionClaimConfirmationRequired):
        await decide_review_item(
            session, card, "attribution_mine", {})
    await session.rollback()
    card = await session.get(ReviewItem, card_id)
    assert card.status == "pending"
    # Cold sweep does not route around the held wall.
    await local_protection_sweep(session, now=NOW)
    await session.commit()
    rows = await _rows(session, user)
    assert [(r.title, r.status) for r in rows] == [
        (held_title, "suggested")]
    assert (rows[0].data or {}).get("quarantined") is True
    assert "Robin Ashford" not in [
        r["label"] for r in
        await load_owner_alias_records(session, user_id)]
    # Typed claim releases, undo re-holds; sweep still clean.
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": "Robin Ashford"})
    await session.commit()
    await decide_review_item(session, card, "attribution_undo")
    await session.commit()
    capture = await session.get(Capture, capture_id)
    assert capture_quarantined(capture)
    await local_protection_sweep(session, now=NOW)
    await session.commit()
    rows = await _rows(session, user)
    assert len(rows) == 1
    assert (rows[0].data or {}).get("quarantined") is True
    assert await _egress(session, user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_cleanliness_stale_zero_with_tombstone(
        session, mock_user):
    """FM x FI: cancelled/completed/closure-pending work is
    neither named nor counted in the compiled brief (stale=0
    non-vacuously: live work still names), and the tombstone
    subject does not resurrect through overflow."""
    await review_source_obligation_claim(
        session, owner=mock_user.id, claim=_closure_claim())
    await session.commit()
    for title, status in (
            ("Submit harborview grant report", "suggested"),
            ("Attend vendor webinar", "cancelled"),
            ("File expense receipts", "completed"),
            ("Submit overtime claim form 2", "planned")):
        session.add(Commitment(
            owner_user_id=mock_user.id, title=title, status=status,
            due_at=datetime(2027, 1, 14),
            data={"due_date": "2027-01-14"}))
    await session.commit()
    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=NOW)
    named = json.dumps({
        "open": brief.get("open_commitments"),
        "unaccepted": brief.get("unaccepted_due"),
        "highlights": brief.get("highlights"),
        "overflow": brief.get("overflow"),
        "summary": brief.get("summary"),
        "counts": brief.get("counts"),
    }).casefold()
    assert "harborview" not in named
    assert "vendor webinar" not in named
    assert "expense receipts" not in named
    # Non-vacuous: the live obligation still names.
    assert "overtime claim form 2" in named


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ignorer_convergence_keeper_clock_maintained(
        session, mock_user):
    """FL x FI: held-duplicate routine gets no second ask
    surface (FL) while the ratified keeper's evidence clock is
    maintained by refresh clips (FI) -- convergence never
    decays the keeper, silence ratifies nothing."""
    from app.models.inference import InferredStructure
    from app.services.ask_generation import generate_ask_candidates
    from app.services.inference import run_inference

    keeper = InferredStructure(
        owner_user_id=mock_user.id, kind="project",
        label="Robotics Build",
        derivation_key="model:robotics build",
        detector="model_layer", detector_version=1,
        state="ratified", label_source="user",
        existence_confidence=0.9,
        last_evidence_at=datetime(2027, 1, 14, 16, 0),
        pattern={"was_ratified": True,
                 "ratified_at": "2027-01-15T16:00:00"},
        created_at=datetime(2027, 1, 15, 16, 0),
        updated_at=datetime(2027, 1, 15, 16, 0))
    held = InferredStructure(
        owner_user_id=mock_user.id, kind="routine",
        label="Robotics Build · Weekdays 11:49-17:00",
        derivation_key=f"fl:{uuid.uuid4()}",
        detector="routine", state="proposed",
        existence_confidence=0.89, label_confidence=0.72,
        evidence_day_count=5, source_kinds=["calendar", "email"],
        pattern={"proposal_holds": ["duplicate_of_live_structure"],
                 "merge_candidate": {
                     "with_label": "Robotics Build",
                     "reason": "routine_contained_in_structure"}})
    session.add_all([keeper, held])
    for days in (60, 75, 88):
        when = datetime(2027, 1, 4, 16, 0) + timedelta(days=days)
        session.add(Capture(
            user_id=mock_user.id, kind="note", status="ready",
            captured_at=when, intent="Robotics Build update",
            text_content=(
                "From: Sam <sam@example.org>\n"
                "Subject: Robotics Build update\n\n"
                f"Saturday robotics build session on "
                f"{when.date().isoformat()} at Westbrook. "
                "Sam Okafor and you are on the build team for "
                "the robotics build. - Sam Okafor"),
            context_hints={"source_app": "Mail"}))
    await session.commit()
    candidates, abstained = await generate_ask_candidates(
        session, mock_user.id, now=datetime(2027, 4, 2, 16, 0))
    assert str(held.id) not in {c.subject_id for c in candidates}
    assert abstained.get("structure_duplicate_of_live") == 1
    await run_inference(
        session, owner_user_id=mock_user.id,
        reference_time=datetime(2027, 4, 4, 16, 0), labeller=False)
    await session.commit()
    await session.refresh(keeper)
    await session.refresh(held)
    assert keeper.state == "ratified"
    assert keeper.last_evidence_at >= datetime(2027, 4, 1)
    # Convergence decided nothing about the held twin.
    assert held.state == "proposed"
