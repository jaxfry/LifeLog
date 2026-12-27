"""DK: confidence-gate collapse + inference proposal stack.

DISEASES-gates §1/§2/§8/§9 verdicts, pinned:
- one hedged-naming predicate (grounding + modality + reading floor);
  a clean S1 whose conclusion was dragged under 0.70 by invented
  authority multipliers names; 0.69 and unknown name exactly like
  0.70; measured weak / conditional / negated / ungrounded hold.
- inference proposals ranked + quality-gated: no 0.70/0.80 bar, no
  0.69 ceiling clamp, no below-0.35 deletion; holds are named and
  persisted; model labeller adjudicates before the quality gate.
- recall: anchors literal, attribute lookups need every term, event
  recall needs half; canonical abstention byte-identical.

Synthetic only. Enforcement (caps/quiet/consent/partitions/
suppression/ratification) is untouched and covered elsewhere.
"""

import uuid
from datetime import date, datetime

import pytest
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.services.amendments import (
    apply_evidence_ceilings,
    evidence_holds,
    propose_threshold_for,
)
from app.services.escalation import escalation_entries
from app.services.inference import (
    _proposed_or_candidate,
    proposal_quality_holds,
    surface_proposals,
)
from app.services.naming_gate import (
    hedged_nameable,
    naming_hold_reasons,
    proven_reading_confidence,
)
from app.services.recall_gate import assess_evidence, canonical_abstention
from app.services.structure_labelling import LabellingResult, labelling_request

# ---------------------------------------------------------------- naming


@pytest.mark.unit
def test_clean_s1_names_despite_conclusion_multipliers():
    # c7 shape: interpretation 0.78, conclusion 0.647 (0.83 authority).
    # The predicate has no conclusion input, so multipliers cannot kill it.
    assert hedged_nameable(
        title="Renew nursing licence payment", modality="reported",
        polarity="positive", interpretation_confidence=0.78)
    # The 0.69-vs-0.70 cliff is gone, and unknown names like both.
    for reading in (0.69, 0.70, 0.60, 0.50, None):
        assert hedged_nameable(
            title="Pay daycare invoice", modality="asserted",
            interpretation_confidence=reading), reading


@pytest.mark.unit
def test_weak_conditional_negated_ungrounded_still_held():
    base = dict(title="Submit form", modality="asserted",
                polarity="positive", interpretation_confidence=0.9)
    assert not hedged_nameable(**{**base, "interpretation_confidence": 0.49})
    assert not hedged_nameable(**{**base, "interpretation_confidence": 0.3})
    assert not hedged_nameable(**{**base, "modality": "possible"})
    assert not hedged_nameable(**{**base, "modality": "conditional"})
    assert not hedged_nameable(**{**base, "polarity": "negative"})
    assert not hedged_nameable(**{**base, "grounded": False})
    assert not hedged_nameable(**{**base, "grounding_score": 0.8})
    assert not hedged_nameable(**{**base, "flags": ["title_ungrounded"]})
    assert not hedged_nameable(title="  ")
    assert naming_hold_reasons(
        title="X", modality="uncertain",
        interpretation_confidence=0.2) == (
        "conditional_or_uncertain_modality", "weak_reading")


@pytest.mark.unit
def test_proven_reading_unknown_is_not_weak():
    # Known interpretation governs, even when weak.
    assert proven_reading_confidence(
        interpretation_confidence=0.4, stamped_conclusion=0.9) == 0.4
    # Conclusion at/above floor is a lower bound proving the reading.
    assert proven_reading_confidence(stamped_conclusion=0.65) == 0.65
    # 0.55 attribution-cap column / weak stamp prove nothing: unknown.
    assert proven_reading_confidence(column_conclusion=0.55) == 0.55
    assert proven_reading_confidence(column_conclusion=0.3) is None
    assert proven_reading_confidence() is None


def _entry_item(preview):
    item = ReviewItem(
        user_id=uuid.uuid4(), kind="source_obligation", status="pending",
        title="Track this obligation? Renew licence payment",
        consequential=True, confidence=0.647, payload={})
    previews = {item.id: {
        "title": "Renew licence payment", "due_date": "2027-01-05",
        "source_available": True, **preview}}
    return escalation_entries(
        [item], previews, now=datetime(2027, 1, 4, 12, 0),
        today=date(2027, 1, 4))


@pytest.mark.unit
def test_escalation_names_clean_s1_and_holds_weak_conditional_negated():
    clean = _entry_item({
        "interpretation_confidence": 0.78, "modality": "reported",
        "polarity": "positive", "confidence": 0.647})
    assert [e["title"] for e in clean] == ["Renew licence payment"]
    assert clean[0]["hedge"].startswith("Possible deadline (not confirmed)")
    # 0.69 / unknown name identically (no cliff).
    assert _entry_item({"interpretation_confidence": 0.69})
    assert _entry_item({"confidence_unknown": True})
    # Weak / conditional / negated hold.
    assert not _entry_item({"interpretation_confidence": 0.4})
    assert not _entry_item({
        "interpretation_confidence": 0.95, "modality": "possible"})
    assert not _entry_item({
        "interpretation_confidence": 0.95, "polarity": "negative"})


# ---------------------------------------------------------------- inference


@pytest.mark.unit
def test_no_ceiling_clamp_named_holds_instead():
    p, comp = apply_evidence_ceilings(
        0.99, kind="employment",
        provenance={"user_side_days": 0, "inbound_only_days": 14,
                    "shared_only": True, "automated_only": True},
        source_kind_count=1)
    assert p == 0.99  # unclamped: ranking score stays honest
    assert set(comp["evidence_holds"]) == {
        "single_source", "no_user_side_evidence", "inbound_only",
        "shared_attribution_only", "automated_sender_only"}
    assert evidence_holds(
        kind="routine",
        provenance={"user_side_days": 9, "inbound_only_days": 1},
        source_kind_count=3) == ()
    # One quality floor for every kind; no 0.70/0.80 split.
    assert propose_threshold_for("routine") == 0.40
    assert propose_threshold_for("employment") == 0.40


def _structure(owner, **over):
    base = dict(
        owner_user_id=owner, kind="project", label="Harbour Walk",
        state="proposed", existence_confidence=0.5,
        label_confidence=0.5, derivation_key=f"dk:{uuid.uuid4().hex}",
        detector="project", evidence_day_count=9,
        source_kinds=["capture", "activitywatch"],
        pattern={
            "label_quality": 0.45, "session_count": 9,
            "dow_histogram": {"0": 2, "1": 2, "2": 2, "3": 2, "4": 1},
            "weekday_fraction": 1.0,
            "kind_distribution": {"project": 0.5, "routine": 0.3},
            "runner_up_kind": "routine",
            "provenance": {"user_side_days": 8, "inbound_only_days": 1,
                           "source_kinds": ["capture"],
                           "one_sided": False},
        })
    base.update(over)
    return InferredStructure(**base)


@pytest.mark.unit
def test_quality_holds_persist_tentative_never_delete():
    owner = uuid.uuid4()
    weak_label = _structure(owner, pattern={"label_quality": 0.2})
    assert proposal_quality_holds(weak_label) == ("label_below_floor",)
    assert _proposed_or_candidate(0.9, weak_label.pattern, weak_label) \
        == "candidate"  # tentative + recoverable, not withdrawn
    descriptive = _structure(
        owner, pattern={"label_quality": 0.2, "descriptive_only": True})
    assert "descriptive_only" in proposal_quality_holds(descriptive)
    # Weak-but-real (0.35..0.55) proposes ranked; merge twin proposes.
    ok = _structure(owner)
    assert proposal_quality_holds(ok) == ()
    assert _proposed_or_candidate(0.45, ok.pattern, ok) == "proposed"
    # Consequential identity on inbound-only evidence: named hold,
    # tentative, never asked. Same hold on a routine is only
    # counter-evidence on a ranked card.
    inbound_job = _structure(owner, kind="employment", pattern={
        "label_quality": 0.7, "evidence_holds": ["inbound_only"]})
    assert "inbound_only" in proposal_quality_holds(inbound_job)
    assert _proposed_or_candidate(
        0.9, inbound_job.pattern, inbound_job) == "candidate"
    inbound_routine = _structure(owner, kind="routine", pattern={
        "label_quality": 0.7, "evidence_holds": ["inbound_only"]})
    assert proposal_quality_holds(inbound_routine) == ()
    # Labeller sees weak-label proposals (adjudication before gate),
    # but never sensitive or user-named ones.
    assert labelling_request(weak_label) is not None
    sensitive = _structure(owner, pattern={
        "label_quality": 0.2, "sensitive_category": "health"})
    assert labelling_request(sensitive) is None
    assert labelling_request(_structure(owner, label_source="user")) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_proposals_ranked_no_silent_deletion(session, mock_user):
    # Below every old bar (existence 0.45 < 0.70, label quality
    # 0.45 < 0.55) yet askable in rank order; descriptive-only held
    # with a persisted reason; nothing deleted or withdrawn.
    high = _structure(
        mock_user.id, kind="employment", label="Acme",
        existence_confidence=0.9, label_confidence=0.6,
        pattern={**_structure(mock_user.id).pattern,
                 "label_quality": 0.6,
                 "kind_distribution": {"employment": 0.6, "client": 0.3},
                 "runner_up_kind": "client"})
    low = _structure(mock_user.id, label="Harbour Walk")
    held = _structure(
        mock_user.id, label="Weekday pattern",
        existence_confidence=0.95, label_confidence=0.9,
        pattern={**_structure(mock_user.id).pattern,
                 "descriptive_only": True, "label_quality": 0.2})
    session.add_all([low, held, high])
    await session.commit()

    await surface_proposals(session, mock_user.id)
    await session.commit()

    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "inferred_structure",
        ReviewItem.status == "pending"))).scalars())
    carded = {c.source_id for c in cards}
    assert high.id in carded  # top rank surfaces first
    assert held.id not in carded
    rows = {s.id: s for s in (await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == mock_user.id))).scalars()}
    assert set(rows) == {high.id, low.id, held.id}  # no deletion
    assert all(s.state == "proposed" for s in rows.values())
    assert set(rows[held.id].pattern["proposal_holds"]) == {
        "descriptive_only", "label_below_floor"}
    assert rows[held.id].existence_confidence == 0.95  # no 0.69 clamp


@pytest.mark.asyncio
@pytest.mark.integration
async def test_labeller_lifts_weak_label_hold(session, mock_user):
    weak = _structure(
        mock_user.id, label="Bring", existence_confidence=0.8,
        label_confidence=0.3,
        pattern={**_structure(mock_user.id).pattern, "label_quality": 0.2})
    session.add(weak)
    await session.commit()

    async def fake(request):
        return LabellingResult(
            kind="project", label="Harbour Cleanup Crew",
            label_confidence=0.85, rationale="recurring crew")

    await surface_proposals(session, mock_user.id, labeller=fake)
    await session.commit()
    await session.refresh(weak)
    assert weak.label == "Harbour Cleanup Crew"
    assert weak.label_source == "llm"
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "inferred_structure"))).scalars())
    assert [c.source_id for c in cards] == [weak.id]


# ---------------------------------------------------------------- recall


@pytest.mark.unit
def test_recall_event_paraphrase_passes_attribute_lookup_holds():
    # Former false-abstains: half the terms paraphrased away.
    assert assess_evidence(
        "What did I buy for the kitchen?",
        ["Purchased a cast iron pan for cooking."]).passed
    assert assess_evidence(
        "Where did I park my car?",
        ["Left the vehicle in the north garage, level 2."]).passed
    # Attribute lookups still need every term.
    assert not assess_evidence(
        "What is my passport number?",
        ["Photo of my passport on the desk."]).passed
    assert not assess_evidence(
        "When is my dentist appointment?",
        ["Dentist office called."]).passed
    assert assess_evidence(
        "When is my dentist appointment?",
        ["Dental clinic visit booked for Tuesday 9am."]).passed
    # Anchors stay literal; direction reversal still vetoes.
    assert not assess_evidence(
        "What did Maya say about Toronto?",
        ["Maya said Vancouver rent is brutal."]).passed
    assert not assess_evidence(
        "What did I promise Maya?",
        ["Maya promised me she would send the budget."]).passed


@pytest.mark.unit
def test_canonical_abstention_byte_identical():
    assert canonical_abstention("What did I promise Maya about Toronto?") == (
        "I don't have a record of that. I searched your saved records "
        "in this scope and nothing there answers this. "
        "If you capture it, I'll remember it for next time.")
