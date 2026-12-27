"""EY ask pile + doubling at restored structure volume (c32).

c32 typ p1 pending 17: structure_merge 7 + entity_merge 1 (Coding
Club in 4 cards), inferred 5, missed_reminder 4; shared doubling
7/11. Diagnosis: pairwise merge cards per variant pair, entity twin
of a structure pair, proposal card beside its own merge card,
ratified twin re-proposed, model_layer cards auto-dismissed by the
det surface sweep then re-minted as variants, evidence strength
(confidence_word / refs / similarity) invisible to ranking.
Fix is convergence/batching/retirement/ranking -- never a cap.
Synthetic only.
"""

import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.models.kernel import Entity
from app.services.ask_quality import plan_asks, value_unlock
from app.services.ask_suppression import live_decided_reasons

NOW = datetime(2027, 1, 20, 12, 0)


def _item(kind, title, *, age_days=0, confidence=None, priority="normal",
          consequential=False, payload=None, source_type="test",
          source_id=None, expires_at=None):
    return SimpleNamespace(
        id=uuid.uuid4(), kind=kind, title=title, payload=payload or {},
        confidence=confidence, priority=priority,
        consequential=consequential, source_type=source_type,
        source_id=source_id or uuid.uuid4(), expires_at=expires_at,
        created_at=NOW - timedelta(days=age_days), status="pending")


def _merge(left, right, *, kind="structure_merge", sim=0.7,
           left_label=None, right_label=None):
    return _item(
        kind, f'Are "{left_label or left}" and '
              f'"{right_label or right}" the same?',
        consequential=True,
        payload={"pair_kind": "structure",
                 "pair_key": f"structure:{left}:{right}",
                 "left_id": str(left), "right_id": str(right),
                 "left_label": left_label or str(left),
                 "right_label": right_label or str(right),
                 "similarity": sim})


# ---------------------------------------------------------------- planner

def test_merge_cluster_one_card_members_decidable():
    # c32 Coding Club shape: 3 pairwise structure cards over 3 rows
    # + entity twin of one pair + proposal card for a side row.
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    pile = [
        _merge(a, b, left_label="Coding Club",
               right_label="Coding Club · Tue/Thu"),
        _merge(a, c, left_label="Coding Club", right_label="Coding Club"),
        _merge(b, c, left_label="Coding Club · Tue/Thu",
               right_label="Coding Club"),
        _merge(uuid.uuid4(), uuid.uuid4(), kind="entity_merge",
               left_label="Coding Club · Tue/Thu",
               right_label="Coding Club"),
        _item("inferred_structure", "routine: Coding Club · Tue/Thu",
              confidence=0.56, source_type="inferred_structure",
              source_id=b,
              payload={"kind": "routine", "label": "Coding Club · Tue/Thu",
                       "structure_id": str(b)}),
        _item("missed_reminder", "Missed reminder: consent form",
              priority="high"),
    ]
    plan = plan_asks(pile, now=NOW)
    acct = plan.accounting()
    assert acct["pending_rows"] == acct["accounted_rows"] == 6
    assert acct["suppressed_rows"] == 0
    clusters = [card for card in plan.cards + plan.waiting
                if card.reason == "merge_cluster"]
    assert len(clusters) == 1
    assert clusters[0].member_count == 5
    # Members stay individually decidable, named in the override.
    override = clusters[0].payload_override()
    assert len(override["ask_group"]["decisions"]) == 5
    # The unrelated high-priority ask stands alone, front.
    assert any(card.representative.kind == "missed_reminder"
               for card in plan.cards)


def test_same_label_subject_batches_across_kinds():
    # Model role card + det education card, same subject label:
    # one card, two decisions (batching, not deciding).
    pile = [
        _item("inferred_structure", "Westbrook Secondary",
              source_type="model_layer",
              payload={"structure_kind": "role",
                       "label": "Westbrook Secondary",
                       "confidence_word": "certain",
                       "evidence_refs": ["e1", "e2", "e3"]}),
        _item("inferred_structure", "school: Westbrook Secondary",
              confidence=0.8, source_type="inferred_structure",
              payload={"kind": "education",
                       "label": "Westbrook Secondary"}),
        _item("inferred_structure", "Kumon centre",
              source_type="model_layer",
              payload={"structure_kind": "place", "label": "Kumon centre",
                       "confidence_word": "likely",
                       "evidence_refs": ["e1"]}),
    ]
    plan = plan_asks(pile, now=NOW)
    cards = plan.cards + plan.waiting
    assert len(cards) == 2
    assert sorted(card.member_count for card in cards) == [1, 2]
    assert plan.accounting()["accounted_rows"] == 3


def test_evidence_strength_ranks_asks():
    weak = _item("inferred_structure", "Aunt Rosa",
                 source_type="model_layer",
                 payload={"structure_kind": "people", "label": "Aunt Rosa",
                          "confidence_word": "possible",
                          "evidence_refs": ["e1"]})
    strong = _item("inferred_structure", "Sunshine Daycare",
                   source_type="model_layer",
                   payload={"structure_kind": "employment",
                            "label": "Sunshine Daycare",
                            "confidence_word": "certain",
                            "evidence_refs": ["e1", "e2", "e3", "e4"]})
    assert value_unlock(strong, now=NOW) > value_unlock(weak, now=NOW)
    # Merge cards: contained/exact pair outranks weak same-label pair.
    exact = _merge(uuid.uuid4(), uuid.uuid4(), sim=1.0)
    fuzzy = _merge(uuid.uuid4(), uuid.uuid4(), sim=0.5)
    assert value_unlock(exact, now=NOW) > value_unlock(fuzzy, now=NOW)
    # Front order follows evidence, weak still visible (no cap).
    pile = [weak, strong] + [
        _item("inferred_structure", f"Distinct place {i}",
              confidence=0.7,
              payload={"kind": "place", "label": f"Distinct place {i}"})
        for i in range(10)]
    plan = plan_asks(pile, now=NOW)
    titles = [c.representative.title for c in plan.cards + plan.waiting]
    assert titles.index("Sunshine Daycare") < titles.index("Aunt Rosa")
    assert plan.accounting()["accounted_rows"] == 12
    assert plan.accounting()["suppressed_rows"] == 0


def test_uncapped_distinct_subjects_all_ask():
    # Convergence must never become a numeric cap: 40 distinct
    # subjects, 40 cards accounted front+waiting, none suppressed.
    pile = [
        _item("inferred_structure", f"Subject number {i} alpha{i}",
              confidence=0.6,
              payload={"kind": "project",
                       "label": f"Subject number {i} alpha{i}"})
        for i in range(40)]
    plan = plan_asks(pile, now=NOW)
    acct = plan.accounting()
    assert acct["pending_rows"] == acct["accounted_rows"] == 40
    assert acct["front_cards"] + acct["waiting_cards"] == 40
    assert acct["suppressed_rows"] == 0


# ------------------------------------------------------------------- mint

async def _user(session):
    user = User(id=uuid.uuid4(), username="ey", is_superuser=False,
                is_active=True, hashed_password="x")
    session.add(user)
    await session.commit()
    return user


def _structure(user, *, label, kind="routine", state="proposed",
               detector="routine", pattern=None):
    row = InferredStructure(
        owner_user_id=user.id, kind=kind, label=label,
        derivation_key=f"ey:{uuid.uuid4()}", detector=detector,
        state=state, pattern=pattern or {},
        existence_confidence=0.7, evidence_day_count=5)
    return row


@pytest.mark.asyncio
async def test_merge_mint_converges_on_pending_cluster(session):
    from app.models.inference import InferredStructure as IS
    from app.services.merge_adjudication import _card, pair_key
    from app.services.model_layer import MergeVerdict

    user = await _user(session)
    a = _structure(user, label="Coding Club", state="ratified")
    b = _structure(user, label="Coding Club · Tue/Thu", state="ratified")
    c = _structure(user, label="Coding Club", kind="project",
                   detector="project", state="ratified")
    session.add_all([a, b, c])
    await session.commit()

    verdict = MergeVerdict(
        pair_id="p1", pair_kind="structure", verdict="same",
        confidence="likely", status="current", evidence_refs=[],
        source_refs=[], note="", pair={})
    first = await _card(
        session, user.id, kind="structure_merge",
        key=pair_key("structure", a.id, b.id),
        title='Are "Coding Club" and "Coding Club · Tue/Thu" the same?',
        summary="s", choices=[{"id": "accept"}, {"id": "reject"}],
        payload={"pair_kind": "structure", "left_id": str(a.id),
                 "right_id": str(b.id), "left_label": a.label,
                 "right_label": b.label, "similarity": 0.7},
        model_snapshot={}, verdict=verdict, now=NOW)
    assert first is not None
    # Second pair sharing side a: accounted on the owning card,
    # no twin minted.
    second = await _card(
        session, user.id, kind="structure_merge",
        key=pair_key("structure", a.id, c.id),
        title='Are "Coding Club" and "Coding Club" the same?',
        summary="s", choices=[{"id": "accept"}, {"id": "reject"}],
        payload={"pair_kind": "structure", "left_id": str(a.id),
                 "right_id": str(c.id), "left_label": a.label,
                 "right_label": c.label, "similarity": 0.6},
        model_snapshot={}, verdict=verdict, now=NOW)
    assert second is None
    await session.commit()
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.kind == "structure_merge"))).scalars())
    assert len(cards) == 1
    cluster = (cards[0].payload or {}).get("cluster_pairs") or []
    assert len(cluster) == 1
    assert cluster[0]["pair_key"] == pair_key("structure", a.id, c.id)
    # Candidate generation does not re-adjudicate the clustered pair
    # while the owning card is pending.
    from app.services.merge_adjudication import structure_candidate_pairs
    pairs = await structure_candidate_pairs(session, user.id)
    keys = {key for key, _pair, _sides in pairs}
    assert pair_key("structure", a.id, c.id) not in keys
    assert IS is not None


@pytest.mark.asyncio
async def test_entity_merge_twin_of_structure_pair_not_minted(session):
    from app.services.inbox import suggest_entity_merges_for

    user = await _user(session)
    survivor = Entity(owner_user_id=user.id, entity_type="concept",
                      name="Coding Club")
    merged = Entity(owner_user_id=user.id, entity_type="concept",
                    name="Coding Club · Tue/Thu")
    session.add_all([survivor, merged])
    session.add(ReviewItem(
        user_id=user.id, kind="structure_merge",
        source_type="merge_adjudication", source_id=uuid.uuid4(),
        title='Are "Coding Club · Tue/Thu" and "Coding Club" the same?',
        status="pending", consequential=True,
        payload={"left_id": str(uuid.uuid4()),
                 "right_id": str(uuid.uuid4()),
                 "left_label": "Coding Club · Tue/Thu",
                 "right_label": "Coding Club"}))
    await session.commit()
    suggested = await suggest_entity_merges_for(session, user.id, merged.id)
    await session.commit()
    entity_cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user.id,
        ReviewItem.kind == "entity_merge"))).scalars())
    assert suggested == 0
    assert entity_cards == []


# ------------------------------------------------------- retirement/churn

@pytest.mark.asyncio
async def test_ratified_twin_demoted_not_reproposed(session):
    from app.services.inference import _reconcile_duplicate_structures

    user = await _user(session)
    keeper = _structure(
        user, label="Anime Lounge · Mon/Thu/Fri/Sat 5:00-6:00",
        state="ratified",
        pattern={"semantic_phrase": "anime lounge",
                 "routine_signature": "dc52|mixed|5"})
    twin = _structure(
        user, label="Anime Lounge · Mon/Thu/Fri/Sat 5:00-6:00",
        state="proposed",
        pattern={"semantic_phrase": "anime lounge",
                 "routine_signature": "home|mixed|5"})
    session.add_all([keeper, twin])
    await session.commit()
    await _reconcile_duplicate_structures(session, [keeper, twin])
    await session.commit()
    assert keeper.state == "ratified"  # ratification untouched
    assert twin.state == "candidate"   # tentative, unasked
    mark = (twin.pattern or {}).get("merge_candidate") or {}
    assert mark.get("with_structure_id") == str(keeper.id)
    assert mark.get("keeper_state") == "ratified"


@pytest.mark.asyncio
async def test_surface_sweep_keeps_model_layer_cards(session):
    from app.services.inference import surface_proposals

    user = await _user(session)
    model_card = ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Aunt Rosa", status="pending",
        payload={"label": "Aunt Rosa", "structure_kind": "people",
                 "confidence_word": "possible",
                 "evidence_refs": ["e1", "e2"]})
    stale_det = ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=uuid.uuid4(),
        title="gone cluster", status="pending",
        payload={"kind": "routine", "label": "Gone"})
    session.add_all([model_card, stale_det])
    await session.commit()
    await surface_proposals(session, user.id, labeller=False)
    await session.commit()
    await session.refresh(model_card)
    await session.refresh(stale_det)
    # Model card is a live decision, not det-sweep churn; the det
    # card whose structure left proposed still retires.
    assert model_card.status == "pending"
    assert stale_det.status == "dismissed"


@pytest.mark.asyncio
async def test_live_decided_model_label_twin_any_kind(session):
    user = await _user(session)
    ratified = _structure(user, label="Westbrook Secondary",
                          kind="education", detector="org_role",
                          state="ratified")
    session.add(ratified)
    card = ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Westbrook Secondary", status="pending",
        payload={"label": "Westbrook Secondary",
                 "structure_kind": "role",
                 "confidence_word": "certain",
                 "evidence_refs": ["e1", "e2", "e3"]})
    fresh = ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Aunt Rosa", status="pending",
        payload={"label": "Aunt Rosa", "structure_kind": "people",
                 "confidence_word": "possible",
                 "evidence_refs": ["e1"]})
    session.add_all([card, fresh])
    await session.commit()
    reasons = await live_decided_reasons(
        session, user.id, [card, fresh], now=NOW)
    assert reasons.get(str(card.id)) == "already_ratified"
    assert str(fresh.id) not in reasons


@pytest.mark.asyncio
async def test_weak_model_variant_of_known_subject_demoted(session):
    from app.services.model_layer import (
        EvidenceItem,
        FakeModelClient,
        build_evidence_packet,
        run_nightly,
    )

    user = await _user(session)
    # Aunt Rosa already asked (pending model card).
    session.add(ReviewItem(
        user_id=user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Aunt Rosa", status="pending",
        payload={"label": "Aunt Rosa", "structure_kind": "people",
                 "confidence_word": "possible",
                 "evidence_refs": ["e1", "e2"]}))
    await session.commit()
    packet = build_evidence_packet([
        EvidenceItem("src-1", "Monthly call with Aunt Rosa on Sunday",
                     source_kind="calendar", subject_kind="self"),
        EvidenceItem("src-2", "Aunt Rosa called about the monthly call",
                     source_kind="email", subject_kind="self"),
    ], corrections=[{"kind": "people", "label": "Aunt Rosa",
                     "verdict": "pending"}])
    raw = json.dumps({"structures": [
        {"kind": "routine", "label": "Monthly call with Aunt Rosa",
         "status": "current", "confidence": "possible",
         "evidence": ["e0001", "e0002"]},
        {"kind": "routine", "label": "Sunday family call",
         "status": "current", "confidence": "likely",
         "evidence": ["e0001", "e0002"]},
    ]})
    result = await run_nightly(
        session, user.id, packet, FakeModelClient(raw), now=NOW)
    await session.commit()
    titles = [r.title for r in (await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == user.id,
            ReviewItem.status == "pending"))).scalars()]
    # Weak variant of an already-asked subject: accounted as demoted,
    # not a second card. Distinct likely subject still cards.
    assert "Monthly call with Aunt Rosa" not in titles
    assert any(d.get("reason") == "already_known_subject"
               for d in result["demoted"])
    assert "Sunday family call" in titles
