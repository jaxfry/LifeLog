"""FG aged c32 longitudinal identity defects. Synthetic only.

1. Ratified model-layer routine immortal at day90 (NULL evidence
   clock, detector twin decays instead).
2. Rejected decoy re-proposed under a new detector identity.
3. Cancelled obligation named/counted overdue after closure.
"""

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure, UserConstraint
from app.services.escalation import provisional_entries_for_items
from app.services.inbox import review_source_obligation_claim
from app.services.inference import Candidate, _suppression_for, run_inference
from app.services.inference_wiring import brief_structure_payload
from app.services.model_layer import decide_model_card
from app.services.subject_identity import subject_match

DAY0 = datetime(2027, 1, 4, 8, 0)


def day(n):
    return DAY0 + timedelta(days=n)


@pytest.mark.unit
def test_subject_match_restatements_and_neighbours():
    assert subject_match("Pottery Class",
                         "Weekly pottery class at Kiln House")
    assert subject_match("Basket Weaving", "Basket weaving society")
    assert subject_match("Birdwatching League",
                         "Birdwatching League society")
    assert subject_match(
        "Please submit the harborview grant report by 2027-01-16. This",
        "harborview grant report")
    assert subject_match("Chess Club", "Chess club")
    # Neighbours: shared word is not identity.
    assert not subject_match("Chess Club", "Chess tournament")
    assert not subject_match("Basket Weaving", "Basket making")
    assert not subject_match("Pottery Class", "Pottery")
    assert not subject_match("", "Basket Weaving")


def _structure(owner, label, kind="project", state="proposed", **kw):
    return InferredStructure(
        owner_user_id=owner, kind=kind, label=label,
        derivation_key=kw.pop("derivation_key", f"test:{uuid.uuid4()}"),
        detector=kw.pop("detector", "project"), detector_version=1,
        state=state, **kw)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_model_accept_stamps_evidence_clock(session, mock_user):
    item = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Chess club",
        payload={"label": "Chess club", "structure_kind": "project",
                 "confidence_word": "certain", "source_refs": []},
        created_at=day(11), updated_at=day(11))
    session.add(item)
    await session.commit()
    result = await decide_model_card(session, item, "accept")
    await session.commit()
    structure = await session.get(
        InferredStructure, uuid.UUID(result["structure_id"]))
    assert structure.state == "ratified"
    # Card-creation time, not a fresh now that restarts silence.
    assert structure.last_evidence_at == day(11)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ratified_routine_decays_twin_merges_ask_surfaces(
        session, mock_user):
    # Aged shape: ratified model row, NULL clock, evidence stopped
    # day10, ratified day11; detector twin minted later, dormant.
    keeper = _structure(
        mock_user.id, "Weekly pottery class at Kiln House",
        state="ratified", detector="model_layer", label_source="user",
        existence_confidence=0.75, last_evidence_at=None,
        pattern={"was_ratified": True,
                 "ratified_at": day(11).isoformat(),
                 "ratified_via": "model_layer_card"},
        created_at=day(11), updated_at=day(11))
    twin = _structure(
        mock_user.id, "Pottery Class", state="dormant",
        existence_confidence=0.49, last_evidence_at=day(10),
        evidence_day_count=5, pattern={"ended_likely": True},
        created_at=day(45), updated_at=day(45))
    live = _structure(
        mock_user.id, "Robotics build team", state="ratified",
        detector="model_layer", label_source="user",
        existence_confidence=0.9, last_evidence_at=day(88),
        pattern={"was_ratified": True,
                 "ratified_at": day(11).isoformat()},
        created_at=day(11), updated_at=day(88))
    session.add_all([keeper, twin, live])
    await session.commit()

    result = await run_inference(
        session, owner_user_id=mock_user.id, reference_time=day(90))
    await session.commit()
    await session.refresh(keeper)
    await session.refresh(twin)
    await session.refresh(live)
    # Twin merged into the ratified keeper; its clock transferred.
    assert twin.state == "merged" and twin.superseded_by == keeper.id
    assert keeper.last_evidence_at == day(10)
    # Honest decay: dormant, not ended/deleted, ratification kept.
    assert keeper.state == "dormant"
    assert keeper.pattern["was_ratified"] is True
    assert keeper.valid_until is None
    assert result["ratified_dormant_transitioned"] >= 1
    # Live anchor with fresh evidence stays ratified.
    assert live.state == "ratified"
    # Transition surfaced as an ask, not silent.
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    dormant_cards = [
        c for c in cards
        if (c.payload or {}).get("ask_class") == "dormant_reask"]
    assert len(dormant_cards) == 1
    assert "pottery" in dormant_cards[0].title.casefold()
    # Brief naming (full mode): fresh ratified named, dormant not.
    payload = await brief_structure_payload(
        session, mock_user.id, now=day(91))
    labels = [p["label"] for p in payload]
    assert "Robotics build team" in labels
    assert not any("pottery" in label.casefold() for label in labels)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rejection_tombstone_cross_detector(session, mock_user):
    # Detector twin already proposed + carded before the verdict.
    twin = _structure(
        mock_user.id, "Basket Weaving", state="proposed",
        existence_confidence=0.79, last_evidence_at=day(40))
    session.add(twin)
    await session.flush()
    twin_card = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=twin.id,
        title="Basket Weaving", payload={"label": "Basket Weaving"})
    item = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="model_layer", source_id=uuid.uuid4(),
        title="Basket weaving society",
        payload={"label": "Basket weaving society",
                 "structure_kind": "project",
                 "confidence_word": "likely", "source_refs": []},
        created_at=day(11), updated_at=day(11))
    session.add_all([twin_card, item])
    await session.commit()

    await decide_model_card(session, item, "reject")
    await session.commit()
    await session.refresh(twin)
    await session.refresh(twin_card)
    assert twin.state == "withdrawn"
    assert twin.pattern["withdrawn_reason"] == "rejection_tombstone"
    assert twin_card.status == "dismissed"
    constraints = list((await session.execute(select(UserConstraint).where(
        UserConstraint.owner_user_id == mock_user.id))).scalars())
    tombstones = [c for c in constraints
                  if (c.payload or {}).get("rejection_tombstone")]
    assert len(tombstones) == 1
    assert tombstones[0].payload["re_evidence_threshold"] == \
        "none_user_revocation_only"

    # Re-evidence at high confidence, new detector identity: still
    # suppressed. Neighbour subject is not.
    candidate = Candidate(
        detector="project", kind="project", label="Basket Weaving",
        label_confidence=0.9, units=[], seed_features=set())
    assert _suppression_for(candidate, constraints) is not None
    neighbour = Candidate(
        detector="project", kind="project", label="Basket making",
        label_confidence=0.9, units=[], seed_features=set())
    assert _suppression_for(neighbour, constraints) is None

    # A twin minted after the tombstone is swept on the next run.
    late = _structure(
        mock_user.id, "Basket Weaving", state="proposed",
        existence_confidence=0.79, last_evidence_at=day(70))
    session.add(late)
    await session.commit()
    result = await run_inference(
        session, owner_user_id=mock_user.id, reference_time=day(90))
    await session.commit()
    await session.refresh(late)
    assert late.state == "withdrawn"
    assert result["rejection_tombstone_withdrawn"] >= 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancelled_obligation_retired_never_overdue(
        session, mock_user):
    rescue_title = ("Please submit the harborview grant report "
                    "by 2027-01-16. This")
    card = ReviewItem(
        user_id=mock_user.id, kind="reader_abstention",
        source_type="capture", source_id=uuid.uuid4(),
        title=f"Track this obligation? {rescue_title}",
        payload={"rescue_obligations": [{
            "title": rescue_title, "due_date": "2027-01-16"}]},
        created_at=day(5), updated_at=day(5))
    suggested = Commitment(
        owner_user_id=mock_user.id, title="harborview grant report",
        status="suggested", due_at=day(12))
    planned = Commitment(
        owner_user_id=mock_user.id, title="harborview grant report",
        status="planned", due_at=day(12))
    session.add_all([card, suggested, planned])
    await session.commit()

    # Day8 closure announcement, statement-shaped claim.
    claim = SimpleNamespace(
        id=uuid.uuid4(), conclusion_confidence=0.9,
        data={
            "statement": "The harborview grant report is cancelled "
                         "and no longer required. Do not submit it.",
            "quote": "The harborview grant report is cancelled and "
                     "no longer required. Do not submit it.",
            "observed_at": day(8).isoformat(),
        })
    await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim)
    await session.commit()
    await session.refresh(card)
    await session.refresh(suggested)
    await session.refresh(planned)
    assert card.status == "dismissed"
    assert "harborview grant report" in \
        card.payload["closure_retired"]["candidate"].casefold()
    assert suggested.status == "cancelled"
    # Tracked work waits for the user's closure-card verdict.
    assert planned.status == "planned"

    # Defence: an old-evidence card re-minted after closure still
    # yields no provisional entry (named or counted) at day15+.
    reminted = ReviewItem(
        user_id=mock_user.id, kind="reader_abstention",
        source_type="capture", source_id=uuid.uuid4(),
        title=f"Track this obligation? {rescue_title}",
        payload={"rescue_obligations": [{
            "title": rescue_title, "due_date": "2027-01-16"}]},
        created_at=day(14), updated_at=day(14))
    session.add(reminted)
    await session.commit()
    entries = await provisional_entries_for_items(
        session, [reminted], now=day(15), today=day(15).date())
    assert entries == []
