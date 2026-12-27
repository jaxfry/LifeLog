"""Inference wiring (impl J): triggers, brief, tools, claims, dormant, map.

Synthetic data only. Headline invariants: claims feed confidence without
the engine citing itself; a dormant ratified structure earns exactly one
budgeted "still at X?" ask; briefs carry ratified descriptive structure
only; job hours are deterministic certain+ambiguous arithmetic.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import LifeArea, ReviewItem
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
)
from app.models.ingest import Event, RawLog
from app.models.intelligence import DirtyScope
from app.models.kernel import Entity
from app.services.inference import (
    Candidate,
    _ClaimSignal,
    apply_claim_signals,
    decide_structure,
    run_inference,
    surface_dormant_asks,
)
from app.services.inference_wiring import (
    brief_structure_payload,
    consume_inference_dirty_scopes,
    request_inference,
    run_nightly_inference,
)
from app.services.mcp_server import compile_context_brief
from app.services.onboarding import build_life_map
from app.services.tools import execute_tool

BASE = datetime(2026, 1, 5, 0, 0)  # Monday


async def _event(session, owner_id, event_type, start, end, data):
    raw = RawLog(
        owner_user_id=owner_id, device_id="synthetic",
        extension_id="synthetic", payload={}, payload_hash=uuid.uuid4().hex,
    )
    session.add(raw)
    await session.flush()
    event = Event(
        owner_user_id=owner_id, source_log_id=raw.id, event_type=event_type,
        start_time=start, end_time=end, data=data,
        logical_date=start.date().isoformat(),
    )
    session.add(event)
    await session.flush()
    return event


async def _worker(session, owner_id, weeks=4):
    for week in range(weeks):
        for dow in range(5):
            day = BASE + timedelta(days=week * 7 + dow)
            await _event(session, owner_id, "calendar_event",
                         day.replace(hour=9), day.replace(hour=17),
                         {"source": "calendar", "title": "Team standup and work",
                          "location": "Acme Office",
                          "attendees": ["manager@acme.com", "peer@acme.com"]})
            await _event(session, owner_id, "app_usage",
                         day.replace(hour=9), day.replace(hour=17),
                         {"source": "activitywatch", "app": "Slack",
                          "title": "acme engineering channel",
                          "location": "Acme Office"})


async def _structures(session, owner_id):
    return list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_id)
        )
    ).scalars().all())


def _employment(structures):
    rows = [s for s in structures if s.kind == "employment"]
    assert rows, [(s.kind, s.label, s.state) for s in structures]
    return rows[0]


async def _make_structure(session, owner_id, **overrides):
    values = {
        "owner_user_id": owner_id, "kind": "employment", "label": "Acme",
        "state": "ratified", "existence_confidence": 0.9,
        "label_confidence": 0.9,
        "pattern": {"descriptive": "Weekdays 9:00-17:00 · Acme Office",
                    "session_count": 20},
        "evidence_day_count": 20, "source_kinds": ["calendar"],
        "derivation_key": f"test:{uuid.uuid4().hex}",
        "detector": "org_role",
        "last_evidence_at": BASE + timedelta(days=25),
    }
    values.update(overrides)
    structure = InferredStructure(**values)
    session.add(structure)
    await session.flush()
    return structure


@pytest.mark.asyncio
@pytest.mark.integration
async def test_claims_signal_group_feeds_confidence(session, mock_user):
    await _worker(session, mock_user.id)
    org = Entity(owner_user_id=mock_user.id, entity_type="organization",
                 name="Acme", canonical_key="acme")
    session.add(org)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="relation", predicate="works_at",
        object_entity_id=org.id, value={"label": "Acme"},
        polarity="positive", modality="asserted",
        authority_class="direct_user", conclusion_confidence=0.95,
        reconciliation_status="accepted", extractor="note_reading",
        extraction_version=1, ontology_version="2",
        derivation_key=f"test-claim:{uuid.uuid4().hex}",
        data={"statement": "I work at Acme"},
    )
    session.add(claim)
    await session.commit()

    result = await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    assert result["claim_signals"] == 1
    job = _employment(await _structures(session, mock_user.id))
    assert job.confidence_components.get("claims", 0) > 0
    assert "claims" in job.source_kinds
    assert job.pattern["claims"]["count"] == 1
    evidence = list((
        await session.execute(
            select(StructureEvidence).where(
                StructureEvidence.structure_id == job.id,
                StructureEvidence.signal_group == "claims")
        )
    ).scalars().all())
    assert len(evidence) == 1
    assert evidence[0].target_type == "claim"
    assert evidence[0].target_id == claim.id
    assert evidence[0].role == "support" and evidence[0].weight > 0

    # Re-run: the engine's own inferred structure claim must not feed back.
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    job = _employment(await _structures(session, mock_user.id))
    assert job.pattern["claims"]["count"] == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_claim_can_flip_org_role_kind():
    candidate = Candidate(
        detector="org_role", kind="education", label="Acme",
        label_confidence=0.55, units=[], seed_features={"anchor:acme.com"},
        group_strengths={"claims": 0.0},
        pattern_extra={
            "anchor_domain": "acme.com",
            "kind_distribution": {"education": 0.55, "employment": 0.45},
        },
    )
    claim = MemoryClaim(
        owner_user_id=uuid.uuid4(), kind="relation", predicate="works_at",
        value={"label": "Acme"}, polarity="positive", modality="asserted",
        authority_class="direct_user", conclusion_confidence=1.0,
        reconciliation_status="accepted", extractor="note_reading",
        extraction_version=1, ontology_version="2",
        derivation_key="test-flip", data={"statement": "I work at Acme"},
    )
    signal = _ClaimSignal(
        claim=claim, text_tokens={"work", "acme"}, object_tokens={"acme"},
        weight=1.0)
    assert apply_claim_signals(candidate, [signal])
    assert candidate.kind == "employment"
    assert candidate.group_strengths["claims"] > 0.5
    assert candidate.pattern_extra["kind_distribution"]["employment"] > 0.5


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dirty_scope_trigger_coalesces_and_runs(session, mock_user):
    await _worker(session, mock_user.id)
    await session.commit()
    first = await request_inference(session, owner_user_id=mock_user.id)
    second = await request_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    assert first.id == second.id  # coalesced, not one run per request

    early = await consume_inference_dirty_scopes(session, now=BASE)
    assert early["owners_run"] == 0  # quiet period not mature

    later = datetime.now() + timedelta(minutes=10)
    result = await consume_inference_dirty_scopes(session, now=later)
    await session.commit()
    assert result["owners_run"] == 1
    scope = await session.get(DirtyScope, first.id)
    assert scope.status == "resolved"
    assert _employment(await _structures(session, mock_user.id))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_correction_queues_reinference(session, mock_user):
    await _worker(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    job = _employment(await _structures(session, mock_user.id))
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        decision="ratify")
    await session.commit()
    scopes = list((
        await session.execute(
            select(DirtyScope).where(
                DirtyScope.owner_user_id == mock_user.id,
                DirtyScope.reason == "inference:structure",
                DirtyScope.status == "pending")
        )
    ).scalars().all())
    assert len(scopes) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nightly_dormant_ask_budget_and_still_there(session, mock_user):
    await _worker(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    job = _employment(await _structures(session, mock_user.id))
    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        decision="ratify")
    await session.commit()

    quiet_now = job.last_evidence_at + timedelta(days=60)
    result = await run_nightly_inference(session, now=quiet_now)
    assert result["failed"] == 0
    job = _employment(await _structures(session, mock_user.id))
    assert job.state == "dormant"
    assert job.valid_until is None  # dormant is not ended
    cards = list((
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == mock_user.id,
                ReviewItem.kind == "inferred_structure",
                ReviewItem.status == "pending")
        )
    ).scalars().all())
    dormant_cards = [
        c for c in cards if (c.payload or {}).get("ask_class") == "dormant_reask"]
    assert len(dormant_cards) == 1
    assert dormant_cards[0].title.startswith("Still at ")
    assert {c["id"] for c in dormant_cards[0].choices} == {
        "still_there", "end", "defer"}

    # Rolling ask budget: another nightly pass does not re-ask.
    await run_nightly_inference(session, now=quiet_now + timedelta(days=1))
    job = _employment(await _structures(session, mock_user.id))
    assert job.pattern["dormant_ask_count"] == 1

    await decide_structure(
        session, owner_user_id=mock_user.id, structure_id=job.id,
        decision="still_there")
    await session.commit()
    job = _employment(await _structures(session, mock_user.id))
    assert job.state == "ratified"
    # Confirmed recently: the next pass must not instantly re-dormant it.
    await run_inference(
        session, owner_user_id=mock_user.id,
        reference_time=quiet_now + timedelta(days=2))
    await session.commit()
    job = _employment(await _structures(session, mock_user.id))
    assert job.state == "ratified"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dormant_ask_surfaces_beside_pending_proposals(session, mock_user):
    entity = Entity(owner_user_id=mock_user.id, entity_type="organization",
                    name="Acme", canonical_key="acme")
    session.add(entity)
    await session.flush()
    dormant = await _make_structure(
        session, mock_user.id, state="dormant", entity_id=entity.id)
    for index in range(3):
        proposed = await _make_structure(
            session, mock_user.id, kind="project", label=f"P{index}",
            state="proposed")
        session.add(ReviewItem(
            user_id=mock_user.id, kind="inferred_structure",
            source_type="inferred_structure", source_id=proposed.id,
            title=f"Proposal {index}", status="pending",
            payload={"ask_class": "structure_proposal"}))
    await session.commit()
    # DG: no outstanding cap -- dormant ask surfaces beside the
    # three pending proposals; silence still ends nothing.
    assert await surface_dormant_asks(
        session, mock_user.id,
        reference_time=BASE + timedelta(days=90)) == 1
    assert dormant.state == "dormant"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_payload_ratified_descriptive_only(session, mock_user):
    area = LifeArea(user_id=mock_user.id, slug="work", name="Work",
                    definition={}, is_active=True)
    session.add(area)
    await session.flush()
    await _make_structure(session, mock_user.id, life_area_id=area.id)
    await _make_structure(
        session, mock_user.id, kind="education", label="Alpha Secondary",
        state="proposed")
    await _make_structure(
        session, mock_user.id, kind="client", label="Old Client",
        state="dormant")
    await session.commit()

    payload = await brief_structure_payload(session, mock_user.id)
    assert [row["label"] for row in payload] == ["Acme"]
    assert payload[0]["state"] == "ratified"
    assert "Weekdays 9:00-17:00" in payload[0]["descriptive"]

    scoped = await brief_structure_payload(
        session, mock_user.id, area_ids=[uuid.uuid4()])
    assert scoped == []  # fail closed for other areas
    scoped = await brief_structure_payload(
        session, mock_user.id, area_ids=[area.id])
    assert [row["label"] for row in scoped] == ["Acme"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_job_hours_tool_deterministic(session, mock_user):
    job = await _make_structure(session, mock_user.id)
    monday = BASE
    for start, end, p, band in (
        (monday.replace(hour=9), monday.replace(hour=17), 0.95, "certain"),
        (monday.replace(hour=20), monday.replace(hour=21, minute=50),
         0.55, "ambiguous"),
    ):
        session.add(MembershipAssignment(
            owner_user_id=mock_user.id, structure_id=job.id,
            target_type="event", target_id=uuid.uuid4(),
            start_time=start, end_time=end, p=p, band=band,
            derivation_key=f"test:{uuid.uuid4().hex}"))
    await session.commit()

    result = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="job_hours",
        arguments={
            "occurred_from": monday.isoformat(),
            "occurred_until": (monday + timedelta(days=7)).isoformat(),
        },
        whole_life=True,
    )
    assert result["certain_seconds"] == 8 * 3600
    assert result["ambiguous_seconds"] == 110 * 60
    assert result["display"].startswith("8.0h + 1.8h ambiguous")
    assert result["hedge"] is None

    listed = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="list_structures",
        arguments={}, whole_life=True)
    assert listed["total"] == 1
    assert listed["structures"][0]["label"] == "Acme"

    # Area scope without the structure's area fails closed.
    scoped = await execute_tool(
        session, user_id=mock_user.id, area_id=uuid.uuid4(),
        name="job_hours",
        arguments={
            "occurred_from": monday.isoformat(),
            "occurred_until": (monday + timedelta(days=7)).isoformat(),
        },
    )
    assert "error" in scoped


@pytest.mark.asyncio
@pytest.mark.integration
async def test_job_hours_ambiguity_returned_not_guessed(session, mock_user):
    await _make_structure(session, mock_user.id, label="Acme")
    await _make_structure(session, mock_user.id, label="Globex")
    await session.commit()
    result = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="job_hours",
        arguments={
            "occurred_from": BASE.isoformat(),
            "occurred_until": (BASE + timedelta(days=7)).isoformat(),
        },
        whole_life=True,
    )
    assert result["ambiguous"] is True
    assert {c["label"] for c in result["candidates"]} == {"Acme", "Globex"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_life_map_draft_coverage_evidence(session, mock_user, async_client):
    await _worker(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()

    result = await build_life_map(session, mock_user.id)
    assert result["draft"] is True
    assert "draft" in result["title"]
    assert "I can see:" in result["coverage"]["line"]
    assert "calendar" in result["coverage"]["line"]
    assert "No email" in result["coverage"]["line"]
    entries = [entry for group in result["groups"].values() for entry in group]
    assert entries
    assert all("%" not in entry["confidence_word"] for entry in entries)
    proposed = [e for e in entries if e["state"] == "proposed"]
    assert proposed and proposed[0]["choices"]
    assert any(entry["evidence"] for entry in entries)

    # One life-map endpoint (megaloop O): /lifemap is canonical, the
    # former J route is gone, and the payload carries both shapes.
    response = await async_client.get("/api/v1/lifemap")
    assert response.status_code == 200
    body = response.json()
    assert body["coverage"]["line"] == result["coverage"]["line"]
    assert body["counts"]["structures"] == result["counts"]["structures"]
    assert body["claims"] and body["groups"]
    gone = await async_client.get("/api/v1/inference/life-map")
    assert gone.status_code == 404


@pytest.mark.asyncio
@pytest.mark.integration
async def test_life_map_empty_is_honest(session, mock_user):
    result = await build_life_map(session, mock_user.id)
    assert result["counts"]["structures"] == 0
    assert "don't know enough" in result["title"]
    assert "can't see any streams" in result["coverage"]["line"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_context_brief_carries_ratified_structures_scoped(
        session, mock_user):
    work = LifeArea(user_id=mock_user.id, slug="work", name="Work",
                    definition={}, is_active=True)
    school = LifeArea(user_id=mock_user.id, slug="school", name="School",
                      definition={}, is_active=True)
    session.add_all([work, school])
    await session.flush()
    await _make_structure(session, mock_user.id, life_area_id=work.id)
    await _make_structure(
        session, mock_user.id, kind="education", label="Alpha Secondary",
        state="proposed", life_area_id=school.id)
    whole = ClientAccessGrant(
        owner_user_id=mock_user.id, name="whole", token_prefix="llg_w",
        token_hash=uuid.uuid4().hex, scope_all_areas=True, area_ids=[],
        capabilities=["read"])
    scoped = ClientAccessGrant(
        owner_user_id=mock_user.id, name="school", token_prefix="llg_s",
        token_hash=uuid.uuid4().hex, scope_all_areas=False,
        area_ids=[str(school.id)], capabilities=["read"])
    session.add_all([whole, scoped])
    await session.commit()

    # Compile at fixture time: brief admission excludes structures
    # whose evidence is >7d stale (impl AD lemons guard).
    brief = await compile_context_brief(
        session, whole, max_chars=8000, now=BASE + timedelta(days=26))
    assert [row["label"] for row in brief["structures"]] == ["Acme"]
    assert brief["structure_count"] == 1
    assert "Alpha Secondary" not in str(brief["structures"])

    brief = await compile_context_brief(
        session, scoped, max_chars=8000, now=BASE + timedelta(days=26))
    assert brief["structures"] == []  # proposed + other-area: fail closed


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dirty_scope_failure_requeues_not_drops(
        session, mock_user, monkeypatch):
    import app.services.inference_wiring as wiring

    scope = await request_inference(
        session, owner_user_id=mock_user.id,
        quiet_period=timedelta(seconds=0))
    await session.commit()

    async def _boom(*args, **kwargs):
        raise RuntimeError("synthetic inference failure")

    monkeypatch.setattr(wiring, "run_inference", _boom)
    result = await consume_inference_dirty_scopes(session)
    await session.commit()
    assert result["owners_failed"] == 1
    refreshed = await session.get(DirtyScope, scope.id)
    assert refreshed.status == "pending"
    assert refreshed.quiet_until is not None
