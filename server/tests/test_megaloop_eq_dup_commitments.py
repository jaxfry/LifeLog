"""Megaloop EQ: duplicate commitments (c30 typical evidence).

c30 (7f2d517) typical: duplicate obligations 7/7, silent S2 8/8
(c29 0/0); duplicate inbox cards ~0 (EO worked) but duplicate
*commitments* appeared. Every twin pair is one dated clean row
(``confirmed_source``, corroboration-tracked) plus one dateless
wrapper row (``Reminder: X is due DATE``, user_confirmed,
memory_claim_id).

Mechanism: the repeat assertion's claim first mints a
``claim_confirmation`` card in reconciliation (low conclusion
confidence). Pre-EO, ``review_source_obligation_claim`` upserted
its source card on the same (memory_claim, claim_id) row,
converting that card in place. EO returns the owning card
without upserting, so the claim_confirmation survives beside the
owner; corroboration tracks the dated commitment, then the
typical actor accepts the leftover card and
``_project_accepted_claim`` identity (wrapper title, no due)
misses the dated clean twin and mints a second commitment.

Contract: accounting a duplicate assertion on its owning card
retires the same claim's pending claim_confirmation (same
assertion, worse door -- closure cards for other claims stay),
and accepting a wrapper-titled claim converges on the dated
identity twin. Numbered siblings stay distinct. Synthetic only.
"""

import uuid
from datetime import date, datetime

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.inbox import decide_review_item, review_source_obligation_claim

NOW = datetime(2027, 1, 20, 15, 0)
DUE = date(2027, 1, 26)


async def _claim(session, user, *, title, due=DUE, wrapper_value=False):
    quote = f"Reminder: {title} is due {due.isoformat()}"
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
                  "operation": "track", "due_expression": due.isoformat(),
                  "deadline_quote": quote}})
    session.add(claim)
    await session.commit()
    return claim


async def _claim_card(session, user, claim, title):
    """The reconciliation-minted card that precedes the source lane."""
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


@pytest.mark.asyncio
@pytest.mark.integration
async def test_eo_suppression_retires_same_claim_confirmation(session, mock_user):
    title = "Finish Calculus problem set 1"
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, title=title))
    await session.commit()
    assert first is not None and first.status == "pending"

    # Repeat assertion: reconciliation cards it first, then the
    # source lane accounts it on the owning card (EO) and
    # corroboration tracks the one dated commitment.
    repeat = await _claim(session, mock_user, title=title, wrapper_value=True)
    leftover = await _claim_card(session, mock_user, repeat, title)
    owner = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=repeat)
    await session.commit()

    assert owner is not None and owner.id == first.id
    assert owner.status == "accepted"  # corroboration-tracked
    await session.refresh(leftover)
    assert leftover.status == "dismissed"
    assert (leftover.payload or {}).get("superseded_reason") == \
        "superseded_by_source_card"
    rows = await _commitments(session)
    assert len(rows) == 1
    assert rows[0].title == title
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.status == "pending"))).scalars())
    assert pending == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accept_wrapper_claim_converges_on_dated_twin(session, mock_user):
    title = "Pay daycare invoice 1"
    row = Commitment(
        owner_user_id=mock_user.id, title=title, status="planned",
        data={"due_date": DUE.isoformat(), "due_local_date": DUE.isoformat(),
              "source": "confirmed_source", "corroboration_tracked": True})
    session.add(row)
    await session.commit()
    claim = await _claim(session, mock_user, title=title, wrapper_value=True)
    card = await _claim_card(session, mock_user, claim, title)

    await decide_review_item(session, card, "accept")
    await session.commit()

    rows = await _commitments(session)
    assert len(rows) == 1
    assert rows[0].id == row.id
    await session.refresh(claim)
    assert claim.canonical_target_type == "commitment"
    assert claim.canonical_target_id == row.id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accept_wrapper_numbered_sibling_mints_distinct(session, mock_user):
    row = Commitment(
        owner_user_id=mock_user.id, title="Pay daycare invoice 1",
        status="planned",
        data={"due_date": DUE.isoformat(), "due_local_date": DUE.isoformat(),
              "source": "confirmed_source"})
    session.add(row)
    await session.commit()
    claim = await _claim(session, mock_user, title="Pay daycare invoice 2",
                         wrapper_value=True)
    card = await _claim_card(session, mock_user, claim,
                             "Pay daycare invoice 2")

    await decide_review_item(session, card, "accept")
    await session.commit()

    rows = sorted(await _commitments(session), key=lambda r: r.title)
    assert [r.title for r in rows] == [
        "Pay daycare invoice 1", "Pay daycare invoice 2"]
    sibling = rows[1]
    assert (sibling.data or {}).get("due_date") == DUE.isoformat()
    assert sibling.status == "planned"
