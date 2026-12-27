"""DO wrong-merge wall (panel c24 R01/R15).

Measured: wrong merges 1/1 typical -- a ratified person-circle
("Circle: lurker42, maya dev, priya n" / "Circle: fatima hassan,
j whitfield, lurker42") projected into ONE concept entity carrying
two distinct GT people. Ratifying a structure is not a merge
decision: people/circle identity merges require an explicit user
merge decision or exact identity; similarity / co-membership only
proposes a merge card. Split/undo must restore distinctness.
"""

import uuid

import pytest
from sqlmodel import select

from app.models.inference import InferredStructure, MembershipAssignment
from app.models.kernel import Entity, Relation
from app.services.inference import (
    _person_identities,
    decide_structure,
    proposal_card,
)
from app.services.kernel import merge_entities
from app.services.merge_adjudication import structure_candidate_pairs

pytestmark = [pytest.mark.integration]


def _structure(owner_id, *, kind, label, pattern=None, state="proposed"):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=0.7, label_confidence=0.5,
        pattern=pattern or {}, evidence_day_count=5,
        source_kinds=["calendar"],
        derivation_key=f"do:{kind}:{uuid.uuid4().hex[:8]}",
        detector=kind,
    )


async def _person_entity(session, owner_id, name):
    entity = Entity(
        owner_user_id=owner_id, entity_type="person", name=name,
        canonical_key=name.casefold(), data={}, confidence=0.9)
    session.add(entity)
    await session.flush()
    return entity


# ---------------------------------------------------------- identity joins

def test_similarity_never_joins_person_identities():
    # Initial-unique and bare-name-to-email are similarity, not exact
    # identity: F. Hassan may be Farah, not Fatima.
    ids = _person_identities({"F. Hassan", "Fatima Hassan"})
    assert ids["F. Hassan"] != ids["Fatima Hassan"]
    ids = _person_identities({"Fatima Hassan", "fatima hassan@x.example"})
    assert ids["Fatima Hassan"] != ids["fatima hassan@x.example"]
    # Exact identity still joins (case/space variants of one name,
    # the same email).
    ids = _person_identities({"Fatima Hassan", "fatima  hassan"})
    assert ids["Fatima Hassan"] == ids["fatima  hassan"]
    ids = _person_identities({"Fatima@x.example", "fatima@x.example"})
    assert ids["Fatima@x.example"] == ids["fatima@x.example"]


async def test_similar_people_propose_merge_pair_not_merge(session, mock_user):
    a = _structure(mock_user.id, kind="person", label="F Hassan",
                   pattern={"person": "name:f hassan",
                            "person_forms": ["F. Hassan"]})
    b = _structure(mock_user.id, kind="person", label="Fatima Hassan",
                   pattern={"person": "name:fatima hassan",
                            "person_forms": ["Fatima Hassan"]})
    session.add_all([a, b])
    await session.flush()
    pairs = await structure_candidate_pairs(session, mock_user.id)
    assert any({str(a.id), str(b.id)} == {str(x.id), str(y.id)}
               for _k, _p, (x, y) in pairs)
    # Nothing merged by proposing the pair.
    assert a.state == b.state == "proposed"
    assert a.entity_id is None and b.entity_id is None


# ---------------------------------------------------------- circle ratify

async def test_ratified_circle_keeps_members_distinct(session, mock_user):
    maya = await _person_entity(session, mock_user.id, "Maya Dev")
    priya = await _person_entity(session, mock_user.id, "Priya N")
    circle = _structure(
        mock_user.id, kind="person_circle",
        label="Circle: lurker42, maya dev, priya n",
        pattern={"people": ["name:lurker42", "name:maya dev",
                            "name:priya n"]})
    session.add(circle)
    await session.flush()

    card = proposal_card(circle)
    assert card["identity_merge"] is False
    assert "stay separate" in card["claim_sentence"]

    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=circle.id, decision="ratify")
    await session.flush()
    entity = await session.get(Entity, circle.entity_id)
    # A circle is its own kind, never a concept/person carrying the
    # members' identities as one merged person.
    assert entity.entity_type == "person_circle"
    assert entity.data["identity_merge"] is False
    assert entity.data["members"] == [
        "name:lurker42", "name:maya dev", "name:priya n"]
    # Members untouched: not superseded, not merged into the circle.
    for member in (maya, priya):
        await session.refresh(member)
        assert member.is_superseded is False
        assert member.superseded_by is None
    # Exact existing members link member_of; no person entity is
    # minted for the unknown handle.
    relations = list((await session.execute(select(Relation).where(
        Relation.predicate == "member_of",
        Relation.object_id == entity.id))).scalars())
    # (plus the pre-existing self member_of relation)
    assert {maya.id, priya.id} <= {r.subject_id for r in relations}
    people = list((await session.execute(select(Entity).where(
        Entity.owner_user_id == mock_user.id,
        Entity.entity_type == "person"))).scalars())
    # (plus the self entity; no lurker42 person was minted)
    assert {maya.id, priya.id} <= {p.id for p in people}
    assert not any("lurker" in (p.name or "") for p in people)


async def test_legacy_concept_circle_repaired_on_reratify(session, mock_user):
    legacy = Entity(
        owner_user_id=mock_user.id, entity_type="concept",
        name="Circle: fatima hassan, j whitfield, lurker42",
        canonical_key="circle fatima hassan j whitfield lurker42",
        data={"source": "inferred_ratified", "kind": "person_circle"},
        confidence=0.6)
    session.add(legacy)
    await session.flush()
    circle = _structure(
        mock_user.id, kind="person_circle", label=legacy.name,
        pattern={"people": ["name:fatima hassan", "name:j whitfield",
                            "name:lurker42"]})
    circle.entity_id = legacy.id
    session.add(circle)
    await session.flush()
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=circle.id, decision="ratify")
    await session.refresh(legacy)
    assert legacy.entity_type == "person_circle"
    assert legacy.data["identity_merge"] is False


async def test_person_structure_carrying_two_people_cannot_ratify(
        session, mock_user):
    bundled = _structure(
        mock_user.id, kind="person", label="Maya Dev",
        pattern={"people": ["name:maya dev", "name:priya n"]})
    session.add(bundled)
    await session.flush()
    with pytest.raises(ValueError, match="explicit merge decision"):
        await decide_structure(session, owner_user_id=mock_user.id,
                               structure_id=bundled.id, decision="ratify")
    assert bundled.state == "proposed"
    assert bundled.entity_id is None


# ---------------------------------------------------------- merge guards

async def test_kernel_person_merge_needs_user_decision_or_exact(
        session, mock_user):
    a = await _person_entity(session, mock_user.id, "Fatima Hassan")
    b = await _person_entity(session, mock_user.id, "F Hassan")
    with pytest.raises(ValueError, match="explicit user merge decision"):
        await merge_entities(session, survivor_id=a.id, merged_id=b.id)
    await session.refresh(b)
    assert b.is_superseded is False
    # Explicit owner decision merges; exact identity needs none.
    await merge_entities(session, survivor_id=a.id, merged_id=b.id,
                         decided_by_user_id=mock_user.id)
    await session.refresh(b)
    assert b.is_superseded is True
    c = await _person_entity(session, mock_user.id, "Fatima Hassan")
    d = await _person_entity(session, mock_user.id, "Fatima Hassan")
    await merge_entities(session, survivor_id=c.id, merged_id=d.id)
    await session.refresh(d)
    assert d.is_superseded is True


async def test_circle_person_structure_merge_needs_explicit_flag(
        session, mock_user):
    circle = _structure(mock_user.id, kind="person_circle",
                        label="Circle: maya dev, priya n, samp",
                        pattern={"people": ["name:maya dev",
                                            "name:priya n", "name:samp"]})
    person = _structure(mock_user.id, kind="person", label="Maya Dev",
                        pattern={"person": "name:maya dev"})
    session.add_all([circle, person])
    await session.flush()
    with pytest.raises(ValueError, match="explicit"):
        await decide_structure(
            session, owner_user_id=mock_user.id, structure_id=person.id,
            decision="merge", value={"into_structure_id": str(circle.id)})
    assert person.state == "proposed"


# ---------------------------------------------------------- split / undo

async def test_split_members_undoes_circle_ratification(session, mock_user):
    maya = await _person_entity(session, mock_user.id, "Maya Dev")
    circle = _structure(
        mock_user.id, kind="person_circle",
        label="Circle: lurker42, maya dev, priya n",
        pattern={"people": ["name:lurker42", "name:maya dev",
                            "name:priya n"]})
    session.add(circle)
    await session.flush()
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=circle.id, decision="ratify")
    circle_entity_id = circle.entity_id
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=circle.id,
                           decision="split_members")
    await session.flush()
    assert circle.state == "proposed"
    assert circle.entity_id is None
    entity = await session.get(Entity, circle_entity_id)
    assert entity.is_superseded is True
    await session.refresh(maya)
    assert maya.is_superseded is False
    live = list((await session.execute(select(Relation).where(
        Relation.predicate == "member_of",
        Relation.object_id == circle_entity_id,
        Relation.is_superseded.is_(False)))).scalars())
    assert live == []


async def test_unmerge_restores_merged_person_structure(session, mock_user):
    survivor = _structure(mock_user.id, kind="person", label="Fatima Hassan",
                          pattern={"person": "name:fatima hassan"})
    weaker = _structure(mock_user.id, kind="person", label="F Hassan",
                        pattern={"person": "name:f hassan"})
    session.add_all([survivor, weaker])
    await session.flush()
    target = uuid.uuid4()
    from datetime import datetime
    session.add(MembershipAssignment(
        owner_user_id=mock_user.id, structure_id=weaker.id,
        target_type="event", target_id=target,
        start_time=datetime(2027, 1, 5, 10), end_time=datetime(2027, 1, 5, 11),
        p=0.9, band="certain", origin="inferred", method="inference",
        derivation_key=f"do:m:{target}"))
    await session.flush()
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=weaker.id,
        decision="merge", value={"into_structure_id": str(survivor.id)})
    assert weaker.state == "merged"
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=weaker.id, decision="unmerge")
    await session.flush()
    assert weaker.state == "proposed"
    assert weaker.superseded_by is None
    rows = list((await session.execute(select(MembershipAssignment).where(
        MembershipAssignment.target_id == target))).scalars())
    assert [(r.structure_id, r.band) for r in rows] == [(weaker.id, "certain")]
    # Known-different: the pair is not re-proposed as a merge.
    pairs = await structure_candidate_pairs(session, mock_user.id)
    assert not any({str(survivor.id), str(weaker.id)}
                   == {str(x.id), str(y.id)} for _k, _p, (x, y) in pairs)
