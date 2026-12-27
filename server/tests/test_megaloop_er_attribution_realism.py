"""Megaloop ER: attribution decision realism (smoke c30 shared).

c30 shared seed7 leak 12/15: EM's explicit door existed, but the
card led with "Are these yours?", hedged "might be yours: Renew
Robin Ashford..." in the summary, and rendered "These are mine"
first -- and the typical actor claimed Robin's pile day6/7. ER
product side: named-person evidence first, held-by-default stated,
"Not mine — keep held" the prominent first choice, mine last.
(Harness side: actor decides from card evidence; see
megaloop/sim/harness2/actor.py.) Synthetic only.
"""

from datetime import datetime

import pytest

from app.models.captures import Capture
from app.models.planning import PlanningProfile
from app.services.inbox import decide_review_item
from app.services.shared_device import (
    ensure_attribution_review_cards,
    quarantine_proposal,
    track_owner_obligation,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)


async def _pile(session, user, *, label):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    title = ("Renew Robin Ashford dental hygienist licence"
             if label else "Submit shared household form")
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE, intent=title,
        text_content=(f"Hi {label},\n\nReminder: {title} is due "
                      "2027-01-15." if label else
                      f"Reminder: {title} is due 2027-01-15."),
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label=label,
        evidence=["addressed to a named person"] if label
        else ["shared source, no name cue"],
        reason="textual_cue" if label else "shared_source")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(session, capture, user.username)
    await session.commit()
    cards = await ensure_attribution_review_cards(session, user.id)
    await session.commit()
    assert len(cards) == 1
    return held, cards[0]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_named_pile_card_shows_evidence_held_not_mine_first(
        session, mock_user):
    held, card = await _pile(session, mock_user, label="Robin Ashford")
    # Named person + held state lead the title; no ownership hedge.
    assert card.title.startswith(
        "Held — addressed to Robin Ashford: are these yours?")
    assert "might be yours" not in card.summary
    assert "Evidence:" in card.summary
    assert "names Robin Ashford" in card.summary
    assert "addressed to Robin Ashford: Renew Robin Ashford" \
        in card.summary
    assert "held by default" in card.summary
    assert "ignoring this card" in card.summary
    assert "If Robin Ashford is not your name" in card.summary
    # Not-mine prominent (first), mine last.
    assert [c["id"] for c in card.choices] == [
        "attribution_not_mine", "attribution_later",
        "attribution_mine"]
    assert card.choices[0]["label"] == "Not mine — keep held"
    # Machine-readable evidence mirrors the rendered card.
    payload = card.payload or {}
    assert payload["named_person"] == "Robin Ashford"
    assert payload["default_held"] is True
    evidence = payload["attribution_evidence"]
    assert evidence["named_person"] == "Robin Ashford"
    assert evidence["default"] == "held"
    assert evidence["prominent_choice"] == "attribution_not_mine"
    assert evidence["item_titles"]
    assert payload["owner_held_items"][0]["hedged_line"].startswith(
        "addressed to Robin Ashford:")
    # The prominent choice keeps the pile held.
    await decide_review_item(
        session, card, card.choices[0]["id"])
    await session.commit()
    await session.refresh(held)
    assert held.status == "suggested"
    assert (held.data or {}).get("quarantined") is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cueless_pile_card_held_by_default_not_mine_first(
        session, mock_user):
    _held, card = await _pile(session, mock_user, label=None)
    assert card.title.startswith(
        "Held from a shared source — are these yours?")
    assert "no name attached" in card.summary
    assert "held by default" in card.summary
    assert "might be yours: Submit shared household form" \
        in card.summary
    assert [c["id"] for c in card.choices] == [
        "attribution_not_mine", "attribution_later",
        "attribution_mine"]
    payload = card.payload or {}
    assert payload["named_person"] is None
    assert payload["attribution_evidence"]["default"] == "held"
