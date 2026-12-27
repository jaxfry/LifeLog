"""Megaloop EX: duplicate obligation p2 regression (c32 evidence).

c32 typical p2: duplicate obligations 0/1 (c31 0/0), silent S2
duplicate + cancelled_still_open. The tracked dated row "Attend
cancelled vendor webinar" (planned, due 2027-01-15) gained a
second planned twin "cancelled and no longer required: Attend
cancelled vendor webinar." minted when the actor accepted a
leftover claim_confirmation card for a *different* claim than
the one that minted the deliberate cancellation card. EQ's
unwrap only knew the "Reminder: X is due DATE" wrapper, and
EQ's retirement is keyed by the same claim id, so the
cancellation-shaped twin card survived beside the closure card
and its accept minted planned duplicate work.

Contract: surfacing the closure card retires the pending
claim_confirmation twin naming the same closure (one decision,
the deliberate door); accepting a closure-wrapped claim
converges on the single existing planned copy (never mints,
never promotes a suggested twin -- the closure card decides
state), and with no twin mints nothing. EP push admission
still admits exactly the single survivor. Synthetic only.
"""

import uuid
from datetime import date, datetime, time

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.inbox import decide_review_item, review_source_obligation_claim
from app.services.stakes_gate import PushCandidate, plan_pushes

NOW = datetime(2027, 1, 13, 17, 30)
TITLE = "Attend cancelled vendor webinar"
WRAPPER = f"cancelled and no longer required: {TITLE}."
DUE = date(2027, 1, 15)


async def _planned_twin(session, user):
    row = Commitment(
        owner_user_id=user.id, title=TITLE, status="planned",
        data={"due_date": DUE.isoformat(), "due_local_date": DUE.isoformat(),
              "source": "confirmed_source", "corroboration_tracked": True})
    session.add(row)
    await session.commit()
    return row


async def _wrapper_claim(session, user):
    """The c32 leftover: commitment claim whose value title is the
    cancellation sentence itself (dateless, no proposed action)."""
    cap = Capture(user_id=user.id, kind="note", status="ready",
                  captured_at=NOW, text_content=WRAPPER, timezone="UTC")
    session.add(cap)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="review",
        conclusion_confidence=0.7636, interpretation_confidence=0.9,
        value={"title": WRAPPER},
        data={"statement": WRAPPER, "quote": WRAPPER,
              "grounding_exact": True, "observed_at": NOW.isoformat(),
              "timezone": "UTC", "capture_id": str(cap.id),
              "observation_kind": "commitment"})
    session.add(claim)
    await session.commit()
    return claim


async def _claim_card(session, user, claim):
    item = ReviewItem(
        user_id=user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=claim.id,
        title=f"Confirm this task: {WRAPPER}",
        payload={"claim_id": str(claim.id), "conflicting_claim_ids": []},
        consequential=True, confidence=0.7636)
    session.add(item)
    await session.commit()
    return item


async def _closure_claim(session, user):
    """The separate claim that mints the deliberate closure card."""
    cap = Capture(user_id=user.id, kind="note", status="ready",
                  captured_at=NOW, text_content=WRAPPER, timezone="UTC")
    session.add(cap)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9,
        data={"statement": WRAPPER, "quote": WRAPPER,
              "grounding_exact": True, "observed_at": NOW.isoformat(),
              "timezone": "UTC", "capture_id": str(cap.id),
              "observation_kind": "statement", "proposed_action": None})
    session.add(claim)
    await session.commit()
    return claim


async def _rows(session):
    return list((await session.execute(select(Commitment))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_card_retires_claim_twin_single_planned(session, mock_user):
    row = await _planned_twin(session, mock_user)
    leftover = await _claim_card(
        session, mock_user, await _wrapper_claim(session, mock_user))

    closure = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _closure_claim(session, mock_user))
    await session.commit()

    assert closure is not None
    assert (closure.payload or {})["cancellation"]["commitment_id"] == str(row.id)
    await session.refresh(leftover)
    assert leftover.status == "dismissed"
    assert (leftover.payload or {}).get("superseded_reason") == \
        "superseded_by_closure_card"
    rows = await _rows(session)
    assert [r.id for r in rows] == [row.id]
    assert rows[0].status == "planned"
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.status == "pending"))).scalars())
    assert [p.id for p in pending] == [closure.id]

    # The deliberate door still decides state: accept cancels the
    # one copy, leaving no planned duplicate behind.
    await decide_review_item(session, closure, "accept")
    await session.commit()
    rows = await _rows(session)
    assert len(rows) == 1
    assert rows[0].status == "cancelled"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accept_closure_wrapper_converges_single_planned(session, mock_user):
    row = await _planned_twin(session, mock_user)
    claim = await _wrapper_claim(session, mock_user)
    card = await _claim_card(session, mock_user, claim)

    await decide_review_item(session, card, "accept")
    await session.commit()

    rows = await _rows(session)
    assert [r.id for r in rows] == [row.id]  # single planned copy
    assert rows[0].status == "planned"
    await session.refresh(claim)
    assert claim.canonical_target_type == "commitment"
    assert claim.canonical_target_id == row.id

    # EP admission: exactly the single survivor is admitted
    # (tier-B floor), no twin candidate exists to double-push.
    plan = plan_pushes(
        [PushCandidate(str(r.id), r.title, DUE, tier="B", push=False)
         for r in rows if r.status == "planned"],
        wake=time(7, 0), daily_cap=10)
    assert {(p["id"], p["kind"]) for p in plan.plans} == {
        (str(row.id), "lead"), (str(row.id), "main")}
    assert plan.no_push == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accept_closure_wrapper_without_twin_mints_nothing(session, mock_user):
    claim = await _wrapper_claim(session, mock_user)
    card = await _claim_card(session, mock_user, claim)

    await decide_review_item(session, card, "accept")
    await session.commit()

    # Cancelled work we never tracked is not new planned work.
    assert await _rows(session) == []
