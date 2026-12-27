"""DT: attribution_weak wiring into capture-derived inference.

DH tagged cue-less shared/unestablished (and about-named) captures
attribution_weak (ceiling 0.69, seeds_personal_structure=false) but
no structure-inference consumer read the tag. DT wires it:
weak captures seed no personal structure (detectors never see weak
units), capture-derived inference caps at 0.69 (candidate guard +
membership), owner hedged naming is unchanged, and grant/model
tiers stay count-only. Shared-device fixture: housemate cue-less
recurring items + named-other quarantined items, with a strong
control proving the exclusion is tag-specific. Synthetic only.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlmodel import select

from app.api.captures import RESERVED_CONTEXT_HINTS
from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
)
from app.models.ingest import Event
from app.services.amendments import evidence_holds, provenance_from_units
from app.services.inference import (
    _proposed_or_candidate,
    proposal_quality_holds,
    run_inference,
)
from app.services.inference_signals import build_units
from app.services.shared_device import (
    attribution_weak_tag,
    batch_correct,
    capture_inference_ceiling,
    held_due_signal,
    tag_attribution_weak,
)

BASE = datetime(2026, 1, 5, 9, 0)  # Monday


def _capture(user_id, day, subject, text, *, weak=False, **over):
    capture = Capture(
        user_id=user_id, kind="note", status="ready",
        captured_at=day, intent=subject, text_content=text,
        context_hints={"source": "clip", "source_app": "Mail"},
        privacy={}, **over)
    if weak:
        tag_attribution_weak(capture, reason="shared_source")
    return capture


@pytest.mark.unit
def test_tag_parser_fails_closed_and_clamps():
    assert attribution_weak_tag({}) is None
    assert capture_inference_ceiling({"context_hints": {}}) is None
    # Forged/malformed shapes still read weak, ceiling clamped.
    for raw in (True, "weak", {}, {"inference_ceiling": 0.99},
                {"inference_ceiling": "high",
                 "seeds_personal_structure": True}):
        tag = attribution_weak_tag({"attribution_weak": raw})
        assert tag["inference_ceiling"] == 0.69, raw
        assert tag["seeds_personal_structure"] is False
    # A lower stored ceiling is honoured.
    assert capture_inference_ceiling(
        {"attribution_weak": {"inference_ceiling": 0.5}}) == 0.5
    # Server-owned: clients cannot forge/strip the tag at ingest.
    assert "attribution_weak" in RESERVED_CONTEXT_HINTS


@pytest.mark.unit
def test_weak_facet_splits_from_strong_unit_and_holds():
    owner = uuid.uuid4()
    weak = Event(
        id=uuid.uuid4(), owner_user_id=owner, source_log_id=uuid.uuid4(),
        event_type="note", start_time=BASE,
        end_time=BASE + timedelta(minutes=10),
        logical_date=BASE.date().isoformat(),
        data={"source": "capture", "title": "Harbour choir",
              "text": "From: Ruth Calder <ruth@example.org>",
              "attribution_weak": {"reason": "shared_source",
                                   "inference_ceiling": 0.69,
                                   "seeds_personal_structure": False}})
    strong = Event(
        id=uuid.uuid4(), owner_user_id=owner, source_log_id=uuid.uuid4(),
        event_type="note", start_time=BASE + timedelta(minutes=5),
        end_time=BASE + timedelta(minutes=15),
        logical_date=BASE.date().isoformat(),
        data={"source": "capture", "title": "Harbour choir",
              "text": "From: Peter Lindqvist <peter@example.org>"})
    units = build_units([weak, strong])
    assert len(units) == 2  # weak never merges into the strong unit
    weak_unit = next(u for u in units if u.attribution_weak)
    strong_unit = next(u for u in units if not u.attribution_weak)
    assert weak_unit.inference_ceiling == 0.69
    assert weak_unit.shared_attribution
    assert "ruth calder" in weak_unit.people
    assert "ruth calder" not in strong_unit.people

    provenance = provenance_from_units([weak_unit])
    assert provenance["attribution_weak_only"] is True
    assert "attribution_weak_only" in evidence_holds(
        kind="routine", provenance=provenance, source_kind_count=1)
    # Weak-only never proposes/asks, any kind, however high existence.
    structure = InferredStructure(
        owner_user_id=owner, kind="routine", label="Harbour choir",
        state="proposed", existence_confidence=0.95,
        derivation_key=f"dt:{uuid.uuid4().hex}", detector="routine",
        pattern={"label_quality": 0.9, "attribution_weak_only": True,
                 "evidence_holds": ["attribution_weak_only"]})
    assert _proposed_or_candidate(
        0.95, structure.pattern, structure) == "candidate"
    assert "attribution_weak_only" in proposal_quality_holds(structure)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_shared_device_fixture_seeds_no_personal_structure(
        session, mock_user):
    # Housemate cue-less recurring clips: owner/self per DH (obligation
    # surfaces hedged), tagged weak. Strong, these seed Ruth + choir.
    for index in range(6):
        session.add(_capture(
            mock_user.id, BASE + timedelta(days=index * 3),
            "Harbour choir — weekly update",
            "From: Ruth Calder <ruth@example.org>\n"
            "Subject: Harbour choir — weekly update\n\n"
            "Everything is on track this week. — Ruth Calder",
            weak=True))
    # Named-other belonging cue: quarantined unknown, never owner's.
    for index in range(6):
        session.add(_capture(
            mock_user.id, BASE + timedelta(days=index * 3, hours=2),
            "Renew licence",
            "Hi Robin Ashford,\n\nRenew licence. "
            "This is for Robin Ashford, not for you.",
            actor_kind="unknown", subject_kind="unknown",
            attribution_source="inferred", attribution_confidence=0.55))
    # Strong control: same shape, no tag -> seeds normally.
    for index in range(6):
        session.add(_capture(
            mock_user.id, BASE + timedelta(days=index * 3, hours=4),
            "Community garden — weekly update",
            "From: Peter Lindqvist <peter@example.org>\n"
            "Subject: Community garden — weekly update\n\n"
            "Everything is on track this week. — Peter Lindqvist"))
    await session.commit()

    result = await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    assert result["attribution_weak_units"] == 6, result
    structures = list((await session.execute(
        select(InferredStructure).where(
            InferredStructure.owner_user_id == mock_user.id))).scalars())
    labels = [(s.kind, s.label, s.state) for s in structures]
    assert any("Peter Lindqvist" in s.label for s in structures), labels
    assert not any("Ruth" in s.label or "Robin" in s.label
                   for s in structures), labels
    assert not any("Harbour" in s.label for s in structures), labels
    # No proposal card asks the owner to ratify housemate structure.
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "inferred_structure"))).scalars())
    assert not any("Ruth" in c.title or "Robin" in c.title
                   or "Harbour" in c.title for c in cards)

    # Owner naming unchanged; grant/model walls intact (DH tiers).
    due = datetime.now(UTC).date() + timedelta(days=1)
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Renew Robin licence",
        status="suggested", confidence=0.55,
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "date_status": "resolved",
              "attribution_pending": True, "quarantined": True}))
    await session.commit()
    today: date = datetime.now(UTC).date()
    owner = await held_due_signal(
        session, mock_user.id, today=today, audience="owner")
    assert owner["items"][0]["hedged_line"].startswith(
        "might be yours: Renew Robin licence, due ")
    for tier in ("broadcast", "grant", "model", "bogus"):
        signal = await held_due_signal(
            session, mock_user.id, today=today, audience=tier)
        assert signal["count"] == 1, tier
        assert "Robin" not in json.dumps(signal), tier


@pytest.mark.asyncio
@pytest.mark.integration
async def test_weak_membership_capped_and_correction_clears_tag(
        session, mock_user):
    # Legacy proposed structure seeded pre-DT from weak evidence
    # only: demoted + capped, and weak support caps at the ceiling.
    structure = InferredStructure(
        owner_user_id=mock_user.id, kind="person", label="Ruth Calder",
        state="proposed", existence_confidence=0.9,
        label_confidence=0.9, derivation_key=f"dt:{uuid.uuid4().hex}",
        detector="person", evidence_day_count=6,
        source_kinds=["capture"],
        pattern={"person": "ruth calder", "label_quality": 0.9})
    capture = _capture(
        mock_user.id, BASE, "Harbour choir — weekly update",
        "From: Ruth Calder <ruth@example.org>\n"
        "Subject: Harbour choir — weekly update",
        weak=True)
    session.add_all([structure, capture])
    await session.flush()
    session.add(StructureEvidence(
        structure_id=structure.id, target_type="event",
        target_id=capture.id, role="support", signal_group="people",
        weight=0.5, occurred_at=BASE))
    await session.commit()

    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(structure)
    assert structure.state == "candidate"
    assert structure.existence_confidence == 0.69
    assert structure.pattern["attribution_weak_only"] is True
    assert structure.pattern["attribution_weak_ceiling"] == 0.69
    rows = list((await session.execute(
        select(MembershipAssignment).where(
            MembershipAssignment.owner_user_id == mock_user.id,
            MembershipAssignment.structure_id == structure.id,
            MembershipAssignment.target_id == capture.id))).scalars())
    assert len(rows) == 1
    # Uncapped person membership is 0.9; weak caps at exactly 0.69.
    assert rows[0].p == 0.69
    assert rows[0].components["attribution_weak"] is True
    assert rows[0].components["inference_ceiling"] == 0.69

    # Explicit owner correction settles attribution: tag clears, so
    # the capture can seed/cap like a strong capture afterwards.
    await batch_correct(
        session, mock_user.id, [capture.id], actor_kind="owner")
    await session.refresh(capture)
    assert "attribution_weak" not in (capture.context_hints or {})
    assert capture_inference_ceiling(capture) is None
