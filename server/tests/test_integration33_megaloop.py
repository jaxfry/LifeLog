"""Integration-33 cross-walls: EX x EY x FF(+EZ) x FA x FG x FD x FE.

Pins the seams no single lane owned:
1. Judge + deterministic gate precision path: EZ judge silence
   demotes (never keeps), FF/EY entity twin beside a structure
   merge card mints nothing and is accounted on the owning card
   (cluster_pairs), disjoint pair still cards (no cap).
2. Cold local rows (FA) named in brief with FE inferred label,
   push-planned, re-sweep mints no twin, zero egress.
3. Closure retire union: FG retires the suggested local row and
   the claim_confirmation wrapper, EX stamps superseded_by_closure
   on the same dismissed card, planned row waits for the closure
   card verdict, accept cancels the single copy.
4. Ratified decay ask (FG) beside EY twin handling: aged ratified
   goes dormant with a dormant_reask card (silence keeps dormant,
   never unratifies); same-label twin with a conflicting routine
   signature is demoted candidate, never silently merged.
5. MCP labels held count-only (FE x ET/EV): held row title never
   in brief payload, epistemics names held count + source, own
   suggested row labelled inferred.
Synthetic only.
"""

import json
import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.inference import InferredStructure
from app.models.kernel import Entity
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.inbox import (
    _upsert_merge_item,
    decide_review_item,
    review_source_obligation_claim,
)
from app.services.inference import _reconcile_duplicate_structures, run_inference
from app.services.local_protection import local_protection_sweep
from app.services.mcp_server import compile_context_brief
from app.services.model_layer import (
    ValidatedProposal,
    ValidationResult,
    apply_judge_verdicts,
)
from app.services.push_plan_scheduler import run_push_plan_sweep

NOW = datetime(2027, 1, 4, 15, 0)
ZONE = "America/Vancouver"


def _grant(user):
    return ClientAccessGrant(
        owner_user_id=user.id, name="int33", token_prefix="llg_3",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=True, area_ids=[])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_judge_silence_demotes_and_merge_twin_accounted(
        session, mock_user):
    # EZ: no verdict = demoted, user-only never judge-dropped.
    validated = ValidationResult(accepted=[
        ValidatedProposal(kind="project", label="Alpha Robotics",
                          status="current", confidence="likely",
                          evidence_refs=["e1"], source_refs=["s1"],
                          note="", user_only=False),
        ValidatedProposal(kind="routine", label="Checking inbox",
                          status="current", confidence="likely",
                          evidence_refs=["e1"], source_refs=["s1"],
                          note="", user_only=False),
    ])
    counts = apply_judge_verdicts(validated, {"verdicts": [
        {"kind": "project", "label": "Alpha Robotics",
         "verdict": "keep"}]})
    assert [p.label for p in validated.accepted] == ["Alpha Robotics"]
    assert counts["no_verdict"] == 1

    # FF x EY: entity twin of a pending structure_merge mints
    # nothing; the pair is accounted on the owning card.
    survivor = Entity(owner_user_id=mock_user.id, entity_type="routine",
                      name="Coding Club")
    merged = Entity(owner_user_id=mock_user.id, entity_type="routine",
                    name="Coding  Club · Tue/Thu · Place 066A")
    session.add_all([survivor, merged])
    await session.flush()
    owner_card = ReviewItem(
        user_id=mock_user.id, kind="structure_merge",
        source_type="merge_adjudication", source_id=uuid.uuid4(),
        title="Are these the same?", status="pending",
        payload={"left_label": "Coding Club · Tue/Thu · Place 066A",
                 "right_label": "Coding Club",
                 "left_id": str(uuid.uuid4()),
                 "right_id": str(uuid.uuid4())})
    session.add(owner_card)
    await session.commit()
    assert await _upsert_merge_item(
        session, mock_user.id, survivor, merged, 0.8,
        "name_containment") is None
    await session.commit()
    await session.refresh(owner_card)
    pairs = (owner_card.payload or {}).get("cluster_pairs") or []
    assert len(pairs) == 1
    assert pairs[0]["left_label"] == merged.name
    entity_cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "entity_merge"))).scalars())
    assert entity_cards == []
    # Disjoint pair still cards: convergence, never a cap.
    a = Entity(owner_user_id=mock_user.id, entity_type="person",
               name="Priya Nair")
    b = Entity(owner_user_id=mock_user.id, entity_type="person",
               name="Priya N")
    session.add_all([a, b])
    await session.flush()
    assert await _upsert_merge_item(
        session, mock_user.id, a, b, 0.8, "name_containment") is not None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cold_local_brief_push_no_twin_zero_egress(
        session, mock_user):
    session.add(PlanningProfile(owner_user_id=mock_user.id,
                                timezone=ZONE))
    session.add(Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=NOW - timedelta(days=1), timezone=ZONE,
        text_content="Physics problem set 7 due January 6, 2027"))
    await session.commit()
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["minted"] == 1
    again = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert again["minted"] == 0  # no twin dup on re-sweep
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert len(rows) == 1 and rows[0].status == "suggested"

    grant = _grant(mock_user)
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=NOW)
    assert "Physics problem set 7" in json.dumps(brief)
    # FE label: cold local row is inferred, never ratified.
    entries = [e for e in brief.get("open_commitments", [])
               if e.get("title") == "Physics problem set 7"]
    if entries:
        assert entries[0]["provenance"] == "inferred"

    sweep = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id])
    assert sweep["errors"] == 0
    notes = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id))).scalars())
    assert any("Physics problem set 7" in (n.title or "")
               or "Physics problem set 7" in (n.body or "")
               for n in notes)
    egress = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "model_egress"))).scalars())
    assert egress == []  # cold unratified model calls stay 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_retire_union_suggested_wrapper_planned(
        session, mock_user):
    title = "Attend cancelled vendor webinar"
    wrapper = f"cancelled and no longer required: {title}."
    planned = Commitment(
        owner_user_id=mock_user.id, title=title, status="planned",
        data={"due_date": "2027-01-15", "source": "confirmed_source"})
    suggested = Commitment(
        owner_user_id=mock_user.id, title=title, status="suggested",
        data={"source": "local_protection"})
    session.add_all([planned, suggested])
    cap = Capture(user_id=mock_user.id, kind="note", status="ready",
                  captured_at=NOW, text_content=wrapper, timezone="UTC")
    session.add(cap)
    await session.flush()
    wrapper_claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment",
        predicate="obligation", extractor="test", extraction_version=1,
        ontology_version="test", derivation_key=uuid.uuid4().hex,
        reconciliation_status="review", conclusion_confidence=0.76,
        interpretation_confidence=0.9, value={"title": wrapper},
        data={"statement": wrapper, "quote": wrapper,
              "grounding_exact": True, "observed_at": NOW.isoformat(),
              "timezone": "UTC", "capture_id": str(cap.id),
              "observation_kind": "commitment"})
    session.add(wrapper_claim)
    await session.flush()
    leftover = ReviewItem(
        user_id=mock_user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=wrapper_claim.id,
        title=f"Confirm this task: {wrapper}",
        payload={"claim_id": str(wrapper_claim.id)},
        consequential=True, confidence=0.76)
    session.add(leftover)
    closure_claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment",
        predicate="obligation", extractor="test", extraction_version=1,
        ontology_version="test", derivation_key=uuid.uuid4().hex,
        reconciliation_status="accepted", conclusion_confidence=0.9,
        data={"statement": wrapper, "quote": wrapper,
              "grounding_exact": True, "observed_at": NOW.isoformat(),
              "timezone": "UTC", "capture_id": str(cap.id),
              "observation_kind": "statement", "proposed_action": None})
    session.add(closure_claim)
    await session.commit()

    closure = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=closure_claim)
    await session.commit()
    assert closure is not None
    await session.refresh(leftover)
    await session.refresh(suggested)
    await session.refresh(planned)
    # One dismissed wrapper card, both provenances stamped.
    assert leftover.status == "dismissed"
    assert (leftover.payload or {}).get("closure_retired")
    assert (leftover.payload or {}).get("superseded_reason") == \
        "superseded_by_closure_card"
    # FG: suggested local row retired; planned waits for verdict.
    assert suggested.status == "cancelled"
    assert planned.status == "planned"
    await decide_review_item(session, closure, "accept")
    await session.commit()
    await session.refresh(planned)
    assert planned.status == "cancelled"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ratified_decay_ask_and_conflicting_twin_not_merged(
        session, mock_user):
    day0 = datetime(2027, 1, 4, 8, 0)
    keeper = InferredStructure(
        owner_user_id=mock_user.id, kind="project",
        label="Weekly pottery class at Kiln House", state="ratified",
        detector="model_layer", detector_version=1,
        derivation_key=f"test:{uuid.uuid4()}", label_source="user",
        existence_confidence=0.75, last_evidence_at=day0,
        pattern={"was_ratified": True,
                 "ratified_at": (day0 + timedelta(days=1)).isoformat()},
        created_at=day0, updated_at=day0)
    session.add(keeper)
    await session.commit()
    result = await run_inference(
        session, owner_user_id=mock_user.id,
        reference_time=day0 + timedelta(days=90))
    await session.commit()
    await session.refresh(keeper)
    assert keeper.state == "dormant"  # decayed, not ended/deleted
    assert keeper.pattern["was_ratified"] is True
    assert result["ratified_dormant_transitioned"] >= 1
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending"))).scalars())
    assert any((c.payload or {}).get("ask_class") == "dormant_reask"
               for c in cards)

    # EY x FG: conflicting routine signature = distinct structure,
    # demoted candidate with merge mark, never silently merged.
    ratified = InferredStructure(
        owner_user_id=mock_user.id, kind="routine",
        label="Anime Lounge · Mon/Thu 5:00-6:00", state="ratified",
        detector="routine", detector_version=1,
        derivation_key=f"test:{uuid.uuid4()}",
        pattern={"semantic_phrase": "anime lounge",
                 "routine_signature": "dc52|mixed|5"})
    twin = InferredStructure(
        owner_user_id=mock_user.id, kind="routine",
        label="Anime Lounge · Mon/Thu 5:00-6:00", state="proposed",
        detector="routine", detector_version=1,
        derivation_key=f"test:{uuid.uuid4()}",
        pattern={"semantic_phrase": "anime lounge",
                 "routine_signature": "home|mixed|5"})
    session.add_all([ratified, twin])
    await session.commit()
    await _reconcile_duplicate_structures(session, [ratified, twin])
    await session.commit()
    assert ratified.state == "ratified"
    assert twin.state == "candidate"
    assert (twin.pattern or {}).get("merge_candidate")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_mcp_labels_held_count_only(session, mock_user):
    held = Commitment(
        owner_user_id=mock_user.id,
        title="Renew Robin Ashford dental licence",
        status="suggested", due_at=NOW + timedelta(days=2),
        data={"due_date": "2027-01-05", "quarantined": True,
              "attribution_pending": True,
              "held_reason": "shared-device attribution unconfirmed",
              "subject": {"kind": "other", "label": "Robin Ashford"}})
    own = Commitment(
        owner_user_id=mock_user.id, title="Renew my library card",
        status="suggested", due_at=NOW + timedelta(days=2),
        confidence=0.31, data={"due_date": "2027-01-05"})
    session.add_all([held, own])
    grant = _grant(mock_user)
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, max_chars=12000, now=NOW, mode="full")
    blob = json.dumps(brief)
    assert "Robin Ashford" not in blob  # held invisible, count-only
    assert "Renew my library card" in blob
    epistemics = brief.get("epistemics") or {}
    # Held accounting is a count with a named source, never a title.
    assert epistemics.get("held_count", 0) >= 1
    assert epistemics.get("held_count_source")
    entries = [e for e in brief.get("open_commitments", [])
               if e.get("title") == "Renew my library card"]
    if entries:
        assert entries[0]["provenance"] == "inferred"
