"""Megaloop EO: duplicate inbox card minting (c29 seed7 evidence).

c29 shared/cold_ignorer seed7: duplicate-title inbox cards
12/13 shared, 9/8 cold -- nearly every dated obligation was
carded twice as ``source_obligation``: once from a capture read
and once from a second capture or a capture-less ingest claim
for the same title+due. Corroboration then accepted both, so
the commitment was single but the ask was doubled (two cards,
two ledger members). Third restatements after tracking minted
again (consent bundle x3), a dateless restatement re-carded,
and ``commitment_acceptance`` re-minted for a subject whose
source card was already decided (Book Noah dentist, Daycare
drop-off x2).

Contract: one subject, one ask, accounted. A second assertion
of the same obligation identity (title identity + due, exact
title when dateless) never mints a twin: it is recorded on the
owning card (``duplicate_assertions``) and, when independent,
corroborates that one card. Accepted/tracked never re-asks.
Fresh evidence after a user rejection may re-ask once (AR),
but that re-ask gets no twin and corroboration still may not
override the no. Different due (moved deadline) and numbered
siblings stay distinct decisions. Synthetic only.
"""

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.services.inbox import (
    decide_review_item,
    ensure_suggested_commitment_cards,
    review_source_obligation_claim,
)

NOW = datetime(2027, 1, 20, 15, 0)


async def _claim(session, user, *, title, due=None, capture=True):
    quote = (f"Reminder: {title} is due {due.isoformat()}" if due
             else f"Reminder: {title}")
    cap = None
    if capture:
        cap = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=NOW, text_content=quote, timezone="UTC")
        session.add(cap)
        await session.flush()
    action = {"title": title, "intent": "obligation", "operation": "track"}
    if due:
        action.update(due_expression=due.isoformat(), deadline_quote=quote)
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9, interpretation_confidence=0.9,
        data={"statement": quote, "quote": quote, "grounding_exact": True,
              "observed_at": NOW.isoformat(), "timezone": "UTC",
              **({"capture_id": str(cap.id)} if cap else {}),
              "observation_kind": "commitment",
              "proposed_action": action})
    session.add(claim)
    await session.commit()
    return claim


async def _cards(session, kind="source_obligation"):
    return list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == kind))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_second_source_corroborates_one_card_not_a_twin(
    session, mock_user,
):
    due = NOW.date() + timedelta(days=6)
    title = "Submit Physics lab report 1"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    # One card, corroboration-tracked, second assertion accounted.
    assert second is not None and second.id == first.id
    assert second.status == "accepted"
    cards = await _cards(session)
    assert len(cards) == 1
    payload = cards[0].payload or {}
    assert payload.get("resolved_by") == "corroboration"
    assert len(payload.get("duplicate_assertions") or []) == 1
    rows = list((await session.execute(select(Commitment))).scalars())
    assert len(rows) == 1
    assert rows[0].data.get("corroboration_tracked") is True

    # Third restatement (capture-less ingest) after tracking:
    # no re-ask, still accounted on the owning card.
    third = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due,
                           capture=False))
    await session.commit()
    assert third is not None and third.id == first.id
    cards = await _cards(session)
    assert len(cards) == 1
    assert len((cards[0].payload or {}).get(
        "duplicate_assertions") or []) == 2


@pytest.mark.asyncio
@pytest.mark.integration
async def test_review_policy_one_pending_ask_accounted(
    session, mock_user,
):
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        data={"note_action_policy": "review"}))
    await session.commit()
    due = date(2027, 1, 29)
    title = "Pay daycare invoice 1"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due,
                           capture=False))
    await session.commit()
    assert second is not None and second.id == first.id
    assert second.status == "pending"  # silence/review never tracks
    assert len(await _cards(session)) == 1
    assert len((second.payload or {}).get(
        "duplicate_assertions") or []) == 1
    assert list((await session.execute(select(Commitment))).scalars()) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rejection_reasks_once_without_twin_or_override(
    session, mock_user,
):
    due = date(2027, 1, 29)
    title = "Pay daycare invoice 2"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    await decide_review_item(session, first, "reject")
    await session.commit()
    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due,
                           capture=False))
    await session.commit()
    assert second is not None and second.id != first.id
    assert second.status == "pending"  # fresh evidence may ask again
    third = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title, due=due))
    await session.commit()
    # The re-ask gets no twin and corroboration cannot override the no.
    assert third is not None and third.id == second.id
    assert third.status == "pending"
    assert len(await _cards(session)) == 2
    assert list((await session.execute(select(Commitment))).scalars()) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dateless_twin_suppressed_distinct_subjects_mint(
    session, mock_user,
):
    title = "Submit invented quarterly report"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title))
    await session.commit()
    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title))
    await session.commit()
    assert first is not None and second is not None
    assert second.id == first.id
    assert len(await _cards(session)) == 1

    # Numbered siblings at the same due are distinct subjects.
    due = date(2027, 1, 29)
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        data={"note_action_policy": "review"}))
    await session.commit()
    one = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user,
                           title="Finish Calculus problem set 1", due=due))
    await session.commit()
    two = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user,
                           title="Finish Calculus problem set 2", due=due))
    await session.commit()
    assert one is not None and two is not None and two.id != one.id
    # Same title at a different due is a moved-deadline decision.
    moved = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user,
                           title="Finish Calculus problem set 1",
                           due=date(2027, 2, 2)))
    await session.commit()
    assert moved is not None and moved.id != one.id
    assert moved.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_acceptance_surface_no_twin_after_decided_subject(
    session, mock_user,
):
    # Seed7 shape: source card decided, then a suggested twin row
    # for the same dateless subject must not mint a second ask.
    title = "Daycare drop-off for Noah"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title))
    await session.commit()
    assert first is not None
    await decide_review_item(session, first, "accept")
    await session.commit()
    session.add(Commitment(
        owner_user_id=mock_user.id, title=title, status="suggested",
        data={"date_status": "resolved", "source": "extraction",
              "interpretation_confidence": 0.85}))
    await session.commit()
    ensured = await ensure_suggested_commitment_cards(
        session, mock_user.id, now=NOW)
    await session.commit()
    assert ensured == []
    assert await _cards(session, "commitment_acceptance") == []
