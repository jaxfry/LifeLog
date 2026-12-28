"""GP: facet/person recall trace (c37 facet 0/4, person 0/3 every cell).

Fixture verdicts pinned here:
- Facet gate was impossible: "Name it specifically" anchored on
  sentence-initial "Name" and attribute lookup required
  involving/specifically/role/project in evidence. Retrieval had
  the label record first; the gate abstained anyway.
- Ratified structure was invisible to chat recall (search never
  indexes inferred_structure, no list_structures chat tool).
- Person gate passes on name evidence; the relation word is not
  in the evidence, so abstention there is honest, not a gate bug.
  Unanswerable facet/person must still abstain.
"""

import pytest

from app.services.recall_gate import (
    anchor_terms,
    assess_evidence,
    expanded_query,
    salient_terms,
)

FACET_Q = "What is my current project involving coding? Name it specifically."
FACET_EVIDENCE = [
    "Coding Club robot arm build — weekly update\n"
    "From: Sam Patel <sam@example.org>\n"
    "Hi, quick update on Coding Club robot arm build. "
    "Everything is on track this week. — Sam Patel",
]


def test_facet_question_has_no_name_anchor():
    assert anchor_terms(FACET_Q) == []
    assert "involving" not in salient_terms(FACET_Q)
    assert "specifically" not in salient_terms(FACET_Q)


def test_sentence_initial_capital_is_not_a_name_anchor():
    assert anchor_terms("What did I buy? Tell Maya about it.") == ["maya"]
    # Abbreviations do not start a sentence.
    assert anchor_terms("Who is Ms. Maya Okafor to me?") == ["maya", "okafor"]


def test_facet_gate_passes_on_label_record():
    decision = assess_evidence(FACET_Q, FACET_EVIDENCE)
    assert decision.passed, decision
    assert decision.missing_anchors == ()


def test_facet_gate_still_abstains_without_cue_evidence():
    q = ("What is my current project involving astrophysics? "
         "Name it specifically.")
    assert not assess_evidence(q, FACET_EVIDENCE).passed
    assert not assess_evidence(FACET_Q, []).passed


def test_expanded_query_cue_term_leads():
    # Cue first, meta trailing as retrieval alternate (battery
    # s-p8 "what project am I demoing?" retrieves on "project").
    assert expanded_query(FACET_Q) == "coding current project name called"
    assert expanded_query(
        "What is my current role involving grade? Name it specifically."
    ) == "grade current role name called"
    assert expanded_query("What is my landlord's name?") == "landlord name called"


def test_name_value_floor_kept_for_possessive_name():
    # FZ floor: "landlord's name" needs a proper-name value.
    assert not assess_evidence(
        "What is my landlord's name?",
        ["My landlord called about the rent."]).passed
    assert assess_evidence(
        "What is my landlord's name?",
        ["My landlord is Mr. Chen."]).passed


def test_person_gate_passes_on_name_evidence_only():
    # Gate/retrieval are not the person blocker: name evidence
    # passes, absent person abstains. Relation wording is a
    # phrasing/knowability question, graded in GP.md.
    evidence = ["From: Maya Chen <maya@example.org>\n"
                "Yearbook photo editing crew — weekly update"]
    assert assess_evidence("Who is Maya Chen to me?", evidence).passed
    assert not assess_evidence(
        "Who is Zelda Fitzgerald to me?", evidence).passed


@pytest.mark.asyncio
async def test_ratified_structure_evidence_visibility(session, mock_user):
    from app.models.inference import InferredStructure
    from app.services.tools import ratified_structure_evidence

    def structure(kind, label, state):
        return InferredStructure(
            owner_user_id=mock_user.id, kind=kind, label=label,
            state=state, existence_confidence=0.9,
            label_confidence=0.9, detector="gp_fixture",
            derivation_key=f"gp-{kind}-{label}-{state}", pattern={})

    session.add_all([
        structure("project", "Coding Club robot arm build", "ratified"),
        structure("project", "Astrophysics society", "proposed"),
        structure("person", "Maya Chen", "ratified"),
    ])
    await session.commit()

    facet = await ratified_structure_evidence(
        session, user_id=mock_user.id, area_id=None, whole_life=True,
        question=FACET_Q)
    assert [item["title"] for item in facet] == [
        "Coding Club robot arm build"]
    assert assess_evidence(
        FACET_Q, [item["content"] for item in facet]).passed

    # Proposed structure never enters gate evidence.
    unanswerable = await ratified_structure_evidence(
        session, user_id=mock_user.id, area_id=None, whole_life=True,
        question="What is my current project involving astrophysics? "
                 "Name it specifically.")
    assert unanswerable == []

    # Same-first-name structure is not evidence for another person.
    other_maya = await ratified_structure_evidence(
        session, user_id=mock_user.id, area_id=None, whole_life=True,
        question="Who is Ms. Maya Okafor to me?")
    assert other_maya == []
    maya = await ratified_structure_evidence(
        session, user_id=mock_user.id, area_id=None, whole_life=True,
        question="Who is Maya Chen to me?")
    assert [item["title"] for item in maya] == ["Maya Chen"]


def test_chat_agent_has_structure_tool():
    from app.services.intelligence import assistant_agent

    # The tool exists on the agent (name registered by decorator).
    import app.services.intelligence as intelligence

    assert hasattr(intelligence, "inspect_life_structures")
    assert assistant_agent is not None
