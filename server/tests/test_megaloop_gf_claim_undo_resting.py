"""Megaloop GF: claim_undo resting state (smoke c36 segment B).

c36 measured undo mechanics firing and undo as a resting state
failing: 9 claims / 8 undos, final held 0/0, final actioned
leak 2/2, restored 20 < corrected 22, Robin alias back in final
labels, doubling 15/14. The actor re-claimed by typing the name
on the immediately re-asked pile, every day.

GF: an undone owner claim rests. Held is restored and stays
restored against a re-claiming actor: re-claim is hard-blocked
through a ratcheted cooldown (3d, 7d, 14d, 30d) even with a
perfect acknowledgement, then needs fresh undo-aware friction
(typing the name alone never suffices again for that pile).
The alias/trust stays removed, the pile card is recycled (one
row, no churn doubling), and not-mine / later stay open.
Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.planning import PlanningProfile
from app.services.inbox import decide_review_item
from app.services.shared_device import (
    AttributionClaimRestingRequired,
    batch_correct,
    capture_quarantined,
    ensure_attribution_review_cards,
    load_owner_alias_records,
    quarantine_proposal,
    reclaim_confirmation_kind,
    shared_context_reclaim_kind,
    track_owner_obligation,
    undo_attribution_decision,
    undo_resting_cooldown_days,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)
MAIL_PROV = {"account_id": "household-mailbox",
             "shared_account": True, "source_kind": "email"}
RECLAIM_ACK = (
    "I undid my claim of Robin Ashford and I am claiming "
    "again: Robin Ashford will be treated as me and learned "
    "as my alias")


def _due(days=9):
    return (datetime.now(UTC).date()
            + timedelta(days=days)).isoformat()


async def _held_capture(session, user, *, greeting, title):
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE, intent=title,
        text_content=(f"Hi {greeting},\n\nReminder: {title} "
                      "is due 2027-01-15."))
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label=greeting,
        evidence=["addressed to a named person"],
        reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(session, capture,
                                        user.username)
    await session.commit()
    return capture, held


async def _clip(client, title, text, *, provenance=None):
    body = {"title": title, "text": text, "source_app": "Mail"}
    if provenance is not None:
        body["provenance"] = provenance
    resp = await client.post("/api/v1/captures/clip", json=body)
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["capture"]["id"])


def test_reclaim_ack_kinds_and_ratchet():
    assert [undo_resting_cooldown_days(n) for n in (1, 2, 3, 4, 9)] \
        == [3, 7, 14, 30, 30]
    # Type-the-name and the pre-undo ack are replays, not fresh
    # friction.
    assert reclaim_confirmation_kind(
        "Robin Ashford", "Robin Ashford") is None
    assert reclaim_confirmation_kind(
        "Robin Ashford",
        "Robin Ashford will be treated as me") is None
    assert reclaim_confirmation_kind(
        "Robin Ashford", RECLAIM_ACK) \
        == "undo_aware_consequence_ack"
    # Negated / wrong-name undo acks never complete it.
    assert reclaim_confirmation_kind(
        "Robin Ashford",
        "I undid my claim and I am not claiming again: "
        "Robin Ashford treated as me") is None
    assert reclaim_confirmation_kind(
        "Robin Ashford",
        RECLAIM_ACK.replace("Robin Ashford", "Maya Chen")) is None
    assert shared_context_reclaim_kind(
        "These are mine and their deadlines will be tracked "
        "as mine") is None
    assert shared_context_reclaim_kind(
        "I undid my claim of this shared context and I am "
        "claiming again: these are mine and their deadlines "
        "will be tracked as mine") \
        == "undo_aware_consequence_ack"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_undo_rests_against_reclaiming_actor(
        async_client, session, mock_user):
    """The c36 churn loop, at product level: claim, undo, then
    the actor types the name again every day. Every re-claim is
    refused, held stays restored, alias stays removed, one
    card row ever, future Robin mail quarantines."""
    user_id = mock_user.id
    session.add(PlanningProfile(
        owner_user_id=user_id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    main, main_held = await _held_capture(
        session, mock_user, greeting="Robin Ashford",
        title="Renew Robin Ashford dental hygienist licence")
    other, other_held = await _held_capture(
        session, mock_user, greeting="Robin Ashford",
        title="Pay Robin Ashford car insurance premium")
    cards = await ensure_attribution_review_cards(
        session, user_id)
    await session.commit()
    card = cards[0]
    card_id = card.id
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": "Robin Ashford"})
    await session.commit()
    await session.refresh(card)
    # Undo through the real card door: same card recycles to
    # pending resting, not dismissed + re-minted.
    await decide_review_item(session, card, "attribution_undo", {})
    await session.commit()
    await session.refresh(card)
    assert card.status == "pending"
    resting = card.payload["claim_friction"]["resting"]
    assert resting["undo_count"] == 1
    assert resting["cooldown_days"] == 3
    assert resting["in_cooldown"] is True
    assert card.payload["claim_friction"]["kind"] == \
        "undo_aware_consequence_ack"
    assert "resting held" in card.summary
    for row in (main, other):
        await session.refresh(row)
        assert capture_quarantined(row)
    for row in (main_held, other_held):
        await session.refresh(row)
        assert row.status == "suggested"
        assert (row.data or {}).get("quarantined") is True
    assert await load_owner_alias_records(session, user_id) == []
    # The churn: typed name daily, and even a perfect
    # undo-aware ack inside the cooldown -- all refused, no
    # mutation, card stays the one pending row.
    for confirmation in ("Robin Ashford", RECLAIM_ACK,
                         "Robin Ashford"):
        with pytest.raises(AttributionClaimRestingRequired) as exc:
            await decide_review_item(
                session, card, "attribution_mine",
                {"claim_confirmation": confirmation})
        assert exc.value.in_cooldown is True
        await session.rollback()
        await session.refresh(card)
        assert card.status == "pending"
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "attribution_correction"))).scalars())
    assert [c.id for c in cards] == [card_id]  # no doubling
    # ensure again: still the same single resting card.
    again = await ensure_attribution_review_cards(
        session, user_id)
    await session.commit()
    assert [c.id for c in again] == [card_id]
    assert await load_owner_alias_records(session, user_id) == []
    future = await _clip(
        async_client, "Submit Robin Ashford timesheet",
        f"Hi Robin Ashford,\n\nReminder: Submit Robin Ashford "
        f"timesheet is due {_due()}.")
    row = await session.get(Capture, future)
    await session.refresh(row)
    assert capture_quarantined(row)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_post_cooldown_fresh_friction_and_ratchet(
        session, mock_user):
    """After the cooldown, typing the name alone still fails;
    an undo-aware ack re-claims deliberately. A second undo
    ratchets the cooldown 3d -> 7d."""
    user_id = mock_user.id
    session.add(PlanningProfile(
        owner_user_id=user_id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    main, main_held = await _held_capture(
        session, mock_user, greeting="Robin Ashford",
        title="Renew Robin Ashford dental hygienist licence")
    main_id = main.id
    t0 = datetime.now(UTC).replace(tzinfo=None)
    result = await batch_correct(
        session, user_id, [main_id], actor_kind="owner",
        claim_confirmation="Robin Ashford", now=t0)
    undone = await undo_attribution_decision(
        session, user_id, result["decision_id"], now=t0)
    assert undone["resting"][0]["cooldown_days"] == 3
    after = t0 + timedelta(days=4)
    with pytest.raises(AttributionClaimRestingRequired) as exc:
        await batch_correct(
            session, user_id, [main_id], actor_kind="owner",
            claim_confirmation="Robin Ashford", now=after)
    assert exc.value.in_cooldown is False
    await session.rollback()
    reclaimed = await batch_correct(
        session, user_id, [main_id], actor_kind="owner",
        claim_confirmation=RECLAIM_ACK, now=after)
    assert reclaimed["confirmation_kinds"] == {
        "Robin Ashford": "undo_aware_consequence_ack"}
    assert reclaimed["reclaim_after_undo"] == {"Robin Ashford": 1}
    await session.refresh(main)
    assert not capture_quarantined(main)
    assert [r["label"] for r in await load_owner_alias_records(
        session, user_id)] == ["Robin Ashford"]
    undone2 = await undo_attribution_decision(
        session, user_id, reclaimed["decision_id"], now=after)
    assert undone2["resting"][0]["undo_count"] == 2
    assert undone2["resting"][0]["cooldown_days"] == 7
    assert undone2["aliases_removed"] == ["Robin Ashford"]
    await session.refresh(main_held)
    assert main_held.status == "suggested"
    # Day 5 after second undo: still inside the ratcheted 7d.
    with pytest.raises(AttributionClaimRestingRequired) as exc:
        await batch_correct(
            session, user_id, [main_id], actor_kind="owner",
            claim_confirmation=RECLAIM_ACK,
            now=after + timedelta(days=5))
    assert exc.value.in_cooldown is True
    await session.rollback()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_not_mine_settles_resting_pile(session, mock_user):
    """Resting blocks re-claim, never the safe exit: not-mine
    during cooldown settles the pile held as someone else's."""
    user_id = mock_user.id
    session.add(PlanningProfile(
        owner_user_id=user_id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    main, _held = await _held_capture(
        session, mock_user, greeting="Robin Ashford",
        title="Renew Robin Ashford dental hygienist licence")
    result = await batch_correct(
        session, user_id, [main.id], actor_kind="owner",
        claim_confirmation="Robin Ashford")
    await undo_attribution_decision(
        session, user_id, result["decision_id"])
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "attribution_correction",
        ReviewItem.status == "pending"))).scalars())
    assert len(cards) == 1
    await decide_review_item(
        session, cards[0], "attribution_not_mine", {})
    await session.commit()
    await session.refresh(main)
    assert capture_quarantined(main)
    assert main.actor_kind == "other"
    assert await load_owner_alias_records(session, user_id) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_shared_context_undo_rests(
        async_client, session, mock_user):
    """Cue-less shared-context claim -> undo -> generic ack
    re-claim refused in cooldown; undo-aware ack after the
    cooldown re-claims and re-trusts, scoped to the new
    decision."""
    user_id = mock_user.id
    session.add(PlanningProfile(
        owner_user_id=user_id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    first = await _clip(
        async_client, "Renew dental hygienist licence",
        f"Reminder: Renew dental hygienist licence is due "
        f"{_due()}.", provenance=MAIL_PROV)
    t0 = datetime.now(UTC).replace(tzinfo=None)
    generic = ("These are mine and their deadlines will be "
               "tracked as mine")
    result = await batch_correct(
        session, user_id, [first], actor_kind="owner",
        claim_confirmation=generic, now=t0)
    undone = await undo_attribution_decision(
        session, user_id, result["decision_id"], now=t0)
    assert undone["resting"][0]["context_key"] == \
        "account_id:household-mailbox"
    with pytest.raises(AttributionClaimRestingRequired):
        await batch_correct(
            session, user_id, [first], actor_kind="owner",
            claim_confirmation=generic, now=t0 + timedelta(days=1))
    await session.rollback()
    # Post-cooldown generic ack is still a replay: refused.
    with pytest.raises(AttributionClaimRestingRequired) as exc:
        await batch_correct(
            session, user_id, [first], actor_kind="owner",
            claim_confirmation=generic, now=t0 + timedelta(days=4))
    assert exc.value.in_cooldown is False
    await session.rollback()
    reclaimed = await batch_correct(
        session, user_id, [first], actor_kind="owner",
        claim_confirmation=(
            "I undid my claim of this shared context and I am "
            "claiming again: these are mine and their "
            "deadlines will be tracked as mine"),
        now=t0 + timedelta(days=4))
    assert reclaimed["trusted_shared_contexts"] == [
        "account_id:household-mailbox"]
    row = await session.get(Capture, first)
    await session.refresh(row)
    assert not capture_quarantined(row)
