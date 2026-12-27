"""DQ model-on measurement path: labeller wired in production,
memory synthesis in the ratified bundle, honest labels.

Synthetic only; fake client, no network, no real key material.
"""

import json
import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.inference import InferredStructure
from app.models.intelligence import DirtyScope
from app.models.ownership import AgentAuditEvent
from app.services.consolidation import consolidate_dirty_scopes
from app.services.inference import surface_proposals
from app.services.model_lanes import (
    LANES,
    resolve_lanes,
    set_lane_switch,
    set_ratification,
)
from app.services.model_layer import FakeModelClient
from app.services.model_status import model_status

FLAGS = ("MODEL_NIGHTLY_ENABLED", "MODEL_EXTRACTION_ENABLED",
         "MODEL_STAKES_ENABLED", "MODEL_BRIEF_PHRASING_ENABLED",
         "MODEL_ASK_PIPELINE_ENABLED",
         "AUTOMATIC_MEMORY_SYNTHESIS_ENABLED")
LABELLER_JSON = json.dumps({
    "kind": "project", "label": "Harbour Cleanup Crew",
    "label_confidence": 0.85, "rationale": "recurring crew"})


@pytest.fixture(autouse=True)
def _auto_env(monkeypatch):
    for flag in FLAGS:
        monkeypatch.setattr(settings, flag, None)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)
    for key in ("OPENROUTER_API_KEY", "GEMINI_API_KEY",
                "OPENCODE_ZEN_API_KEY", "HACK_CLUB_AI_API_KEY"):
        monkeypatch.setattr(settings, key, None, raising=False)


def _weak(owner):
    return InferredStructure(
        owner_user_id=owner, kind="project", label="Bring",
        state="proposed", existence_confidence=0.8,
        label_confidence=0.3,
        derivation_key=f"dq:{uuid.uuid4().hex}", detector="project",
        evidence_day_count=9, source_kinds=["capture", "activitywatch"],
        pattern={
            "label_quality": 0.2, "session_count": 9,
            "dow_histogram": {"0": 2, "1": 2, "2": 2, "3": 2, "4": 1},
            "kind_distribution": {"project": 0.5, "routine": 0.3},
            "runner_up_kind": "routine",
            "provenance": {"user_side_days": 8, "inbound_only_days": 1,
                           "source_kinds": ["capture"],
                           "one_sided": False}})


def _patch_fake_client(monkeypatch):
    client = FakeModelClient(LABELLER_JSON)
    monkeypatch.setattr(
        "app.services.nightly_adjudication.default_model_client",
        lambda: client)
    return client


async def _egress(session, owner):
    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner,
        AgentAuditEvent.action == "model_egress"))).scalars())
    return rows


@pytest.mark.asyncio
async def test_production_labeller_runs_for_ratified_owner(
        session, mock_user, monkeypatch):
    """No labeller argument anywhere: surface_proposals resolves the
    production labeller (R17 -- previously never injected)."""
    await set_ratification(session, mock_user.id, ratified=True)
    client = _patch_fake_client(monkeypatch)
    weak = _weak(mock_user.id)
    session.add(weak)
    await session.commit()

    await surface_proposals(session, mock_user.id)
    await session.commit()
    await session.refresh(weak)
    assert weak.label == "Harbour Cleanup Crew"
    assert weak.label_source == "llm"
    assert len(client.calls) == 1
    egress = await _egress(session, mock_user.id)
    assert [(r.detail or {}).get("purpose") for r in egress] == [
        "structure_labelling"]
    assert (egress[0].detail or {}).get("provider") == "fake"


@pytest.mark.asyncio
async def test_production_labeller_never_runs_unratified(
        session, mock_user, monkeypatch):
    client = _patch_fake_client(monkeypatch)
    weak = _weak(mock_user.id)
    session.add(weak)
    await session.commit()

    await surface_proposals(session, mock_user.id)
    await session.commit()
    await session.refresh(weak)
    assert weak.label == "Bring"  # deterministic label stands
    assert client.calls == []
    assert await _egress(session, mock_user.id) == []


@pytest.mark.asyncio
async def test_production_labeller_env_hard_off_beats_ratification(
        session, mock_user, monkeypatch):
    await set_ratification(session, mock_user.id, ratified=True)
    monkeypatch.setattr(settings, "MODEL_NIGHTLY_ENABLED", False)
    client = _patch_fake_client(monkeypatch)
    weak = _weak(mock_user.id)
    session.add(weak)
    await session.commit()

    await surface_proposals(session, mock_user.id)
    await session.commit()
    await session.refresh(weak)
    assert weak.label == "Bring"
    assert client.calls == []


@pytest.mark.asyncio
async def test_memory_synthesis_joins_bundle_with_consent_scope(
        session, mock_user):
    # New ratification covers all six lanes incl. synthesis.
    await set_ratification(session, mock_user.id, ratified=True)
    resolved = await resolve_lanes(session, mock_user.id)
    assert set(LANES) == set(resolved["ratified_lanes"])
    assert resolved["lanes"]["memory_synthesis"]["enabled"] is True
    assert resolved["lanes"]["memory_synthesis"]["source"] == "ratified"

    # Per-lane switch-off respected, like every DI lane.
    await set_lane_switch(session, mock_user.id,
                          lane="memory_synthesis", enabled=False)
    resolved = await resolve_lanes(session, mock_user.id)
    assert resolved["lanes"]["memory_synthesis"]["enabled"] is False
    assert resolved["lanes"]["nightly_adjudication"]["enabled"] is True


@pytest.mark.asyncio
async def test_old_ratification_does_not_gain_synthesis_silently(
        session, mock_user):
    from app.services.model_lanes import _record_decision

    await _record_decision(
        session, mock_user.id, action="model_lanes_ratification",
        detail={"ratified": True, "lanes": [
            "nightly_adjudication", "capture_extraction",
            "nightly_stakes", "brief_phrasing", "ask_pipeline"]})
    resolved = await resolve_lanes(session, mock_user.id)
    assert resolved["lanes"]["nightly_adjudication"]["enabled"] is True
    synth = resolved["lanes"]["memory_synthesis"]
    assert synth["enabled"] is False
    assert synth["source"] == "not_in_ratified_bundle"

    # Explicit per-lane switch-on is consent for the new lane.
    await set_lane_switch(session, mock_user.id,
                          lane="memory_synthesis", enabled=True)
    resolved = await resolve_lanes(session, mock_user.id)
    assert resolved["lanes"]["memory_synthesis"]["enabled"] is True
    assert resolved["lanes"]["memory_synthesis"]["source"] == "switched_on"


@pytest.mark.asyncio
async def test_consolidation_gates_per_owner(session, mock_user):
    scope = DirtyScope(
        owner_user_id=mock_user.id, reason="dq_synthesis",
        dependency_hash=uuid.uuid4().hex,
        quiet_until=datetime(2026, 1, 1))
    session.add(scope)
    await session.commit()

    # Unratified: scope stays pending, nothing synthesized/egressed.
    assert await consolidate_dirty_scopes(session) == 0
    await session.refresh(scope)
    assert scope.status == "pending"

    # Ratified (bundle includes synthesis): scope consumes. No claims
    # in scope -> deterministic summary, no model call needed.
    await set_ratification(session, mock_user.id, ratified=True)
    assert await consolidate_dirty_scopes(session) == 1
    await session.refresh(scope)
    assert scope.status == "resolved"


@pytest.mark.asyncio
async def test_status_labels_synthesis_lane_honestly(session, mock_user):
    await set_ratification(session, mock_user.id, ratified=True)
    status = await model_status(session, mock_user.id)
    lanes = {lane["id"]: lane for lane in status["lanes"]}
    assert "memory_synthesis" in lanes
    synth = lanes["memory_synthesis"]
    assert synth["enabled"] is True
    # No general provider configured in this test: on_no_key, not ready.
    assert synth["model_configured"] is False
    assert synth["state"] == "on_no_key"
    assert "general provider" in synth["egress"]
    assert status["ratification"]["ratified_lanes"] == sorted(LANES)
    assert status["overall"] == "enabled_no_key"
