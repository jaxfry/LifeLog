"""Megaloop FJ: attribution claim friction + undo (c33 segment B,
R13 objection 1).

Hostile/rubberstamp shared arms leaked 13/14 + 17/17: one
unconditional attribution_mine tap released Robin's pile, learned
her name as the owner's alias, and absorbed same-name captures,
with no step-up and no undo. FJ: claiming a pile naming someone
other than the account name / a confirmed alias requires
type-the-name or a consequence acknowledgement, alias learning is
scoped to the recorded decision (and withholdable), every
decision is audit-ledgered, and undo restores quarantine + removes
the alias. Named-self and cue-less piles keep the one-tap path.
Synthetic only.
"""

from datetime import datetime

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.inbox import decide_review_item
from app.services.shared_device import (
    AttributionClaimConfirmationRequired,
    batch_correct,
    capture_quarantined,
    claim_confirmation_kind,
    ensure_attribution_review_cards,
    load_attribution_decisions,
    load_owner_alias_records,
    quarantine_proposal,
    track_owner_obligation,
    undo_attribution_decision,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)


async def _capture(session, user, *, greeting, title, due="2027-01-15"):
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE, intent=title,
        text_content=f"Hi {greeting},\n\nReminder: {title} is due {due}.",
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


async def _robin_pile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    capture, held = await _capture(
        session, user, greeting="Robin Ashford",
        title="Renew Robin Ashford dental hygienist licence")
    cards = await ensure_attribution_review_cards(session, user.id)
    await session.commit()
    assert len(cards) == 1
    # A second same-name capture arriving after the card snapshot:
    # expansion must reach it only via a confirmed claim.
    other, other_held = await _capture(
        session, user, greeting="Robin Ashford",
        title="Pay Robin Ashford car insurance premium",
        due="2027-01-20")
    return capture, held, other, other_held, cards[0]


def test_confirmation_kinds():
    assert claim_confirmation_kind("Robin Ashford", "Robin Ashford") \
        == "typed_name"
    assert claim_confirmation_kind("Robin Ashford", " robin  ashford ") \
        == "typed_name"
    assert claim_confirmation_kind(
        "Robin Ashford",
        "I understand Robin Ashford will be treated as me") \
        == "consequence_ack"
    # The rubberstamp vocabulary never satisfies friction.
    for generic in (None, "", "yes", "confirm", "accept", True,
                    "Maya Chen", "release them"):
        assert claim_confirmation_kind("Robin Ashford", generic) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_one_tap_claim_of_named_other_is_blocked_held(
        session, mock_user):
    capture, held, other, _oh, card = await _robin_pile(session, mock_user)
    user_id = mock_user.id
    # Card advertises the friction + consequence up front.
    friction = (card.payload or {})["claim_friction"]
    assert friction["required"] is True
    assert friction["named_person"] == "Robin Ashford"
    assert "learns Robin Ashford as your alias" in friction["consequence"]
    assert "type the name" in card.summary
    card_id, held_id = card.id, held.id
    # Hostile/rubberstamp shape: unconditional claim tap, and a
    # generic-yes confirmation, both refuse before any mutation.
    for value in (None, {"claim_confirmation": "yes"}):
        card = await session.get(ReviewItem, card_id)
        with pytest.raises(AttributionClaimConfirmationRequired):
            await decide_review_item(
                session, card, "attribution_mine", value)
        await session.rollback()
        card = await session.get(ReviewItem, card_id)
        assert card.status == "pending"
    held = await session.get(Commitment, held_id)
    assert held.status == "suggested"
    assert (held.data or {}).get("quarantined") is True
    assert "Robin Ashford" not in [
        r["label"] for r in
        await load_owner_alias_records(session, user_id)]
    for row in (capture, other):
        await session.refresh(row)
        assert capture_quarantined(row)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_typed_claim_releases_expands_scoped_alias_then_undo(
        session, mock_user):
    capture, held, other, other_held, card = await _robin_pile(
        session, mock_user)
    card_id = card.id
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": "Robin Ashford"})
    await session.commit()
    card = await session.get(ReviewItem, card_id)
    assert card.status == "accepted"
    result = (card.payload or {})["batch_result"]
    assert result["friction_required"] is True
    assert result["confirmation_kinds"] == {
        "Robin Ashford": "typed_name"}
    assert str(other.id) in result["expanded_capture_ids"]
    assert result["undo_available"] is True
    for row in (capture, other):
        await session.refresh(row)
        assert row.actor_kind == "owner" and not capture_quarantined(row)
    for row in (held, other_held):
        await session.refresh(row)
        assert row.status == "planned"
        assert not (row.data or {}).get("quarantined")
    # Alias is scoped to this decision, not an unscoped fact.
    records = await load_owner_alias_records(session, mock_user.id)
    assert [(r["label"], r["scope"], r["decision_id"]) for r in records] \
        == [("Robin Ashford", "attribution_claim", result["decision_id"])]
    # Audit ledger: content-free (hash, never the name).
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.action == "attribution_decision"))).scalars())
    assert len(audits) == 1
    assert audits[0].detail["friction_required"] is True
    assert audits[0].detail["learned_aliases"] == 1
    assert "Robin" not in str(audits[0].detail)
    decisions = await load_attribution_decisions(session, mock_user.id)
    assert decisions[-1]["id"] == result["decision_id"]
    assert decisions[-1]["undone_at"] is None

    # Undo drill: quarantine, held obligations, alias removal, re-ask.
    await decide_review_item(session, card, "attribution_undo")
    await session.commit()
    for row in (capture, other):
        await session.refresh(row)
        assert row.actor_kind == "unknown" and capture_quarantined(row)
        proposal = (row.context_hints or {})["attribution_proposal"]
        assert proposal["guessed_label"] == "Robin Ashford"
    for row in (held, other_held):
        await session.refresh(row)
        assert row.status == "suggested"
        assert (row.data or {}).get("quarantined") is True
        assert not (row.data or {}).get("attribution_confirmed")
    assert "Robin Ashford" not in [
        r["label"] for r in
        await load_owner_alias_records(session, mock_user.id)]
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.action == "attribution_undo"))).scalars())
    assert len(audits) == 1
    assert audits[0].detail["aliases_removed"] == 1
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "attribution_correction",
        ReviewItem.status == "pending"))).scalars())
    assert len(cards) == 1  # pile re-asks, held by default again
    with pytest.raises(ValueError, match="already undone"):
        await undo_attribution_decision(
            session, mock_user.id, result["decision_id"])
    await session.rollback()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_named_self_and_cueless_keep_one_tap(session, mock_user):
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    # Pile naming the account name itself: typical evidence actor,
    # no friction, no alias learned.
    _capture_row, held = await _capture(
        session, mock_user, greeting=mock_user.username,
        title="Submit overtime claim form")
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert (cards[0].payload or {})["claim_friction"]["required"] is False
    await decide_review_item(session, cards[0], "attribution_mine")
    await session.commit()
    await session.refresh(held)
    assert held.status == "planned"
    assert await load_owner_alias_records(session, mock_user.id) == []
    # Cue-less shared pile: no named person, one tap still works.
    cueless = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE, intent="Shared form",
        text_content="Reminder: Submit shared household form is due "
                     "2027-01-16.",
        context_hints={"source": "clip"})
    session.add(cueless)
    await session.flush()
    quarantine_proposal(cueless, guessed_label=None,
                        evidence=["shared source"], reason="shared_source")
    session.add(cueless)
    await session.commit()
    result = await batch_correct(
        session, mock_user.id, [cueless.id], actor_kind="owner")
    assert result["friction_required"] is False
    assert result["corrected"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scoped_claim_without_alias_learning(session, mock_user):
    capture, _held, other, _oh, _card = await _robin_pile(
        session, mock_user)
    # Confirmed claim scoped to this pile only: no alias, no
    # same-name expansion -- future Robin mail quarantines again.
    result = await batch_correct(
        session, mock_user.id, [capture.id], actor_kind="owner",
        claim_confirmation=(
            "I understand Robin Ashford will be treated as me"),
        learn_alias=False)
    assert result["confirmation_kinds"] == {
        "Robin Ashford": "consequence_ack"}
    assert result["expanded_capture_ids"] == []
    assert result["owner_labels_learned"] == []
    await session.refresh(other)
    assert capture_quarantined(other)
    assert "Robin Ashford" not in [
        r["label"] for r in
        await load_owner_alias_records(session, mock_user.id)]
    # Undo of the scoped claim restores its one capture.
    undone = await undo_attribution_decision(
        session, mock_user.id, result["decision_id"])
    assert undone["restored"] == 1
    await session.refresh(capture)
    assert capture_quarantined(capture)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_api_doors_enforce_friction_and_undo(
        async_client, session, mock_user):
    capture, held, _other, _oh, _card = await _robin_pile(
        session, mock_user)
    # Batch-correct door: no confirmation -> 422 naming consequence,
    # pile still held; typed name -> released with decision id.
    resp = await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [str(capture.id)], "actor_kind": "owner"})
    assert resp.status_code == 422, resp.text
    assert "type the name" in resp.text
    await session.refresh(held)
    assert held.status == "suggested"
    resp = await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [str(capture.id)], "actor_kind": "owner",
            "claim_confirmation": "Robin Ashford"})
    assert resp.status_code == 200, resp.text
    decision_id = resp.json()["decision_id"]
    await session.refresh(held)
    assert held.status == "planned"
    # Undo endpoint restores quarantine + removes the alias.
    resp = await async_client.post(
        "/api/v1/anylife/attribution/undo",
        json={"decision_id": decision_id})
    assert resp.status_code == 200, resp.text
    assert resp.json()["aliases_removed"] == ["Robin Ashford"]
    await session.refresh(capture)
    await session.refresh(held)
    assert capture_quarantined(capture)
    assert held.status == "suggested"
    # Captures PATCH door is not a side entrance around friction.
    resp = await async_client.patch(
        f"/api/v1/captures/{capture.id}/attribution",
        json={"actor_kind": "owner", "subject_kind": "self"})
    assert resp.status_code == 422, resp.text
    await session.refresh(capture)
    assert capture_quarantined(capture)
