"""EC proposal precision: junk never carded (c28 model-on evidence).

c28 proposed precision .125/.105/.154/.156 (207 proposals, 28 matched)
was dominated not by structure inference but by duplicate assertion
surfaces: 51 obligation_extraction_uncertain cards (redaction-made
uncertainty, per-capture duplicates, already-tracked deadlines), 35
ask_pipeline echoes of structure cards (17 stale-pending in p1), and
merge pairs carded twice under order-dependent pair kinds. These
tests pin the quality gates; uncapped ranked generation stays --
every candidate passing the gate is still generated. Synthetic only.
"""

import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.services.ask_generation import (
    _withdraw_stale_asks,
    generate_ask_candidates,
)
from app.services.merge_adjudication import _card, structure_candidate_pairs
from app.services.model_layer import MergeVerdict
from app.services.obligation_extraction import (
    ExtractionProposal,
    gate_proposals,
    surface_uncertain_cards,
)

JAN4 = datetime(2027, 1, 4, 12, 0)  # Monday
SOURCE = (
    "Reminder: Finish Calculus problem set 1 is due 2027-01-07 "
    "(Thursday). Please plan accordingly.\n"
    "Reminder: Submit Physics lab report 1 is due 2027-01-09 "
    "(Saturday). Please plan accordingly.\n"
)


def _redacted(**kw) -> ExtractionProposal:
    base = {
        "title": "Finish Calculus problem set 1", "status": "active",
        "date_phrase": "[phone] (Thursday)",
        "date_candidates": ["2027-01-07"], "uncertain": False,
        "quote": "Finish Calculus problem set 1 is due [phone] "
                 "(Thursday). Please plan accordingly.",
        "responsible_party": "self", "confidence": "certain",
    }
    return ExtractionProposal(**{**base, **kw})


@pytest.mark.unit
def test_redaction_placeholder_quote_grounds_and_commits() -> None:
    gated = gate_proposals([_redacted()], source_text=SOURCE,
                           observed_at=JAN4,
                           timezone_name="America/Vancouver")
    assert gated[0].disposition == "commit"
    assert gated[0].committed_due_date == "2027-01-07"


@pytest.mark.unit
def test_obscured_uncertainty_resolved_by_gate_commits() -> None:
    gated = gate_proposals([_redacted(
        status="uncertain", uncertain=True, confidence="likely",
        flag_reason="Date phrase is obscured/ambiguous "
                    "('[phone] (Thursday)'); no readable date")],
        source_text=SOURCE, observed_at=JAN4,
        timezone_name="America/Vancouver")
    assert gated[0].disposition == "commit"
    assert "redaction_uncertainty_resolved_by_gate" in gated[0].flags


@pytest.mark.unit
def test_obscured_uncertainty_still_cards_when_unsettled() -> None:
    # Rival candidate the resolver does not settle: real uncertainty.
    gated = gate_proposals([_redacted(
        status="uncertain", uncertain=True, confidence="likely",
        date_candidates=["2027-01-14"],
        flag_reason="Date phrase is obscured ('[phone]')")],
        source_text=SOURCE, observed_at=JAN4,
        timezone_name="America/Vancouver")
    assert gated[0].disposition == "card_uncertain"
    # Hallucinated quote with a placeholder still never grounds.
    gated = gate_proposals([_redacted(
        quote="Invented obligation is due [phone] (Thursday).")],
        source_text=SOURCE, observed_at=JAN4,
        timezone_name="America/Vancouver")
    assert gated[0].disposition == "card_uncertain"
    assert "ungrounded_quote" in gated[0].flags


def _uncertain(title="Course selection", candidates=("2027-01-18",
                                                      "2027-01-20")):
    return gate_proposals([ExtractionProposal(
        title=title, status="uncertain", uncertain=True,
        date_phrase="Jan 18", date_candidates=list(candidates),
        quote=f"{title} Jan 18 or Jan 20",
        flag_reason="two sources disagree",
        responsible_party="self", confidence="possible")],
        source_text=f"{title} Jan 18 or Jan 20", observed_at=JAN4,
        timezone_name="America/Vancouver")


@pytest.mark.asyncio
async def test_uncertain_card_once_per_obligation_not_per_capture(
        session, mock_user) -> None:
    first = await surface_uncertain_cards(
        session, mock_user.id, _uncertain(), capture_id=uuid.uuid4())
    second = await surface_uncertain_cards(
        session, mock_user.id, _uncertain(), capture_id=uuid.uuid4())
    await session.commit()
    assert len(first) == 1 and second == []


@pytest.mark.asyncio
async def test_uncertain_card_skipped_when_already_tracked(
        session, mock_user) -> None:
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Course selection",
        status="planned", data={"due_date": "2027-01-18"}))
    await session.flush()
    assert await surface_uncertain_cards(
        session, mock_user.id, _uncertain()) == []
    # A genuinely untracked uncertain obligation still cards (no cap).
    cards = await surface_uncertain_cards(
        session, mock_user.id, _uncertain("Library renewal"))
    assert len(cards) == 1


def _structure(owner_id, label, *, kind="project", state="candidate",
               label_confidence=0.8, pattern=None, detector="project"):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=0.8, label_confidence=label_confidence,
        derivation_key=f"ec:{uuid.uuid4().hex[:12]}", detector=detector,
        evidence_day_count=5, source_kinds=["calendar", "note"],
        pattern=pattern or {})


@pytest.mark.asyncio
async def test_ask_gate_below_floor_carded_and_duplicate_abstain(
        session, mock_user) -> None:
    good = _structure(mock_user.id, "Harbour Robotics")
    carded = _structure(mock_user.id, "Coding Club", state="proposed")
    dupe = _structure(mock_user.id, "Harbour Robotics", kind="project")
    session.add_all([
        good, carded, dupe,
        _structure(mock_user.id, "Bus Ride", label_confidence=0.1,
                   pattern={"evidence_holds": ["label_below_floor"]}),
        _structure(mock_user.id, "Place F1EF", kind="place",
                   label_confidence=0.4),
        _structure(mock_user.id,
                   "Mon/Tue 7:00-8:00 · Place F1EF · alder",
                   kind="routine", label_confidence=0.4,
                   pattern={"evidence_holds": ["descriptive_only"]}),
    ])
    await session.flush()
    session.add(ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=uuid.uuid4(),
        title="Coding Club", status="pending",
        payload={"structure_id": str(carded.id)}))
    await session.flush()
    candidates, abstained = await generate_ask_candidates(
        session, mock_user.id, now=JAN4)
    assert [c.claim for c in candidates] == [
        "Harbour Robotics is a real project in your life"]
    assert abstained["structure_label_below_floor"] == 3
    assert abstained["structure_already_carded"] == 1
    assert abstained["structure_duplicate_label"] == 1


@pytest.mark.asyncio
async def test_stale_ask_withdrawn_not_decided(session, mock_user) -> None:
    ratified = _structure(mock_user.id, "Robot Arm Main",
                          state="ratified")
    live = _structure(mock_user.id, "Harbour Robotics")
    session.add_all([ratified, live])
    await session.flush()
    stale = ReviewItem(
        user_id=mock_user.id, kind="ask_pipeline",
        source_type="ask_pipeline", source_id=uuid.uuid4(),
        title="Robot Arm Main is a real project in your life",
        status="pending",
        payload={"candidate_id": f"structure:{ratified.id}"})
    fresh = ReviewItem(
        user_id=mock_user.id, kind="ask_pipeline",
        source_type="ask_pipeline", source_id=uuid.uuid4(),
        title="Harbour Robotics is a real project in your life",
        status="pending",
        payload={"candidate_id": f"structure:{live.id}"})
    session.add_all([stale, fresh])
    await session.flush()
    assert await _withdraw_stale_asks(session, mock_user.id, now=JAN4) == 1
    await session.refresh(stale)
    await session.refresh(fresh)
    assert stale.status == "dismissed"
    assert stale.payload["withdrawn"]["by"] == "system_not_user"
    assert fresh.status == "pending"  # silence ratifies/rejects nothing


@pytest.mark.asyncio
async def test_merge_pair_kind_order_independent_and_one_card(
        session, mock_user) -> None:
    routine = _structure(mock_user.id, "Coding Club", kind="routine",
                         state="proposed", detector="routine")
    project = _structure(mock_user.id, "Coding Club", kind="project",
                         state="proposed", detector="project")
    session.add_all([routine, project])
    await session.flush()
    routine.pattern = {"merge_candidate": {
        "with_structure_id": str(project.id),
        "reason": "routine_phrase_echoes_project", "similarity": 0.8}}
    session.add(routine)
    await session.flush()
    pairs = await structure_candidate_pairs(session, mock_user.id)
    keys = [k for k, _pair, _records in pairs]
    assert len(keys) == 1 and keys[0].startswith("structure:")

    verdict = MergeVerdict(
        pair_id="pair-x", pair_kind="structure", verdict="same",
        confidence="likely", status="current", evidence_refs=[],
        source_refs=[], note="", pair={})
    payload = {"pair_kind": "structure", "left_id": str(routine.id),
               "right_id": str(project.id),
               "left_label": "Coding Club", "right_label": "Coding Club"}
    # Life-area duplicate path carded the pair first (c28 Sunshine).
    session.add(ReviewItem(
        user_id=mock_user.id, kind="structure_merge",
        source_type="life_area_duplicate", source_id=uuid.uuid4(),
        title='Are the two "Coding Club" areas the same?',
        status="pending", payload=dict(payload)))
    await session.flush()
    item = await _card(
        session, mock_user.id, kind="structure_merge", key=keys[0],
        title='Are "Coding Club" and "Coding Club" the same?',
        summary="same", payload=payload,
        choices=[{"id": "accept", "label": "Merge"}],
        model_snapshot={}, verdict=verdict, now=JAN4)
    assert item is None
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "structure_merge"))).scalars())
    assert len(cards) == 1
