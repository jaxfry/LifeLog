"""FR c34 regressions: weaker-twin convergence must not orphan a facet.

c34 shared p1: routine "Kumon Centre weekdays" was marked a weaker
twin of a *project* keeper (identity project:project:kumon centre,
label "Kumon Centre"). FL resolved the keeper by label alone and
found the ratified *place* "Kumon centre", retired both the det
card and the ask_pipeline card, and no merge card ever existed --
the routine sat proposed forever, owned by nobody (c33: ask card
accepted, ratified). Same shape typ p1: "Coding Club" routine held
against ratified education "Westbrook Secondary" via an org_role
identity key. A true-identity keeper owning its facet is AQ/EY
convergence working as designed; a same-label row of another
kind/detector is a different subject and must not hold it.

Model lane, same limbo: a "possible" containment twin of a
system-*dismissed* known subject demoted every night forever, and the
same-batch demote had no weak-evidence restriction, so a certain
variant vanished beside a stronger sibling. Synthetic only.
"""

import json
import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.inference import InferredStructure

NOW = datetime(2027, 1, 20, 12, 0)


async def _user(session):
    user = User(id=uuid.uuid4(), username="fr", is_superuser=False,
                is_active=True, hashed_password="<redacted>")
    session.add(user)
    await session.commit()
    return user


def _structure(user, *, label, kind="routine", state="proposed",
               detector="routine", pattern=None, existence=0.7,
               days=5):
    return InferredStructure(
        owner_user_id=user.id, kind=kind, label=label,
        derivation_key=f"fr:{uuid.uuid4()}", detector=detector,
        state=state, pattern=pattern or {},
        existence_confidence=existence, label_confidence=0.72,
        evidence_day_count=days, source_kinds=["calendar", "email"])


def _det_card(user, structure):
    return ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=structure.id,
        title=f"{structure.kind}: {structure.label}",
        status="pending",
        payload={"kind": structure.kind, "label": structure.label,
                 "structure_id": str(structure.id)})


@pytest.mark.asyncio
async def test_label_twin_of_other_kind_does_not_retire_card(session):
    # c34 shared p1 Kumon shape: mark names a project keeper by
    # identity key; the only label match is a ratified place.
    from app.services.inference import surface_proposals

    user = await _user(session)
    place = _structure(user, label="Kumon centre", kind="place",
                       detector="place", state="ratified",
                       existence=0.9, days=9,
                       pattern={"place_key": "place:kumon centre"})
    weaker = _structure(
        user, label="Kumon Centre weekdays", existence=0.8,
        pattern={"proposal_holds": ["duplicate_of_live_structure"],
                 "merge_candidate": {
                     "with_identity_key":
                         "project:project:kumon centre",
                     "with_label": "Kumon Centre",
                     "with_detector": "project",
                     "reason": "routine_contained_in_structure"}})
    card = _det_card(user, weaker)
    session.add_all([place, weaker, card])
    await session.commit()
    await surface_proposals(session, user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    await session.refresh(weaker)
    # No project keeper row, no merge card: nobody owns this
    # question but the twin itself. Its card must stay decidable.
    assert card.status == "pending"
    assert weaker.state == "proposed"


@pytest.mark.asyncio
async def test_ratified_true_identity_keeper_still_owns_facet(session):
    from app.services.inference import surface_proposals

    user = await _user(session)
    keeper = _structure(
        user, label="Portfolio Site Rebuild", kind="project",
        detector="project", state="ratified", existence=0.83,
        days=12, pattern={"anchor_phrase": "portfolio site rebuild"})
    weaker = _structure(
        user, label="Portfolio Site Rebuild · Weekdays 19:45-23:45",
        existence=0.8, days=11,
        pattern={"merge_candidate": {
            "with_identity_key":
                "project:project:portfolio site rebuild",
            "with_label": "Portfolio Site Rebuild",
            "with_detector": "project",
            "reason": "routine_contained_in_structure"}})
    card = _det_card(user, weaker)
    session.add_all([keeper, weaker, card])
    await session.commit()
    await surface_proposals(session, user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    # Doctrine pin (AQ/EY, integration-34 FLxFI): a ratified
    # keeper that truly is the marked identity owns its facet;
    # convergence retires the twin card accounted.
    assert card.status == "dismissed"
    assert (card.payload or {}).get(
        "superseded_reason") == "duplicate_of_live_structure"


@pytest.mark.asyncio
async def test_ratified_keeper_with_merge_card_still_retires(session):
    from app.services.inference import surface_proposals

    user = await _user(session)
    keeper = _structure(
        user, label="Portfolio Site Rebuild", kind="project",
        detector="project", state="ratified", existence=0.83,
        days=12, pattern={"anchor_phrase": "portfolio site rebuild"})
    weaker = _structure(
        user, label="Portfolio Site Rebuild · Weekdays 19:45-23:45",
        existence=0.8, days=11,
        pattern={"merge_candidate": {
            "with_identity_key":
                "project:project:portfolio site rebuild",
            "with_label": "Portfolio Site Rebuild",
            "with_detector": "project",
            "reason": "routine_contained_in_structure"}})
    session.add_all([keeper, weaker])
    await session.commit()
    card = _det_card(user, weaker)
    merge = ReviewItem(
        user_id=user.id, kind="structure_merge",
        source_type="structure_merge", source_id=uuid.uuid4(),
        title='Are "Portfolio Site Rebuild" and the routine the same?',
        status="pending",
        payload={"reason": "routine_contained_in_structure",
                 "pair_key": f"structure:{keeper.id}:{weaker.id}"})
    session.add_all([card, merge])
    await session.commit()
    await surface_proposals(session, user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    await session.refresh(merge)
    # The merge card owns the question: FL convergence stands.
    assert card.status == "dismissed"
    assert (card.payload or {}).get(
        "superseded_reason") == "duplicate_of_live_structure"
    assert merge.status == "pending"


@pytest.mark.asyncio
async def test_adjudicated_different_keeper_first_asks_itself(session):
    from app.services.inference import surface_proposals

    user = await _user(session)
    keeper = _structure(
        user, label="Portfolio Site Rebuild", kind="project",
        detector="project", existence=0.83, days=12,
        pattern={"anchor_phrase": "portfolio site rebuild"})
    weaker = _structure(
        user, label="Portfolio Site Rebuild · Weekdays 19:45-23:45",
        existence=0.8, days=11)
    session.add_all([keeper, weaker])
    await session.commit()
    weaker.pattern = {
        "merge_candidate": {
            "with_structure_id": str(keeper.id),
            "with_label": "Portfolio Site Rebuild",
            "reason": "routine_contained_in_structure"},
        # Pair key order is not keeper-last; "different" must hold
        # whichever side the keeper id sits on.
        "merge_adjudication": {
            "verdict": "different",
            "pair_key": f"structure:{keeper.id}:{weaker.id}"}}
    card = _det_card(user, weaker)
    session.add_all([weaker, card])
    await session.commit()
    await surface_proposals(session, user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    assert card.status == "pending"


@pytest.mark.asyncio
async def test_ask_lane_held_facet_still_generates(session):
    from app.services.ask_generation import generate_ask_candidates

    user = await _user(session)
    place = _structure(user, label="Kumon centre", kind="place",
                       detector="place", state="ratified",
                       existence=0.9, days=9,
                       pattern={"place_key": "place:kumon centre"})
    held = _structure(
        user, label="Kumon Centre weekdays", existence=0.8,
        pattern={"proposal_holds": ["duplicate_of_live_structure"],
                 "merge_candidate": {
                     "with_identity_key":
                         "project:project:kumon centre",
                     "with_label": "Kumon Centre",
                     "with_detector": "project",
                     "reason": "routine_contained_in_structure"}})
    session.add_all([place, held])
    await session.commit()
    candidates, abstained = await generate_ask_candidates(
        session, user.id, now=NOW)
    assert str(held.id) in {c.subject_id for c in candidates}
    assert abstained.get("structure_duplicate_of_live", 0) == 0


@pytest.mark.asyncio
async def test_model_possible_twin_of_dismissed_subject_cards(session):
    from app.services.model_layer import (
        EvidenceItem,
        FakeModelClient,
        build_evidence_packet,
        run_nightly,
    )

    user = await _user(session)
    packet = build_evidence_packet([
        EvidenceItem("src-1", "Nova packaging mockups due Friday",
                     source_kind="email", subject_kind="self"),
        EvidenceItem("src-2", "Nova packaging mockups again",
                     source_kind="calendar", subject_kind="self"),
    ], corrections=[{"kind": "project", "label": "Nova Packaging",
                     "verdict": "dismissed"}])
    raw = json.dumps({"structures": [
        {"kind": "project", "label": "Nova packaging mockups",
         "status": "current", "confidence": "possible",
         "evidence": ["e0001", "e0002"]},
    ]})
    result = await run_nightly(
        session, user.id, packet, FakeModelClient(raw), now=NOW)
    await session.commit()
    titles = [r.title for r in (await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == user.id,
            ReviewItem.status == "pending"))).scalars()]
    # The keeper card was system-dismissed (never user-rejected;
    # FG rejection tombstone still bars variants of a rejected
    # subject): no live question owns this variant, so it must
    # not demote every night forever.
    assert "Nova packaging mockups" in titles
    assert not any(d.get("label") == "Nova packaging mockups"
                   for d in result["demoted"])


@pytest.mark.asyncio
async def test_model_certain_same_batch_variant_cards(session):
    from app.services.model_layer import (
        EvidenceItem,
        FakeModelClient,
        build_evidence_packet,
        run_nightly,
    )

    user = await _user(session)
    packet = build_evidence_packet([
        EvidenceItem("src-1", "Coworking studio desk booked",
                     source_kind="email", subject_kind="self"),
        EvidenceItem("src-2", "Coworking studio work block mornings",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-3", "Coworking studio invoice paid",
                     source_kind="banking", subject_kind="self"),
    ], corrections=[])
    raw = json.dumps({"structures": [
        {"kind": "place", "label": "Coworking studio",
         "status": "current", "confidence": "likely",
         "evidence": ["e0001", "e0003"]},
        {"kind": "routine", "label": "Coworking studio work block",
         "status": "current", "confidence": "certain",
         "evidence": ["e0002", "e0003"]},
    ]})
    await run_nightly(
        session, user.id, packet, FakeModelClient(raw), now=NOW)
    await session.commit()
    titles = [r.title for r in (await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == user.id,
            ReviewItem.status == "pending"))).scalars()]
    # Same-batch demote is weak-evidence convergence only; a
    # certain variant is a distinct claim (planner batches the
    # presentation, the owner decides both).
    assert "Coworking studio" in titles
    assert "Coworking studio work block" in titles
