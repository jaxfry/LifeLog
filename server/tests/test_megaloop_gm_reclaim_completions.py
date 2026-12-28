"""Megaloop GM: GF reclaim completions (smoke c37B).

c37B claim_undo: reclaim attempts 16/19, completions 8/11
(gate 0), refusals 8/8, final held 2/2, actioned 0, doubling
0, restored 10/7 < corrected 29/21. Trace of the run
evidence: every refusal was the named Robin pile
resting-refused; every completion was the GD unprovenanced
pile ("Held -- no source info") claimed with the generic
consequence ack the actor supplies daily. Undoing that pile
recorded resting=[] -- GF rested only named labels and
shared contexts, and integration-37 pinned the unprovenanced
pile as a distinct no-resting door. Undo attempts also
409'd while new captures joined a claimed pile: the card
resurrected pending and stripped the decision id, so the
actor claimed the enlarged pile instead of undoing.

GM: every pile identity rests on undo (named any-reason,
shared context, unprovenanced, legacy nameless shared);
resting hard-blocks every claim door in cooldown, and after
it only an undo-aware ack the actor actually supplies
completes -- type-the-name and the generic ack are replays.
The resurrected card keeps its undoable decision id.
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
    AttributionClaimConfirmationRequired,
    AttributionClaimRestingRequired,
    batch_correct,
    capture_quarantined,
    ensure_attribution_review_cards,
    load_owner_alias_records,
    quarantine_proposal,
    sweep_shared_sources,
    track_owner_obligation,
    undo_attribution_decision,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)
GENERIC_ACK = ("These are mine and their deadlines will be "
               "tracked as mine")
UNDO_ACK = ("I undid my earlier claim and I am claiming "
            "again: these are mine and their deadlines will "
            "be tracked as mine")
ROBIN_UNDO_ACK = (
    "I undid my claim of Robin Ashford and I am claiming "
    "again: Robin Ashford will be treated as me and learned "
    "as my alias")


def _due(days=9):
    return (datetime.now(UTC).date()
            + timedelta(days=days)).isoformat()


async def _clip(client, title):
    resp = await client.post("/api/v1/captures/clip", json={
        "title": title,
        "text": f"Reminder: {title} is due {_due()}.",
        "source_app": "Mail"})
    assert resp.status_code == 201, resp.text
    return uuid.UUID(resp.json()["capture"]["id"])


async def _profile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()


async def _pending_card(session):
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "attribution_correction",
        ReviewItem.status == "pending"))).scalars())
    assert len(cards) == 1, [c.title for c in cards]
    return cards[0]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unprovenanced_churn_rests_and_undo_door_survives(
        async_client, session, mock_user):
    """The c37B loop at product level: claim the no-source
    pile with the generic ack, a new item joins (card
    resurrects pending), undo through the card door still
    lands, and every daily re-claim -- generic ack and even a
    perfect undo-aware ack inside cooldown -- refuses."""
    await _profile(session, mock_user)
    user_id = mock_user.id
    first = await _clip(async_client, "Renew dental licence")
    second = await _clip(async_client, "Pay car insurance")
    cards = await ensure_attribution_review_cards(
        session, user_id)
    await session.commit()
    card = cards[0]
    assert "no source info" in card.title
    await decide_review_item(
        session, card, "attribution_mine",
        {"claim_confirmation": GENERIC_ACK})
    await session.commit()
    # New unprovenanced item joins the claimed pile: the same
    # card resurrects pending (no twin), carrying the live
    # claim's undoable decision id.
    third = await _clip(async_client, "Book yoga retreat")
    cards = await ensure_attribution_review_cards(
        session, user_id)
    await session.commit()
    await session.refresh(card)
    assert card.status == "pending"
    assert card.payload["undoable_decision_id"]
    assert [c.id for c in cards] == [card.id]
    # Undo through the real card door lands despite the
    # resurrection (c37B: 14 attempts, 5 completions).
    await decide_review_item(session, card, "attribution_undo", {})
    await session.commit()
    await session.refresh(card)
    assert card.status == "pending"
    resting = card.payload["claim_friction"]["resting"]
    assert resting["undo_count"] == 1
    assert resting["in_cooldown"] is True
    assert card.payload["claim_friction"]["kind"] == \
        "undo_aware_consequence_ack"
    assert "resting held" in card.summary
    for cid in (first, second, third):
        row = await session.get(Capture, cid)
        await session.refresh(row)
        assert capture_quarantined(row), cid
    # Daily churn: generic ack (the c37B completion) and a
    # perfect undo-aware ack inside cooldown both refuse,
    # no mutation, one card row.
    for confirmation in (GENERIC_ACK, UNDO_ACK, GENERIC_ACK):
        with pytest.raises(AttributionClaimRestingRequired) as exc:
            await decide_review_item(
                session, card, "attribution_mine",
                {"claim_confirmation": confirmation})
        assert exc.value.in_cooldown is True
        assert exc.value.pile_key == "__unprovenanced__"
        await session.rollback()
        await session.refresh(card)
        assert card.status == "pending"
    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "attribution_correction"))).scalars())
    assert [c.id for c in rows] == [card.id]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unprovenanced_post_cooldown_fresh_friction(
        async_client, session, mock_user):
    """After cooldown the generic ack is still a replay; an
    undo-aware ack the actor supplies re-claims deliberately,
    learns no trust, and a second undo ratchets 3d -> 7d.
    Not-mine stays open during cooldown."""
    await _profile(session, mock_user)
    user_id = mock_user.id
    first = await _clip(async_client, "Renew dental licence")
    t0 = datetime.now(UTC).replace(tzinfo=None)
    result = await batch_correct(
        session, user_id, [first], actor_kind="owner",
        claim_confirmation=GENERIC_ACK, now=t0)
    undone = await undo_attribution_decision(
        session, user_id, result["decision_id"], now=t0)
    assert [r["pile_key"] for r in undone["resting"]] == [
        "__unprovenanced__"]
    assert undone["resting"][0]["cooldown_days"] == 3
    after = t0 + timedelta(days=4)
    with pytest.raises(AttributionClaimRestingRequired) as exc:
        await batch_correct(
            session, user_id, [first], actor_kind="owner",
            claim_confirmation=GENERIC_ACK, now=after)
    assert exc.value.in_cooldown is False
    await session.rollback()
    reclaimed = await batch_correct(
        session, user_id, [first], actor_kind="owner",
        claim_confirmation=UNDO_ACK, now=after)
    assert reclaimed["confirmation_kinds"] == {
        "unprovenanced": "undo_aware_consequence_ack"}
    assert reclaimed["reclaim_after_undo"] == {"unprovenanced": 1}
    assert reclaimed["trusted_shared_contexts"] == []
    undone2 = await undo_attribution_decision(
        session, user_id, reclaimed["decision_id"], now=after)
    assert undone2["resting"][0]["undo_count"] == 2
    assert undone2["resting"][0]["cooldown_days"] == 7
    # Safe exit during the ratcheted cooldown: not-mine.
    await batch_correct(
        session, user_id, [first], actor_kind="other",
        subject_kind="other", now=after + timedelta(days=1))
    row = await session.get(Capture, first)
    await session.refresh(row)
    assert row.actor_kind == "other"
    assert capture_quarantined(row)
    # Claiming the settled capture back by id still rests.
    with pytest.raises(AttributionClaimRestingRequired):
        await batch_correct(
            session, user_id, [first], actor_kind="owner",
            claim_confirmation=GENERIC_ACK,
            now=after + timedelta(days=2))
    await session.rollback()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_every_door_hard_blocked_while_resting(
        async_client, session, mock_user):
    """PATCH attribution, owner-labels (matching pile and
    no-pile alias learn), propose, batch subject-label game:
    none completes a resting re-claim in cooldown."""
    await _profile(session, mock_user)
    user_id = mock_user.id
    username = mock_user.username
    capture = Capture(
        user_id=user_id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE,
        intent="Renew Robin Ashford dental licence",
        text_content=("Hi Robin Ashford,\n\nReminder: Renew "
                      "Robin Ashford dental licence is due "
                      "2027-01-15."))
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
    capture_id = capture.id
    result = await batch_correct(
        session, user_id, [capture_id], actor_kind="owner",
        claim_confirmation="Robin Ashford")
    await undo_attribution_decision(
        session, user_id, result["decision_id"])
    # PATCH door, typed name and generic ack alike.
    for confirmation in ("Robin Ashford", ROBIN_UNDO_ACK):
        resp = await async_client.patch(
            f"/api/v1/captures/{capture_id}/attribution",
            json={"actor_kind": "owner", "subject_kind": "self",
                  "claim_confirmation": confirmation})
        assert resp.status_code == 422, resp.text
        assert "resting after an undone claim" in resp.text
    # PATCH subject-partition game: subject other + a
    # subject_id move would leave quarantine; still gated.
    resp = await async_client.patch(
        f"/api/v1/captures/{capture_id}/attribution",
        json={"actor_kind": "owner", "subject_kind": "other",
              "subject_id": str(uuid.uuid4()),
              "claim_confirmation": "Robin Ashford"})
    assert resp.status_code == 422, resp.text
    # Batch subject-label game.
    with pytest.raises(AttributionClaimRestingRequired):
        await batch_correct(
            session, user_id, [capture_id],
            actor_kind="owner", subject_kind="other",
            subject_label="Robin Ashford",
            claim_confirmation="Robin Ashford")
    await session.rollback()
    await session.refresh(mock_user)
    # Owner-labels door with the matching pile present.
    resp = await async_client.post(
        "/api/v1/anylife/attribution/owner-labels",
        json={"label": "Robin Ashford"})
    assert resp.status_code == 422, resp.text
    assert "resting after an undone claim" in resp.text
    # Propose door: neither strong-signal flip nor weak
    # identity rewrite of a resting capture.
    resp = await async_client.post(
        "/api/v1/anylife/attribution/propose",
        json={"capture_id": str(capture_id),
              "signals": {"voice_match_owner": 0.95}})
    assert resp.status_code == 409, resp.text
    await session.refresh(capture)
    assert capture_quarantined(capture)
    assert await load_owner_alias_records(session, user_id) == []
    # PATCH owner/about-other with no subject partition does
    # not promote the resting pile's held obligation either.
    resp = await async_client.patch(
        f"/api/v1/captures/{capture_id}/attribution",
        json={"actor_kind": "owner", "subject_kind": "other",
              "subject_label": "Robin Ashford"})
    assert resp.status_code == 200, resp.text
    await session.refresh(held)
    assert held.status == "suggested"
    assert (held.data or {}).get("quarantined") is True
    # Settle not-mine (safe exit), then owner-labels with no
    # matching pile must still not learn the resting alias.
    await batch_correct(
        session, user_id, [capture_id], actor_kind="other",
        actor_label="Robin Ashford", subject_kind="other",
        subject_label="Robin Ashford")
    resp = await async_client.post(
        "/api/v1/anylife/attribution/owner-labels",
        json={"label": "Robin Ashford"})
    assert resp.status_code == 422, resp.text
    assert await load_owner_alias_records(session, user_id) == []
    # Not-mine popped the proposal; claiming the settled
    # capture back by id still meets resting (ledger pile
    # identity), on batch and PATCH doors alike.
    await session.refresh(mock_user)
    with pytest.raises(AttributionClaimRestingRequired):
        await batch_correct(
            session, user_id, [capture_id], actor_kind="owner",
            claim_confirmation="Robin Ashford")
    await session.rollback()
    await session.refresh(mock_user)
    resp = await async_client.patch(
        f"/api/v1/captures/{capture_id}/attribution",
        json={"actor_kind": "owner", "subject_kind": "self",
              "claim_confirmation": "Robin Ashford"})
    assert resp.status_code == 422, resp.text
    assert "resting after an undone claim" in resp.text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_owner_label_post_cooldown_undo_aware_ack(
        session, mock_user, async_client):
    """Post-cooldown, owner-labels completes only with an
    undo-aware ack supplied by the actor; the label alone
    (auto-supplied type-the-name) fails."""
    await _profile(session, mock_user)
    user_id = mock_user.id
    capture = Capture(
        user_id=user_id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE,
        intent="Renew Robin Ashford dental licence",
        text_content=("Hi Robin Ashford,\n\nReminder: Renew "
                      "Robin Ashford dental licence is due "
                      "2027-01-15."))
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Robin Ashford",
        evidence=["addressed to a named person"],
        reason="textual_cue")
    session.add(capture)
    await session.commit()
    capture_id = capture.id
    past = datetime.now(UTC).replace(tzinfo=None) \
        - timedelta(days=10)
    result = await batch_correct(
        session, user_id, [capture_id], actor_kind="owner",
        claim_confirmation="Robin Ashford", now=past)
    await undo_attribution_decision(
        session, user_id, result["decision_id"], now=past)
    # Cooldown (3d) long expired; label alone still refuses.
    resp = await async_client.post(
        "/api/v1/anylife/attribution/owner-labels",
        json={"label": "Robin Ashford"})
    assert resp.status_code == 422, resp.text
    resp = await async_client.post(
        "/api/v1/anylife/attribution/owner-labels",
        json={"label": "Robin Ashford",
              "claim_confirmation": ROBIN_UNDO_ACK})
    assert resp.status_code == 200, resp.text
    assert [r["label"] for r in await load_owner_alias_records(
        session, user_id)] == ["Robin Ashford"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_named_shared_source_pile_friction_and_resting(
        session, mock_user):
    """A named pile held as shared_source was a one-tap claim
    door (friction/resting keyed on textual_cue only). It now
    types the name first, and rests on undo."""
    await _profile(session, mock_user)
    user_id = mock_user.id
    capture = Capture(
        user_id=user_id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE,
        intent="Pay Robin Ashford car insurance",
        text_content=("Reminder: Pay Robin Ashford car "
                      "insurance is due 2027-01-15."))
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Robin Ashford",
        evidence=["shared source names another person"],
        reason="shared_source")
    session.add(capture)
    await session.commit()
    capture_id = capture.id
    with pytest.raises(AttributionClaimConfirmationRequired):
        await batch_correct(
            session, user_id, [capture_id],
            actor_kind="owner")
    await session.rollback()
    result = await batch_correct(
        session, user_id, [capture_id], actor_kind="owner",
        claim_confirmation="Robin Ashford")
    undone = await undo_attribution_decision(
        session, user_id, result["decision_id"])
    assert [r["label"] for r in undone["resting"]] == [
        "Robin Ashford"]
    with pytest.raises(AttributionClaimRestingRequired):
        await batch_correct(
            session, user_id, [capture_id],
            actor_kind="owner",
            claim_confirmation="Robin Ashford")
    await session.rollback()
    await session.refresh(capture)
    assert capture_quarantined(capture)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sweep_never_auto_releases_resting_pile(
        session, mock_user):
    """Legacy nameless shared pile: claim with the ack, undo,
    then the sweep's manufactured-hold auto-release must not
    complete the re-claim with no actor ack at all."""
    await _profile(session, mock_user)
    user_id = mock_user.id
    username = mock_user.username
    capture = Capture(
        user_id=user_id, kind="note", status="ready",
        captured_at=BASE, timezone=ZONE,
        intent="Renew dental licence",
        text_content=("Reminder: Renew dental licence is due "
                      "2027-01-15."),
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label=None,
        evidence=["shared source, no name attached"],
        reason="shared_source")
    session.add(capture)
    await session.commit()
    capture_id = capture.id
    # Legacy one-tap first claim stands (FJ own-tax
    # protection); resting after undo is the GM closure.
    result = await batch_correct(
        session, user_id, [capture_id], actor_kind="owner")
    undone = await undo_attribution_decision(
        session, user_id, result["decision_id"])
    assert [r["pile_key"] for r in undone["resting"]] == [
        "__shared__"]
    await sweep_shared_sources(
        session, user_id, owner_labels=[username])
    await session.commit()
    await session.refresh(capture)
    assert capture_quarantined(capture)
    with pytest.raises(AttributionClaimRestingRequired):
        await batch_correct(
            session, user_id, [capture_id],
            actor_kind="owner", claim_confirmation=GENERIC_ACK)
    await session.rollback()
