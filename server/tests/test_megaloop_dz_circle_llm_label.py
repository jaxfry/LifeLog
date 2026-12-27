"""DZ wrong-merge circle via LLM label (c27 p1 partial DB).

DO walled the mechanical shape ("Circle: lurker42, maya dev, priya n"
ratifying into one concept entity). c27 still ratified the same
circle by ~day 11, now LLM-labelled "lurker42, maya dev, priya n"
(no Circle: framing). The bypasses: the DO guard only fired for
kind == "person" with pattern.people, so cluster_only /
choose:recurring_context / wrong_kind converted the circle to a
non-circle kind and ratified the multi-person label as one
concept/household identity; a label-only enumeration (pattern lost
or model-layer card) ratified as one person; legacy ratified rows
were only repaired on re-ratify when the entity was a concept with
data.kind == person_circle.

Invariant: a multi-person label/structure can only ever ratify as a
person_circle grouping with distinct members, whatever label_source
(mechanical / llm / user) produced the label. Split undo preserved.
"""

import uuid

import pytest
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.models.kernel import Entity, Relation
from app.services.inference import (
    decide_structure,
    proposal_card,
    repair_ratified_circles,
)
from app.services.model_layer import decide_model_card
from app.services.structure_labelling import (
    LabellingResult,
    apply_labelling_result,
)

pytestmark = [pytest.mark.integration]

PEOPLE = ["name:lurker42", "name:maya dev", "name:priya n"]
LLM_LABEL = "lurker42, maya dev, priya n"


def _structure(owner_id, *, kind="person_circle", label=LLM_LABEL,
               pattern=None, state="proposed", label_source="llm",
               detector=None):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        label_source=label_source,
        existence_confidence=0.8, label_confidence=0.8,
        pattern=pattern if pattern is not None else {"people": PEOPLE},
        evidence_day_count=6, source_kinds=["calendar"],
        derivation_key=f"dz:{kind}:{uuid.uuid4().hex[:8]}",
        detector=detector or kind,
    )


async def _person(session, owner_id, name):
    entity = Entity(
        owner_user_id=owner_id, entity_type="person", name=name,
        canonical_key=name.casefold(), data={}, confidence=0.9)
    session.add(entity)
    await session.flush()
    return entity


# ------------------------------------------------- c27 shape: llm label

async def test_llm_labelled_circle_ratifies_as_distinct_grouping(
        session, mock_user):
    maya = await _person(session, mock_user.id, "Maya Dev")
    priya = await _person(session, mock_user.id, "Priya N")
    circle = _structure(mock_user.id, pattern={
        "people": PEOPLE,
        "model_labelling": {"kind": "person", "label_confidence": 0.8},
        "runner_up_kind": "person",
    })
    session.add(circle)
    await session.flush()

    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=circle.id,
                           decision="choose:person_circle")
    await session.flush()
    assert circle.state == "ratified"
    entity = await session.get(Entity, circle.entity_id)
    assert entity.entity_type == "person_circle"
    # The bare name list must not stand as one identity's name: the
    # grouping framing survives the LLM label.
    assert entity.name.startswith("Circle:")
    assert "maya dev" in entity.name
    assert entity.data["members"] == PEOPLE
    assert entity.data["members_distinct"] is True
    assert entity.data["identity_merge"] is False
    for member in (maya, priya):
        await session.refresh(member)
        assert member.is_superseded is False
    relations = list((await session.execute(select(Relation).where(
        Relation.predicate == "member_of",
        Relation.object_id == entity.id))).scalars())
    assert {maya.id, priya.id} <= {r.subject_id for r in relations}
    persons = list((await session.execute(select(Entity).where(
        Entity.owner_user_id == mock_user.id,
        Entity.entity_type == "person"))).scalars())
    assert not any("lurker" in (p.name or "") for p in persons)


@pytest.mark.parametrize("decision,value", [
    ("cluster_only", None),
    ("choose:recurring_context", None),
    ("choose:household", None),
    ("choose:person", None),
    ("wrong_kind", {"kind": "household"}),
    ("wrong_kind", {"kind": "person"}),
])
async def test_circle_cannot_convert_to_single_identity(
        session, mock_user, decision, value):
    circle = _structure(mock_user.id)
    session.add(circle)
    await session.flush()
    with pytest.raises(ValueError, match="explicit merge decision|person_circle"):
        await decide_structure(session, owner_user_id=mock_user.id,
                               structure_id=circle.id, decision=decision,
                               value=value)
    # Guard fires before any mutation: still the proposed circle.
    assert circle.kind == "person_circle"
    assert circle.state == "proposed"
    assert circle.entity_id is None


@pytest.mark.parametrize("label_source", ["mechanical", "llm", "user"])
async def test_label_only_multi_person_never_ratifies_as_person(
        session, mock_user, label_source):
    # Pattern people lost / never recorded: the label itself
    # enumerates three distinct people.
    bundled = _structure(mock_user.id, kind="person", pattern={},
                         label_source=label_source)
    session.add(bundled)
    await session.flush()
    with pytest.raises(ValueError, match="explicit merge decision|person_circle"):
        await decide_structure(session, owner_user_id=mock_user.id,
                               structure_id=bundled.id, decision="ratify")
    assert bundled.state == "proposed"
    assert bundled.entity_id is None


async def test_single_person_inverted_name_still_ratifies(
        session, mock_user):
    person = _structure(mock_user.id, kind="person", label="Dev, Maya",
                        pattern={"person": "name:maya dev"},
                        label_source="mechanical")
    session.add(person)
    await session.flush()
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=person.id, decision="ratify")
    entity = await session.get(Entity, person.entity_id)
    assert entity.entity_type == "person"


# ------------------------------------------------------- LLM label path

def test_labeller_cannot_strip_circle_framing_or_offer_person(mock_user):
    circle = _structure(mock_user.id, label="Circle: " + LLM_LABEL,
                        label_source="mechanical")
    applied = apply_labelling_result(circle, LabellingResult(
        kind="person", label=LLM_LABEL, label_confidence=0.85))
    assert applied is True
    assert circle.label.startswith("Circle:")
    assert circle.kind == "person_circle"
    assert (circle.pattern or {}).get("runner_up_kind") != "person"


def test_labeller_cannot_label_one_person_with_many_names(mock_user):
    person = _structure(mock_user.id, kind="person", label="Maya Dev",
                        pattern={"person": "name:maya dev"},
                        label_source="mechanical")
    applied = apply_labelling_result(person, LabellingResult(
        kind="person", label=LLM_LABEL, label_confidence=0.85))
    assert applied is False
    assert person.label == "Maya Dev"
    assert person.label_source == "mechanical"


def test_circle_card_offers_no_single_identity_choice(mock_user):
    circle = _structure(mock_user.id, pattern={
        "people": PEOPLE, "runner_up_kind": "person"})
    card = proposal_card(circle)
    choice_ids = [c["id"] for c in card["choices"]]
    assert "cluster_only" not in choice_ids
    assert "choose:person" not in choice_ids
    assert "choose:person_circle" in choice_ids
    assert card["identity_merge"] is False
    assert card["members"] == PEOPLE
    assert "stay separate" in card["claim_sentence"]
    from app.services.amendments import validate_proposal_card

    assert validate_proposal_card(card, consequential=True) == []


# --------------------------------------------------- legacy repair sweep

async def test_legacy_ratified_llm_circle_repaired(session, mock_user):
    maya = await _person(session, mock_user.id, "Maya Dev")
    legacy_entity = Entity(
        owner_user_id=mock_user.id, entity_type="concept", name=LLM_LABEL,
        canonical_key="lurker42 maya dev priya n",
        data={"source": "inferred_ratified", "kind": "recurring_context"},
        confidence=0.7)
    session.add(legacy_entity)
    await session.flush()
    circle = _structure(mock_user.id, kind="recurring_context",
                        state="ratified", detector="person_circle")
    circle.entity_id = legacy_entity.id
    session.add(circle)
    await session.flush()

    repaired = await repair_ratified_circles(session, mock_user.id)
    await session.flush()
    assert repaired == 1
    assert circle.kind == "person_circle"
    assert circle.state == "ratified"
    entity = await session.get(Entity, circle.entity_id)
    assert entity.entity_type == "person_circle"
    assert entity.name.startswith("Circle:")
    assert entity.data["members"] == PEOPLE
    assert entity.data["members_distinct"] is True
    assert entity.data["identity_merge"] is False
    await session.refresh(maya)
    assert maya.is_superseded is False
    relations = list((await session.execute(select(Relation).where(
        Relation.predicate == "member_of",
        Relation.subject_id == maya.id,
        Relation.object_id == entity.id))).scalars())
    assert relations
    # Idempotent: a second sweep repairs nothing.
    assert await repair_ratified_circles(session, mock_user.id) == 0


async def test_legacy_person_typed_projection_repaired(session, mock_user):
    legacy_entity = Entity(
        owner_user_id=mock_user.id, entity_type="person", name=LLM_LABEL,
        canonical_key="lurker42 maya dev priya n",
        data={"source": "inferred_ratified", "kind": "person"},
        confidence=0.7)
    session.add(legacy_entity)
    await session.flush()
    circle = _structure(mock_user.id, kind="person", state="ratified",
                        detector="person_circle")
    circle.entity_id = legacy_entity.id
    session.add(circle)
    await session.flush()

    assert await repair_ratified_circles(session, mock_user.id) == 1
    entity = await session.get(Entity, circle.entity_id)
    assert entity.entity_type == "person_circle"
    assert entity.data["identity_merge"] is False


async def test_split_members_undoes_legacy_ratified_circle(
        session, mock_user):
    maya = await _person(session, mock_user.id, "Maya Dev")
    legacy_entity = Entity(
        owner_user_id=mock_user.id, entity_type="concept", name=LLM_LABEL,
        canonical_key="lurker42 maya dev priya n",
        data={"source": "inferred_ratified", "kind": "recurring_context"},
        confidence=0.7)
    session.add(legacy_entity)
    await session.flush()
    circle = _structure(mock_user.id, kind="recurring_context",
                        state="ratified", detector="person_circle")
    circle.entity_id = legacy_entity.id
    session.add(circle)
    await session.flush()

    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=circle.id,
                           decision="split_members")
    await session.flush()
    assert circle.state == "proposed"
    assert circle.kind == "person_circle"
    assert circle.entity_id is None
    await session.refresh(legacy_entity)
    assert legacy_entity.is_superseded is True
    await session.refresh(maya)
    assert maya.is_superseded is False


# ------------------------------------------------------ model-layer card

async def test_model_card_multi_person_ratifies_as_circle(
        session, mock_user):
    maya = await _person(session, mock_user.id, "Maya Dev")
    item = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title=LLM_LABEL,
        payload={"structure_kind": "people", "label": LLM_LABEL,
                 "confidence_word": "likely"})
    session.add(item)
    await session.flush()
    result = await decide_model_card(session, item, "accept")
    await session.flush()
    structure = await session.get(
        InferredStructure, uuid.UUID(result["structure_id"]))
    assert structure.state == "ratified"
    assert structure.kind == "person_circle"
    entity = await session.get(Entity, structure.entity_id)
    assert entity is not None
    assert entity.entity_type == "person_circle"
    assert entity.data["identity_merge"] is False
    assert entity.data["members_distinct"] is True
    assert len(entity.data["members"]) == 3
    await session.refresh(maya)
    assert maya.is_superseded is False
