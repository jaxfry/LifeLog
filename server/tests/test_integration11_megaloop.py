"""Megaloop INTEGRATION 11 walls: AQ/AR/AS/AT/AU/AW/AX/AY/AZ/BF/P.

Cross-lane seams integration had to decide/pin:

- AS x AY: AS's shared recall gate failed closed on ALL derived rows;
  AY tags derived rows (059). Self-tagged derived recall survives a
  wall, sealed/unknown derived stays hidden, untagged stays closed.
- AT x AR: lead alerts and the named digest share one push budget;
  a lead firing today spends the day's cap, digest does not double-spend.
- AU x AQ: an inferred education structure (AQ precision lane) only
  *proposes* School; default-off until ratified, and ratifying a
  non-education structure never activates School.
- BF x AY: model-layer egress honours AY tagging — unknown-lineage
  derived items never egress as owner-self; sealed refs cannot ride
  in via a deterministic candidate.
- AZ x AY: shared-device quarantine (actor unknown/other, subject_kind
  still "self") is not recall evidence.

Synthetic data only.
"""

import uuid
from datetime import date, datetime

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Notification
from app.models.inference import InferredStructure
from app.models.planning import PlanningProfile
from app.services import subjects as subj
from app.services.escalation import schedule_provisional_leads, sweep_inbox_escalations
from app.services.inference import decide_structure
from app.services.model_layer import (
    Candidate,
    EvidenceItem,
    build_evidence_packet,
)
from app.services.recall_gate import partition_visible
from app.services.school_activation import school_visible
from app.services.school_support import school_active
from app.services.shared_device import propose_attribution

NOW = datetime(2027, 1, 4, 15, 0)  # naive UTC; Vancouver Jan 4 07:00


def _claim(owner_id, **kw):
    return MemoryClaim(
        owner_user_id=owner_id, kind="attribute", predicate="lives_in",
        value={"text": "Springfield"}, modality="asserted",
        extraction_confidence=0.95, interpretation_confidence=0.95,
        evidence_authority=0.95, conclusion_confidence=0.95,
        quality_score=0.95, reconciliation_status="accepted",
        extractor="test", extraction_version=1, ontology_version="1",
        derivation_key=uuid.uuid4().hex, data={}, **kw)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_as_ay_sealed_recall_derived_tagging(session, mock_user):
    baby = await subj.create_subject(
        session, owner_user_id=mock_user.id, display_name="Baby",
        kind="household", consent_basis="guardian",
        consent_note="parent recorded")
    await session.commit()
    wall = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=NOW, text_content="Babytoken feeding log.",
        subject_id=baby.id, subject_kind="other", subject_label="Baby",
        attribution_source="explicit")
    self_claim = _claim(mock_user.id, subject_kind="self")
    sealed_claim = _claim(
        mock_user.id, subject_id=baby.id, subject_kind="other")
    unknown_claim = _claim(mock_user.id, subject_kind="unknown")
    session.add_all([wall, self_claim, sealed_claim, unknown_claim])
    await session.commit()

    await subj.revoke_consent(
        session, owner_user_id=mock_user.id, subject_id=baby.id)
    await session.commit()

    # AY tagging rescues provably-self derived recall behind the wall…
    assert await partition_visible(
        session, mock_user.id, "memory_claim", self_claim.id) is True
    # …sealed-partition and unknown-lineage derived rows stay hidden…
    assert await partition_visible(
        session, mock_user.id, "memory_claim", sealed_claim.id) is False
    assert await partition_visible(
        session, mock_user.id, "memory_claim", unknown_claim.id) is False
    # …and untagged types (summaries) still fail closed while walled.
    assert await partition_visible(
        session, mock_user.id, "daily_summary", uuid.uuid4()) is False


async def _seed_provisional(session, user, *, title, due):
    capture = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 1, 18, 0),
        timezone="America/Vancouver",
        text_content=f"{title} due {due.isoformat()}")
    session.add(capture)
    await session.flush()
    quote = f"{title} due {due.strftime('%B')} {due.day}, {due.year}."
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": "2027-01-01T18:00:00",
              "timezone": "America/Vancouver",
              "capture_id": str(capture.id),
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track",
                  "due_expression": f"due {due.strftime('%B')} {due.day}",
                  "deadline_quote": quote}})
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        capture_id=capture.id, title=f"Track this obligation? {title}",
        summary=quote, payload={"claim_id": str(claim.id)},
        consequential=True, confidence=0.95)
    session.add(item)
    await session.commit()
    return item


@pytest.mark.asyncio
@pytest.mark.integration
async def test_at_ar_lead_and_digest_share_push_budget(session, mock_user):
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        quiet_hours={}))
    await session.commit()
    # Lead item due Jan 7 -> lead fires today (Jan 4) 09:00 local.
    await _seed_provisional(
        session, mock_user, title="Renew nursing licence",
        due=date(2027, 1, 7))
    # Digest item due tomorrow (AR named-digest rung, inside 48h).
    await _seed_provisional(
        session, mock_user, title="Submit overtime form",
        due=date(2027, 1, 5))

    leads = await schedule_provisional_leads(session, mock_user.id, now=NOW)
    await session.commit()
    assert len(leads) == 1
    result = await sweep_inbox_escalations(session, mock_user.id, now=NOW)
    await session.commit()
    # One ladder, one budget (default cap 1/day): the lead firing today
    # spends it; the digest must not double-spend the same day.
    assert not result.get("notification_id"), result
    notices = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id))).scalars())
    assert [n.kind for n in notices] == ["provisional_lead"]
    # Silence is not consent: both items stay pending, nothing ratified.
    items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id))).scalars())
    assert all(i.status == "pending" for i in items)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_au_aq_education_structure_proposes_not_activates(
        session, mock_user):
    project = InferredStructure(
        owner_user_id=mock_user.id, kind="project", label="Robotics club",
        state="proposed", existence_confidence=0.9, label_confidence=0.9,
        derivation_key="test:project", detector="test")
    education = InferredStructure(
        owner_user_id=mock_user.id, kind="education",
        label="Alpha Secondary", state="proposed",
        existence_confidence=0.8, label_confidence=0.8,
        derivation_key="test:education11", detector="test")
    session.add_all([project, education])
    await session.commit()

    # Default off: proposed education structure is not active/visible.
    assert await school_active(session, mock_user.id) is False
    assert await school_visible(session, mock_user.id) is False
    # Ratifying a non-education structure never activates School.
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=project.id,
        decision="ratify")
    await session.commit()
    assert await school_active(session, mock_user.id) is False
    # Ratifying the education structure is the activation.
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=education.id,
        decision="ratify")
    await session.commit()
    assert await school_active(session, mock_user.id) is True
    assert await school_visible(session, mock_user.id) is True


@pytest.mark.unit
def test_bf_ay_egress_honours_derived_tagging():
    items = [
        EvidenceItem("claim-self", "Alpha Robotics meeting Tuesdays",
                     source_kind="memory_claim", subject_kind="self"),
        EvidenceItem("claim-unknown", "UNKNOWNCANARY mixed lineage note",
                     source_kind="memory_claim", subject_kind="unknown"),
        EvidenceItem("claim-sealed", "SEALEDCANARY partition note",
                     source_kind="memory_claim", subject_id="baby",
                     subject_kind="other", partition_state="sealed"),
        EvidenceItem("claim-other", "OTHERCANARY open partition note",
                     source_kind="memory_claim", subject_id="baby",
                     subject_kind="other"),
    ]
    candidate = Candidate(
        candidate_id="c1", kind_hint="project", label_hint="Alpha Robotics",
        evidence_refs=("claim-self", "claim-unknown", "claim-sealed"))
    packet = build_evidence_packet(items, candidates=[candidate])
    rendered = packet.render()
    assert "Alpha Robotics" in rendered
    for canary in ("UNKNOWNCANARY", "SEALEDCANARY", "OTHERCANARY"):
        assert canary not in rendered
    assert packet.excluded["unknown_lineage"] == 1
    assert packet.excluded["sealed_partition"] == 1
    # Sealed/unknown refs cannot ride in via a deterministic candidate:
    # only the kept self ref survives re-resolution.
    assert packet.candidates[0]["evidence"] == ["e0001"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_az_ay_quarantined_attribution_not_recall_evidence(
        session, mock_user):
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=NOW, text_content="Partnercanary dentist Tuesday.")
    session.add(capture)
    await session.flush()
    proposal = propose_attribution(
        capture, {"device_shared": True, "usual_actor_label": "Partner"})
    await session.commit()
    assert proposal["quarantined"] is True
    assert capture.actor_kind == "unknown"
    # BX: quarantine also drops the subject tag to "unknown"
    # (fail-closed; was "self" under AZ, when only the recall gate
    # held it). Either way it must not be recall evidence.
    assert capture.subject_kind == "unknown"
    assert await partition_visible(
        session, mock_user.id, "capture", capture.id) is False
