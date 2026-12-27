"""Integration-31 cross-walls: EP x EQ x ER seams.

EP (tier-B deterministic push-admission floor), EQ (leftover
claim_confirmation retire + wrapper unwrap) and ER (attribution
card evidence-first, not_mine prominent) merged from the same
base; these pin the seams no single lane owned:

1. EP admission must not resurrect an EQ-retired duplicate:
   after EO suppression retires the leftover claim card, a
   tier-B/push=false nightly verdict admits exactly the one
   surviving commitment (lead+main) -- no second row, no
   revived card, no duplicate pushes.
2. EQ convergence must not drop the EP-admitted copy: accepting
   a wrapper claim that unwraps onto the dated twin leaves one
   planned row, and tier B/push=false still pushes it.
3. ER held pile x EP floor: a held Robin item tiered B is never
   push-admitted and never enters the brief as the owner's --
   before or after the prominent attribution_not_mine choice.
   (Owner-tier hedged held naming is DH's separate door; grant
   brief stays count-only, no title.)

Push budget unchanged: proactive_daily_cap default stays 1.
Synthetic only.
"""

import json
import uuid
from datetime import date, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.api.attention import AttentionPolicyBody
from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.commitments import ensure_due_reminder
from app.services.inbox import decide_review_item, review_source_obligation_claim
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    ensure_attribution_review_cards,
    quarantine_proposal,
    track_owner_obligation,
)
from app.services.stakes_gate import FakeStakesClient, run_nightly_stakes

NOW = datetime(2027, 1, 20, 15, 0)
DUE = date(2027, 1, 26)  # after NOW; EQ shape


async def _claim(session, user, *, title, wrapper_value=False):
    quote = f"Reminder: {title} is due {DUE.isoformat()}"
    cap = Capture(user_id=user.id, kind="note", status="ready",
                  captured_at=NOW, text_content=quote, timezone="UTC")
    session.add(cap)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="review",
        conclusion_confidence=0.7, interpretation_confidence=0.9,
        value={"title": quote if wrapper_value else title},
        data={"statement": quote, "quote": quote, "grounding_exact": True,
              "observed_at": NOW.isoformat(), "timezone": "UTC",
              "capture_id": str(cap.id), "observation_kind": "commitment",
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track", "due_expression": DUE.isoformat(),
                  "deadline_quote": quote}})
    session.add(claim)
    await session.commit()
    return claim


async def _claim_card(session, user, claim, title):
    item = ReviewItem(
        user_id=user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=claim.id,
        title=f"Confirm this task: Reminder: {title} is due {DUE.isoformat()}",
        payload={"claim_id": str(claim.id), "conflicting_claim_ids": []},
        consequential=True, confidence=0.7)
    session.add(item)
    await session.commit()
    return item


async def _commitments(session):
    return list((await session.execute(select(Commitment))).scalars())


async def _pending_kinds(session, commitment_id):
    notes = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitment_id,
        Notification.status == "pending"))).scalars())
    return sorted(
        (n.payload or {}).get("push_metadata", {}).get("push_kind")
        for n in notes)


async def _nightly_b_no_push(session, user, row):
    fake = FakeStakesClient(json.dumps({"stakes": {
        str(row.id): {"tier": "B", "push": False}}}))
    await run_nightly_stakes(session, user.id, fake)
    await session.commit()


def test_push_budget_default_unchanged():
    # EP widens admission (tier B floor), never the budget.
    assert AttentionPolicyBody(level="digest").proactive_daily_cap == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ep_floor_admits_survivor_not_eq_retired_duplicate(
        session: AsyncSession, mock_user: User):
    title = "Finish Calculus problem set 1"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title))
    await session.commit()
    repeat = await _claim(session, mock_user, title=title,
                          wrapper_value=True)
    leftover = await _claim_card(session, mock_user, repeat, title)
    owner = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=repeat)
    await session.commit()
    assert owner is not None and owner.id == first.id
    await session.refresh(leftover)
    assert leftover.status == "dismissed"
    rows = await _commitments(session)
    assert len(rows) == 1

    # Tier B/push=false: EP floor admits the survivor lead+main;
    # the retired duplicate door stays retired (no twin row, no
    # revived card, pushes only for the one commitment).
    await _nightly_b_no_push(session, mock_user, rows[0])
    assert await _pending_kinds(session, rows[0].id) == ["lead", "main"]
    assert len(await _commitments(session)) == 1
    await session.refresh(leftover)
    assert leftover.status == "dismissed"
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.status == "pending"))).scalars())
    assert pending == []
    notes = list((await session.execute(select(Notification).where(
        Notification.status == "pending"))).scalars())
    assert {n.commitment_id for n in notes} == {rows[0].id}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_eq_wrapper_convergence_keeps_ep_admitted_copy(
        session: AsyncSession, mock_user: User):
    title = "Pay daycare invoice 1"
    row = Commitment(
        owner_user_id=mock_user.id, title=title, status="planned",
        data={"due_date": DUE.isoformat(),
              "due_local_date": DUE.isoformat(),
              "deadline_timezone": "UTC", "date_status": "resolved",
              "source": "confirmed_source",
              "corroboration_tracked": True,
              "reminder_default": "standard"})
    session.add(row)
    await session.commit()
    claim = await _claim(session, mock_user, title=title,
                         wrapper_value=True)
    card = await _claim_card(session, mock_user, claim, title)
    await decide_review_item(session, card, "accept")
    await session.commit()
    rows = await _commitments(session)
    assert len(rows) == 1 and rows[0].id == row.id

    # The single surviving copy is still EP-admitted at tier B.
    assert await ensure_due_reminder(session, rows[0]) is not None
    await session.commit()
    await _nightly_b_no_push(session, mock_user, rows[0])
    assert await _pending_kinds(session, row.id) == ["lead", "main"]
    assert len(await _commitments(session)) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_er_held_robin_never_enters_brief_or_push_admission(
        session: AsyncSession, mock_user: User):
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        quiet_hours={}))
    title = "Renew Robin Ashford dental hygienist licence"
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 6, 15, 0),
        timezone="America/Vancouver", intent=title,
        text_content=f"Hi Robin Ashford,\n\nReminder: {title} is due "
                     "2027-01-15.",
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Robin Ashford",
        evidence=["addressed to a named person"], reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(
        session, capture, mock_user.username)
    await session.commit()
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    card = cards[0]
    assert card.choices[0]["id"] == "attribution_not_mine"

    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace",
        token_prefix="llg_i31", token_hash=uuid.uuid4().hex,
        scope_all_areas=True, capabilities=["read"])
    session.add(grant)
    await session.commit()

    async def assert_held_out():
        # EP floor is admission for planned owner work only: a
        # tier-B verdict on the held row creates no reminder.
        assert await ensure_due_reminder(session, held) is None
        await _nightly_b_no_push(session, mock_user, held)
        assert await _pending_kinds(session, held.id) == []
        brief = await compile_context_brief(
            session, grant, max_chars=6000,
            now=datetime(2027, 1, 6, 15, 0))
        assert title not in json.dumps(brief)
        named = {e.get("title") for e in brief.get(
            "open_commitments", [])}
        assert title not in named
        await session.refresh(held)
        assert held.status == "suggested"
        assert (held.data or {}).get("quarantined") is True

    await assert_held_out()
    # Prominent not-mine choice: still held, still out.
    await decide_review_item(session, card, "attribution_not_mine")
    await session.commit()
    await assert_held_out()
