"""Megaloop EM: shared attribution leak (smoke c29 arms seed7).

Quarantine cards existed and the typical actor accepted through
them: the attribution pile card spoke generic accept/reject/
dismiss, so accept-all released Robin Ashford's pile, learned her
name as the owner's alias, promoted/briefed/pushed both Robin
commitments, and ratified the Robin person structure (leak
13/16). EM: attribution is an explicit distinct choice
(attribution_mine / attribution_not_mine / attribution_later),
default held; other-person structures/commitments cannot ratify
or commit via generic accept on any door (single, bulk,
corroboration, model card, structure API); bulk accept excludes
quarantined work; brief/push walls hold until owner attribution.
Synthetic only.
"""

import uuid
from datetime import date, datetime

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.inference import InferredStructure
from app.models.planning import PlanningProfile
from app.services.commitments import ensure_due_reminder
from app.services.inbox import (
    bulk_accept_confident,
    decide_review_item,
    obligation_previews,
    review_source_obligation_claim,
)
from app.services.inference import decide_structure
from app.services.shared_device import (
    ATTRIBUTION_CHOICES,
    commitment_link_quarantined,
    ensure_attribution_review_cards,
    load_owner_labels,
    quarantine_proposal,
    track_owner_obligation,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)


async def _pile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE,
        intent="Renew Robin Ashford dental hygienist licence",
        text_content="Hi Robin Ashford,\n\nReminder: Renew Robin "
                     "Ashford dental hygienist licence is due "
                     "2027-01-15.",
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Robin Ashford",
        evidence=["addressed to a named person"], reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(session, capture, user.username)
    await session.commit()
    cards = await ensure_attribution_review_cards(session, user.id)
    await session.commit()
    assert len(cards) == 1
    return capture, held, cards[0]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_generic_accept_cannot_release_attribution_pile(
        session, mock_user):
    _capture, held, card = await _pile(session, mock_user)
    user_id = mock_user.id
    assert [c["id"] for c in card.choices] == [
        c["id"] for c in ATTRIBUTION_CHOICES]
    assert (card.payload or {}).get("requires_explicit_attribution")
    assert (card.payload or {}).get("default_held") is True
    card_id, held_id = card.id, held.id
    for generic in ("accept", "reject", "dismiss", "yes", "confirm"):
        card = await session.get(ReviewItem, card_id)
        with pytest.raises(ValueError, match="explicit choice"):
            await decide_review_item(session, card, generic)
        await session.rollback()
        card = await session.get(ReviewItem, card_id)
        assert card.status == "pending"  # default held
    held = await session.get(Commitment, held_id)
    assert held.status == "suggested"
    assert (held.data or {}).get("quarantined") is True
    assert "Robin Ashford" not in await load_owner_labels(
        session, mock_user)
    # Bulk accept excludes the attribution card outright.
    result = await bulk_accept_confident(
        session, user_id=user_id, item_ids=[card_id])
    assert result["accepted"] == []
    assert result["skipped"][0]["reasons"] == [
        "attribution_quarantined"]
    card = await session.get(ReviewItem, card_id)
    assert card.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_other_person_obligation_and_structure_walls(
        session, mock_user):
    capture, held, card = await _pile(session, mock_user)
    user_id = mock_user.id
    held_title = held.title
    capture_id, card_id, held_id = capture.id, card.id, held.id
    # Plain-twin source obligation naming Robin (c29 corroboration
    # row shape): generic accept, preview and bulk all wall it.
    due = date(2027, 1, 20)
    title = "Pay Robin Ashford car insurance premium"
    quote = f"Reminder: {title} is due {due.isoformat()}"
    owner_capture = Capture(
        user_id=user_id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE, intent=title,
        text_content=quote,
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(owner_capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user_id, kind="commitment",
        predicate="obligation", extractor="test",
        extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex,
        reconciliation_status="accepted",
        conclusion_confidence=0.9, interpretation_confidence=0.9,
        data={"statement": quote, "quote": quote,
              "grounding_exact": True,
              "observed_at": BASE.isoformat(), "timezone": ZONE,
              "capture_id": str(owner_capture.id),
              "observation_kind": "commitment",
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track",
                  "due_expression": due.isoformat(),
                  "deadline_quote": quote}})
    session.add(claim)
    await session.commit()
    item = await review_source_obligation_claim(
        session, owner=user_id, claim=claim)
    await session.commit()
    assert item is not None and item.status == "pending"
    preview = (await obligation_previews(session, [item]))[item.id]
    assert "attribution_quarantined" in preview["blockers"]
    item_id = item.id
    with pytest.raises(ValueError, match="Held for attribution"):
        await decide_review_item(session, item, "accept")
    await session.rollback()
    result = await bulk_accept_confident(
        session, user_id=user_id, item_ids=[item_id])
    assert result["accepted"] == []
    assert "attribution_quarantined" in result["skipped"][0]["reasons"]
    rows = list((await session.execute(select(Commitment))).scalars())
    assert [r.title for r in rows] == [held_title]  # nothing committed

    # Person structure naming Robin cannot ratify via choose/accept.
    structure = InferredStructure(
        owner_user_id=user_id, kind="person",
        label="Robin Ashford", state="proposed",
        derivation_key="em-test-robin", detector="test",
        detector_version=1)
    session.add(structure)
    await session.commit()
    structure_id = structure.id
    with pytest.raises(ValueError, match="Held for attribution"):
        await decide_structure(
            session, owner_user_id=user_id,
            structure_id=structure_id, decision="choose:person")
    await session.rollback()
    structure = await session.get(InferredStructure, structure_id)
    assert structure.state == "proposed"
    # Model-layer card accept is walled too (source_refs into the
    # quarantined capture, label not naming Robin).
    model_card = ReviewItem(
        user_id=user_id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Sunrise Yoga Studio 06:00 before work",
        payload={"label": "Sunrise Yoga Studio 06:00 before work",
                 "structure_kind": "routine",
                 "source_refs": [f"capture:{capture_id}"]},
        choices=[{"id": "accept"}, {"id": "reject"},
                 {"id": "defer"}])
    session.add(model_card)
    await session.commit()
    with pytest.raises(ValueError, match="Held for attribution"):
        await decide_review_item(session, model_card, "accept")
    await session.rollback()

    # Brief/push wall for a plain planned twin naming Robin.
    twin = Commitment(
        owner_user_id=user_id, title=title, status="planned",
        due_at=datetime(2027, 1, 20, 23, 59),
        data={"due_date": due.isoformat(),
              "deadline_timezone": ZONE,
              "corroboration_tracked": True})
    session.add(twin)
    await session.commit()
    assert await commitment_link_quarantined(
        session, user_id, twin.data, twin.mapping_key,
        title=twin.title)
    assert await ensure_due_reminder(session, twin) is None
    await session.commit()
    notices = list((await session.execute(
        select(Notification))).scalars())
    assert not [n for n in notices
                if n.status == "pending" and title in (n.title or "")]

    # The explicit attribution choice is the release door. FJ: a
    # pile naming someone other than the account name also needs
    # type-the-name confirmation (one tap no longer releases it).
    card = await session.get(ReviewItem, card_id)
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": "Robin Ashford"})
    await session.commit()
    held = await session.get(Commitment, held_id)
    assert held.status == "planned"
    assert not (held.data or {}).get("quarantined")
    # Walls lift only now: structure may ratify.
    await decide_structure(
        session, owner_user_id=user_id,
        structure_id=structure_id, decision="choose:person")
    await session.commit()
    structure = await session.get(InferredStructure, structure_id)
    assert structure.state == "ratified"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attribution_not_mine_and_later_keep_held(
        session, mock_user):
    _capture, held, card = await _pile(session, mock_user)
    await decide_review_item(session, card, "attribution_later")
    await session.commit()
    await session.refresh(held)
    assert held.status == "suggested"
    assert (held.data or {}).get("quarantined") is True
    assert "Robin Ashford" not in await load_owner_labels(
        session, mock_user)
