"""FF: gate deterministic proposal surfaces (c32 precision .087).

c32 denominator (46/28/46/38) composition, replicated from evidence:
claim_confirmation 35, structure_merge 21 + entity_merge 1,
candidate mechanical structures 19, entities/life areas (ratified
projections), proposed detector structures (llm-labelled, EZ judge
never sees them), ask_pipeline 2. EZ gated nightly model proposals;
these deterministic surfaces were ungated. Each test pins one gate:
abstention recorded, silence ratifies/merges nothing, user-only and
direct-user/S1 doors stay open. Synthetic only.
"""

import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.models.kernel import Entity
from app.services.inbox import _upsert_merge_item
from app.services.inference import (
    _ratify,
    _reconcile_duplicate_structures,
    surface_proposals,
)
from app.services.merge_adjudication import (
    apply_merge_verdicts,
    structure_candidate_pairs,
)
from app.services.model_layer import MergePair, MergeVerdict
from app.services.reconciliation import _review_confirmation

NOW = datetime(2027, 1, 10, 12, 0)


def _structure(owner_id, label, *, kind="project", state="proposed",
               detector="project", pattern=None, days=5,
               label_source="mechanical"):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=0.8, label_confidence=0.8,
        label_source=label_source,
        derivation_key=f"ff:{uuid.uuid4().hex[:12]}", detector=detector,
        evidence_day_count=days, source_kinds=["calendar", "note"],
        pattern=pattern or {})


def _claim(owner_id, **data):
    base = {
        "observation_kind": "obligation",
        "authority_class": "reported_third_party",
        "quote": "Reminder: Finish problem set 1 is due 2027-01-07",
        "statement": "Reminder: Finish problem set 1 is due 2027-01-07",
        "proposed_action": {
            "title": "Finish problem set 1", "intent": "obligation",
            "operation": "track", "due_expression": "2027-01-07",
        },
    }
    base.update(data)
    return MemoryClaim(
        owner_user_id=owner_id, kind="commitment",
        predicate="has_commitment",
        value={"title": base["statement"]},
        reconciliation_status="review",
        conclusion_confidence=0.6,
        derivation_key=f"ff-claim:{uuid.uuid4().hex[:12]}",
        extractor="ff-test", extraction_version=1, ontology_version=1,
        data=base)


async def _cards(session, owner_id, kind=None):
    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_id))).scalars())
    return [r for r in rows if kind is None or r.kind == kind]


# ------------------------------------------------------- claim surface

@pytest.mark.asyncio
async def test_claim_confirmation_abstains_when_source_lane_owns(
        session, mock_user) -> None:
    claim = _claim(mock_user.id)
    session.add(claim)
    await session.flush()
    assert await _review_confirmation(session, claim) is None
    assert await _cards(session, mock_user.id) == []
    await session.refresh(claim)
    # Abstention recorded; claim NOT accepted by silence/gate.
    assert claim.data["proposal_gate"]["reason"] == \
        "source_lane_owns_obligation"
    assert claim.reconciliation_status == "review"


@pytest.mark.asyncio
async def test_claim_confirmation_still_cards_direct_user_and_closure(
        session, mock_user) -> None:
    # Direct-user / S1 door never gated.
    direct = _claim(mock_user.id, authority_class="direct_user",
                    user_communicated=True)
    # Closure language: source lane may return no card, this stays.
    closure = _claim(
        mock_user.id,
        quote="The lab report was cancelled, do not hand it in",
        statement="Lab report cancelled",
        proposed_action={"title": "Lab report", "intent": "obligation",
                         "operation": "track"})
    session.add_all([direct, closure])
    await session.flush()
    assert await _review_confirmation(session, direct) is not None
    assert await _review_confirmation(session, closure) is not None
    assert len(await _cards(session, mock_user.id,
                            "claim_confirmation")) == 2


@pytest.mark.asyncio
async def test_claim_confirmation_duplicate_title_abstains(
        session, mock_user) -> None:
    first = _claim(mock_user.id, authority_class="direct_user")
    session.add(first)
    await session.flush()
    assert await _review_confirmation(session, first) is not None
    dupe = _claim(mock_user.id, authority_class="direct_user")
    session.add(dupe)
    await session.flush()
    assert await _review_confirmation(session, dupe) is None
    await session.refresh(dupe)
    assert dupe.data["proposal_gate"]["reason"] == \
        "duplicate_confirmation_pending"
    assert len(await _cards(session, mock_user.id,
                            "claim_confirmation")) == 1


# ------------------------------------------------------- merge surface

@pytest.mark.asyncio
async def test_merge_pairs_exclude_candidate_and_withdrawn(
        session, mock_user) -> None:
    live_a = _structure(
        mock_user.id, "Coding Club", kind="routine", detector="routine",
        pattern={"merge_candidate": {"reason": "contained",
                                     "similarity": 0.8}})
    live_b = _structure(mock_user.id, "Coding Club", kind="project",
                        detector="project")
    cand = _structure(
        mock_user.id, "Mon/Tue 7:00-8:00 · Place F1EF · street",
        kind="routine", state="candidate", detector="routine",
        pattern={"descriptive_only": True,
                 "merge_candidate": {"with_structure_id": str(live_a.id),
                                     "reason": "same_label"}})
    withdrawn = _structure(mock_user.id, "Coding Club", kind="project",
                           state="withdrawn", detector="project")
    session.add_all([live_a, live_b, cand, withdrawn])
    await session.flush()
    pairs = await structure_candidate_pairs(session, mock_user.id)
    paired_ids = {str(r.id) for _k, _p, records in pairs for r in records}
    assert str(cand.id) not in paired_ids
    assert str(withdrawn.id) not in paired_ids
    assert paired_ids == {str(live_a.id), str(live_b.id)}


def _verdict(pair_id, verdict="same"):
    return MergeVerdict(
        pair_id=pair_id, pair_kind="structure", verdict=verdict,
        confidence="likely", status="current", evidence_refs=[],
        source_refs=[], note="", pair={})


def _pair(pair_id, similarity):
    return MergePair(
        pair_id=pair_id, pair_kind="structure",
        left={"label": "Hartman Dental"}, right={"label": "Hartman"},
        reason="label_token_jaccard", similarity=similarity)


@pytest.mark.asyncio
async def test_merge_triangle_cards_once_strongest_first(
        session, mock_user) -> None:
    a = _structure(mock_user.id, "Hartman Dental")
    b = _structure(mock_user.id, "Hartman Dental Office")
    c = _structure(mock_user.id, "Hartman Dental Office routine",
                   kind="routine", detector="routine")
    session.add_all([a, b, c])
    await session.flush()
    pairs = [
        ("structure:a:b", _pair("p-ab", 0.9), (a, b)),
        ("structure:a:c", _pair("p-ac", 0.7), (a, c)),
        ("structure:b:c", _pair("p-bc", 0.8), (b, c)),
    ]
    counts = await apply_merge_verdicts(
        session, mock_user.id, pairs,
        [_verdict("p-ac"), _verdict("p-bc"), _verdict("p-ab")],
        model_snapshot={}, now=NOW)
    assert counts["merge_cards"] == 1
    assert counts["abstained"] == 2
    cards = await _cards(session, mock_user.id, "structure_merge")
    assert len(cards) == 1
    assert {cards[0].payload["left_id"],
            cards[0].payload["right_id"]} == {str(a.id), str(b.id)}
    await session.refresh(c)
    assert c.pattern["merge_adjudication_abstention"]["reason"] == \
        "record_already_has_merge_ask"
    # Nothing merged by abstention/silence.
    for row in (a, b, c):
        await session.refresh(row)
        assert row.state == "proposed"


@pytest.mark.asyncio
async def test_merge_different_verdict_still_applies_when_busy(
        session, mock_user) -> None:
    a = _structure(mock_user.id, "Alpha Robotics")
    b = _structure(mock_user.id, "Alpha Robotics Club")
    session.add_all([a, b])
    await session.flush()
    session.add(ReviewItem(
        user_id=mock_user.id, kind="structure_merge",
        source_type="merge_adjudication", source_id=uuid.uuid4(),
        title="pending", status="pending",
        payload={"left_id": str(a.id), "right_id": str(uuid.uuid4())}))
    await session.flush()
    counts = await apply_merge_verdicts(
        session, mock_user.id,
        [("structure:a:b", _pair("p-ab", 0.9), (a, b))],
        [_verdict("p-ab", verdict="different")],
        model_snapshot={}, now=NOW)
    assert counts["different"] == 1
    assert counts["merge_cards"] == 0


@pytest.mark.asyncio
async def test_entity_merge_abstains_beside_structure_merge_card(
        session, mock_user) -> None:
    survivor = Entity(owner_user_id=mock_user.id, entity_type="routine",
                      name="Coding Club")
    merged = Entity(
        owner_user_id=mock_user.id, entity_type="routine",
        name="Coding Club · Tue/Thu 14:49-20:00 · Place 066A")
    session.add_all([survivor, merged])
    await session.flush()
    session.add(ReviewItem(
        user_id=mock_user.id, kind="structure_merge",
        source_type="merge_adjudication", source_id=uuid.uuid4(),
        title="Are these the same?", status="pending",
        payload={"left_label": merged.name,
                 "right_label": survivor.name,
                 "left_id": str(uuid.uuid4()),
                 "right_id": str(uuid.uuid4())}))
    await session.flush()
    assert await _upsert_merge_item(
        session, mock_user.id, survivor, merged, 0.8,
        "name_containment") is None
    assert await _cards(session, mock_user.id, "entity_merge") == []
    # Disjoint pair still cards (no numeric cap).
    other_a = Entity(owner_user_id=mock_user.id, entity_type="person",
                     name="Priya Nair")
    other_b = Entity(owner_user_id=mock_user.id, entity_type="person",
                     name="Priya N")
    session.add_all([other_a, other_b])
    await session.flush()
    assert await _upsert_merge_item(
        session, mock_user.id, other_a, other_b, 0.8,
        "name_containment") is not None


# --------------------------------------------------- structure surface

@pytest.mark.asyncio
async def test_candidate_descriptive_duplicate_and_subset_circle_collapse(
        session, mock_user) -> None:
    label = "Mon/Tue/Wed/Thu 7:00-8:00 · Place F1EF · street"
    keeper = _structure(
        mock_user.id, label, kind="routine", state="candidate",
        detector="routine", days=14,
        pattern={"descriptive_only": True,
                 "routine_signature": "place:f1ef|weekday|6"})
    dupe = _structure(
        mock_user.id, label, kind="routine", state="candidate",
        detector="routine", days=11,
        pattern={"descriptive_only": True,
                 "routine_signature": "place:f1ef|mixed|6"})
    # Named same-label candidate projects are NOT collapsed.
    named_a = _structure(mock_user.id, "Harbour Robotics",
                         state="candidate", days=6,
                         pattern={"anchor_phrase": "harbour robotics"})
    named_b = _structure(mock_user.id, "Harbour Robotics",
                         state="candidate", days=4,
                         pattern={"anchor_phrase": "harbour robotics club"})
    circle = _structure(
        mock_user.id, "Circle: leo nova, lurker42, maya dev",
        kind="person_circle", state="proposed", detector="person_circle",
        pattern={"people": ["name:leo nova", "name:leo park nova",
                            "name:lurker42", "name:maya dev"]})
    subset = _structure(
        mock_user.id, "Circle: leo nova, lurker42",
        kind="person_circle", state="candidate",
        detector="person_circle",
        pattern={"people": ["name:leo nova", "name:lurker42"]})
    rows = [keeper, dupe, named_a, named_b, circle, subset]
    session.add_all(rows)
    await session.flush()
    await _reconcile_duplicate_structures(session, rows)
    await session.refresh(dupe)
    await session.refresh(subset)
    await session.refresh(named_b)
    assert dupe.state == "merged"
    assert dupe.superseded_by == keeper.id
    assert dupe.pattern["proposal_gate"]["reason"] == \
        "duplicate_candidate_assertion"
    assert subset.state == "merged"
    assert subset.superseded_by == circle.id
    assert named_b.state == "candidate"


@pytest.mark.asyncio
async def test_weaker_twin_of_live_keeper_abstains_from_structure_ask(
        session, mock_user) -> None:
    keeper = _structure(mock_user.id, "Anime Lounge",
                        kind="routine", detector="routine", days=6,
                        pattern={"routine_signature": "anime|mixed|5"})
    twin = _structure(
        mock_user.id, "Anime Lounge · Mon/Thu 5:00-6:00",
        kind="routine", detector="routine", days=5,
        pattern={"routine_signature": "anime|mixed|5b",
                 "merge_candidate": {
                     "with_structure_id": str(keeper.id),
                     "with_label": "Anime Lounge",
                     "reason": "same_routine_phrase"}})
    session.add_all([keeper, twin])
    await session.flush()
    await surface_proposals(session, mock_user.id, labeller=False)
    cards = await _cards(session, mock_user.id, "inferred_structure")
    assert [c.source_id for c in cards] == [keeper.id]
    await session.refresh(twin)
    assert "duplicate_of_live_structure" in \
        twin.pattern["proposal_holds"]
    assert twin.state == "proposed"  # held, not rejected/merged


@pytest.mark.asyncio
async def test_ratify_reuses_entity_on_exact_identity_only(
        session, mock_user) -> None:
    pattern = {"anchor_phrase": "harbour robotics"}
    first = _structure(mock_user.id, "Harbour Robotics",
                       state="proposed", pattern=dict(pattern))
    session.add(first)
    await session.flush()
    await _ratify(session, first)
    assert first.entity_id is not None
    # Same exact identity, second ratification: same entity, no twin.
    second = _structure(mock_user.id, "Harbour Robotics",
                        state="proposed", pattern=dict(pattern))
    session.add(second)
    await session.flush()
    await _ratify(session, second)
    assert second.entity_id == first.entity_id
    # Same name, different identity: mints separately (never merged).
    third = _structure(
        mock_user.id, "Harbour Robotics", state="proposed",
        pattern={"anchor_phrase": "harbour robotics north"})
    session.add(third)
    await session.flush()
    await _ratify(session, third)
    assert third.entity_id != first.entity_id
    entities = list((await session.execute(select(Entity).where(
        Entity.owner_user_id == mock_user.id,
        Entity.name == "Harbour Robotics"))).scalars())
    assert len(entities) == 2
