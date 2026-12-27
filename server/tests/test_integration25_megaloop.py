"""INTEGRATION-25 cross-walls: DO x DP x DQ x DR x DS x DT composition.

Lanes merged sequentially onto integration-24 (935a1f0); these pin
the seams where one lane's verdict could silently undo another's:

1. DO x DT: a weak-only person circle is demoted/capped/unasked and
   never labeller-egressed; explicit owner ratification still keeps
   members distinct (no merge, no minted person).
2. DP x DG: no visibility cap returns (40 distinct asks = 40 front
   cards); decayed waiting stays visible in the compact brief even
   when the front count is zero.
3. DQ x DS: synthesis consent scope round-trips export -> restore;
   an old five-lane ratification must not gain memory_synthesis by
   being restored, and explicit switch decisions survive.
4. DR x DP: brief count is the planned-card count (trim must not
   rewrite it to raw pending rows), waiting rides along, top is a
   planned front card (never a suppressed/waiting row), and
   due-soon provisionals are still named hedged (DR).
5. DQ labeller caps/egress: production labeller spend bounded
   (<=12 calls/run, one egress row per call, sensitive never in a
   prompt) and cost caps refuse before egress.

Synthetic only; fake clients, no network.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.auth import User
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.inference import InferredStructure, StructureEvidence
from app.models.kernel import Entity
from app.models.ownership import AgentAuditEvent
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.ask_quality import plan_asks
from app.services.brief_quality import render_compact
from app.services.inference import decide_structure, run_inference, surface_proposals
from app.services.mcp_server import compile_context_brief
from app.services.model_lanes import (
    _record_decision,
    resolve_lanes,
    set_lane_switch,
    set_ratification,
)
from app.services.model_layer import FakeModelClient
from app.services.shared_device import tag_attribution_weak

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


def _patch_fake_client(monkeypatch, client=None):
    client = client or FakeModelClient(LABELLER_JSON)
    monkeypatch.setattr(
        "app.services.nightly_adjudication.default_model_client",
        lambda: client)
    return client


async def _egress(session, owner, purpose=None):
    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner,
        AgentAuditEvent.action == "model_egress"))).scalars())
    if purpose:
        rows = [r for r in rows
                if (r.detail or {}).get("purpose") == purpose]
    return rows


# ---------------------------------------------------------- 1. DO x DT

@pytest.mark.asyncio
@pytest.mark.integration
async def test_do_dt_weak_circle_no_merge_no_ask_no_egress(
        session, mock_user, monkeypatch):
    people = []
    for name in ("Maya Dev", "Priya N"):
        entity = Entity(
            owner_user_id=mock_user.id, entity_type="person", name=name,
            canonical_key=name.casefold(), data={}, confidence=0.9)
        session.add(entity)
        people.append(entity)
    circle = InferredStructure(
        owner_user_id=mock_user.id, kind="person_circle",
        label="Circle: lurker42, maya dev, priya n", state="proposed",
        existence_confidence=0.9, label_confidence=0.6,
        derivation_key=f"i25:{uuid.uuid4().hex[:8]}",
        detector="person_circle", evidence_day_count=6,
        source_kinds=["capture"],
        pattern={"people": ["name:lurker42", "name:maya dev",
                            "name:priya n"],
                 "label_quality": 0.6})
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2026, 1, 5, 9, 0),
        intent="Harbour choir — weekly update",
        text_content="From: Maya Dev\nSubject: Harbour choir",
        context_hints={"source": "clip"}, privacy={})
    tag_attribution_weak(capture, reason="shared_source")
    session.add_all([circle, capture])
    await session.flush()
    session.add(StructureEvidence(
        structure_id=circle.id, target_type="event",
        target_id=capture.id, role="support", signal_group="people",
        weight=0.5, occurred_at=datetime(2026, 1, 5, 9, 0)))
    await session.commit()

    # DT: weak-only evidence demotes + caps the circle candidate.
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    await session.refresh(circle)
    assert circle.state == "candidate"
    assert circle.existence_confidence <= 0.69
    assert circle.pattern["attribution_weak_only"] is True

    # DQ x DT: ratified production labeller never egresses it and
    # no card asks the owner to ratify weak-seeded structure.
    await set_ratification(session, mock_user.id, ratified=True)
    client = _patch_fake_client(monkeypatch)
    await surface_proposals(session, mock_user.id)
    await session.commit()
    assert client.calls == []
    assert await _egress(session, mock_user.id, "structure_labelling") == []
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "inferred_structure"))).scalars())
    assert not any("lurker" in c.title for c in cards)

    # DO: explicit owner ratification is a decision, not a merge.
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=circle.id, decision="ratify")
    await session.commit()
    entity = await session.get(Entity, circle.entity_id)
    assert entity.entity_type == "person_circle"
    assert entity.data["identity_merge"] is False
    assert entity.data["members"] == [
        "name:lurker42", "name:maya dev", "name:priya n"]
    for person in people:
        await session.refresh(person)
        assert person.is_superseded is False
        assert person.superseded_by is None
    persons = list((await session.execute(select(Entity).where(
        Entity.owner_user_id == mock_user.id,
        Entity.entity_type == "person"))).scalars())
    assert not any("lurker" in (p.name or "") for p in persons)


# ---------------------------------------------------------- 2. DP x DG

def test_dp_dg_no_cap_returns_and_waiting_visible_in_compact():
    now = datetime(2027, 1, 20, 12, 0)
    pile = [SimpleNamespace(
        id=uuid.uuid4(), kind="entity_merge",
        title=f"Merge distinct person{i} kappa{i}?", payload={},
        confidence=0.9, priority="normal", consequential=False,
        source_type="test", source_id=uuid.uuid4(),
        created_at=now, status="pending") for i in range(40)]
    plan = plan_asks(pile, now=now)
    # DG uncapping stands, EA presentation: front is sized (10),
    # the ranked remainder waits visibly -- all 40 accounted,
    # none denied (include_waiting returns the whole pile).
    assert len(plan.cards) == 10
    assert len(plan.waiting) == 30 and plan.suppressed == []
    assert plan.accounting()["accounted_rows"] == 40

    # Waiting-only pile: compact brief must still show the waiting
    # count (decayed is ordering, not hiding).
    brief = render_compact(
        moment="wake", due=[], needs_review=[], unreadable_captures=0,
        pending_inbox_count=6, max_chars=900, today=date(2027, 1, 12),
        adaptive=True,
        inbox_review={"count": 0, "waiting": 6, "top": None})
    assert brief["inbox_review"]["count"] == 0
    assert brief["inbox_review"]["waiting"] == 6


# ---------------------------------------------------------- 3. DQ x DS

async def _user(session, name):
    user = User(username=f"{name}-{uuid.uuid4().hex[:8]}",
                hashed_password="x" * 60)
    session.add(user)
    await session.commit()
    return user


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dq_ds_synthesis_consent_scope_round_trip(session):
    # Old five-lane ratification: synthesis was never consented.
    owner = await _user(session, "i25-old-bundle")
    await _record_decision(
        session, owner.id, action="model_lanes_ratification",
        detail={"ratified": True, "lanes": [
            "nightly_adjudication", "capture_extraction",
            "nightly_stakes", "brief_phrasing", "ask_pipeline"]})
    await session.commit()
    before = await resolve_lanes(session, owner.id)
    assert before["lanes"]["memory_synthesis"]["enabled"] is False
    assert before["lanes"]["memory_synthesis"]["source"] == (
        "not_in_ratified_bundle")

    archive = await build_account_export_zip(session, owner)
    restored = await _user(session, "i25-restored-old")
    # Target pre-consented to the full six-lane bundle: the archive
    # scope must win, not widen to the target's (or current) bundle.
    await set_ratification(session, restored.id, ratified=True)
    await session.commit()
    await import_account_export(session, restored, archive)
    await session.commit()
    after = await resolve_lanes(session, restored.id)
    assert after["ratified"] is True
    assert "memory_synthesis" not in after["ratified_lanes"]
    assert after["lanes"]["memory_synthesis"]["enabled"] is False
    assert after["lanes"]["memory_synthesis"]["source"] == (
        "not_in_ratified_bundle")
    assert after["lanes"]["nightly_adjudication"]["enabled"] is True

    # New bundle + explicit synthesis switch-off round-trips exactly.
    owner2 = await _user(session, "i25-new-bundle")
    await set_ratification(session, owner2.id, ratified=True)
    await set_lane_switch(session, owner2.id,
                          lane="memory_synthesis", enabled=False)
    await session.commit()
    archive2 = await build_account_export_zip(session, owner2)
    restored2 = await _user(session, "i25-restored-new")
    await import_account_export(session, restored2, archive2)
    await session.commit()
    after2 = await resolve_lanes(session, restored2.id)
    assert "memory_synthesis" in after2["ratified_lanes"]
    assert after2["lanes"]["memory_synthesis"]["enabled"] is False
    assert after2["lanes"]["memory_synthesis"]["switch"] is False

    # Explicit switch-on after an old bundle is consent and survives.
    owner3 = await _user(session, "i25-switch-on")
    await _record_decision(
        session, owner3.id, action="model_lanes_ratification",
        detail={"ratified": True, "lanes": [
            "nightly_adjudication", "capture_extraction",
            "nightly_stakes", "brief_phrasing", "ask_pipeline"]})
    await set_lane_switch(session, owner3.id,
                          lane="memory_synthesis", enabled=True)
    await session.commit()
    archive3 = await build_account_export_zip(session, owner3)
    restored3 = await _user(session, "i25-restored-switch-on")
    await import_account_export(session, restored3, archive3)
    await session.commit()
    after3 = await resolve_lanes(session, restored3.id)
    assert after3["lanes"]["memory_synthesis"]["enabled"] is True
    assert after3["lanes"]["memory_synthesis"]["source"] == "switched_on"


# ---------------------------------------------------------- 4. DR x DP

def test_dr_dp_compact_planned_count_waiting_and_due_soon_names():
    today = date(2027, 1, 12)

    def provisional(title):
        return {"title": title,
                "due_date": (today + timedelta(days=1)).isoformat(),
                "bucket": "due_tomorrow",
                "review_item_id": str(uuid.uuid4())}

    brief = render_compact(
        moment="wake",
        due=[{"id": str(uuid.uuid4()),
              "title": "Invoice client retainer payment 1",
              "status": "planned",
              "due_date": (today - timedelta(days=1)).isoformat(),
              "due_at": None, "source_ref": str(uuid.uuid4()),
              "protected": True, "bucket": "overdue"}],
        needs_review=[], unreadable_captures=0,
        pending_inbox_count=40, max_chars=900, today=today,
        adaptive=True,
        missed_reminders=[{
            "title": "Invoice client retainer payment 1",
            "scheduled_for": "2027-01-11T14:00:00",
            "commitment_id": str(uuid.uuid4())}],
        missed_count=2, awaiting_phone_sync_count=3,
        overflow={"overdue": 1},
        unaccepted_due=[
            provisional("Deliver Nova packaging mockups 1"),
            provisional("Update portfolio case study 1")],
        unaccepted_due_count=2,
        inbox_review={
            "count": 17, "waiting": 6,
            "top": {"id": str(uuid.uuid4()), "kind": "entity_merge",
                    "title": "Merge distinct person kappa decision"}})
    # DR: both due-tomorrow provisionals named hedged, not counted.
    named = {e["title"]: e for e in brief.get("unaccepted_due") or []}
    assert "Deliver Nova packaging mockups 1" in named, brief
    assert "Update portfolio case study 1" in named, brief
    assert all(e["provisional"] for e in named.values())
    assert not (brief.get("overflow") or {}).get("unaccepted_due")
    # DP: count stays the planned-card count under trim (never
    # rewritten to the 40 raw pending rows); waiting rides along.
    assert brief["inbox_review"]["count"] == 17, brief["inbox_review"]
    assert brief["inbox_review"]["waiting"] == 6
    assert brief["budget"]["approx_tokens"] <= 300


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dp_brief_top_is_planned_front_card(session, mock_user):
    now = datetime.now(UTC).replace(tzinfo=None)

    def card(title, **kw):
        return ReviewItem(
            user_id=mock_user.id, kind="entity_merge",
            source_type="test", source_id=uuid.uuid4(), title=title,
            status="pending", **kw)

    session.add_all([
        # Answered by data: suppressed from cards, however valuable;
        # it must not become the brief top (it is not in the count).
        card("Merge already answered person?", confidence=1.0,
             priority="high", consequential=True,
             payload={"answered_by_data": True}),
        # Stale low-value: decayed to waiting, counted as waiting.
        card("Merge stale weak contact?", confidence=0.15,
             priority="low", created_at=now - timedelta(days=30)),
        card("Merge fresh distinct person?", confidence=0.9),
    ])
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace",
        token_prefix="llg_i25", token_hash=uuid.uuid4().hex,
        scope_all_areas=True, capabilities=["read"])
    session.add(grant)
    await session.commit()

    brief = await compile_context_brief(session, grant, max_chars=8000)
    review = brief.get("inbox_review") or {}
    assert review["count"] == 1, review
    assert review["waiting"] == 1, review
    assert "(+1 waiting)" in review["line"]
    assert review["top"]["title"] == "Merge fresh distinct person?", review
    compact = await compile_context_brief(
        session, grant, moment="wake", max_chars=4000)
    assert compact["inbox_review"]["count"] == 1, compact
    assert compact["inbox_review"]["waiting"] == 1, compact
    assert "already answered" not in json.dumps(compact["inbox_review"])


# ---------------------------------------------------------- 5. DQ caps

def _weak_structure(owner, index, label=None):
    return InferredStructure(
        owner_user_id=owner, kind="project",
        label=label or f"Bring {index}", state="proposed",
        existence_confidence=0.8, label_confidence=0.3,
        derivation_key=f"i25:{uuid.uuid4().hex[:8]}",
        detector="project", evidence_day_count=9,
        source_kinds=["capture", "activitywatch"],
        pattern={
            "label_quality": 0.2, "session_count": 9,
            "dow_histogram": {"0": 2, "1": 2, "2": 2, "3": 2, "4": 1},
            "kind_distribution": {"project": 0.5, "routine": 0.3},
            "runner_up_kind": "routine",
            "provenance": {"user_side_days": 8, "inbound_only_days": 1,
                           "source_kinds": ["capture"],
                           "one_sided": False}})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dq_labeller_spend_bounded_egress_ledgered(
        session, mock_user, monkeypatch):
    await set_ratification(session, mock_user.id, ratified=True)
    client = _patch_fake_client(monkeypatch)
    session.add_all([_weak_structure(mock_user.id, i) for i in range(15)])
    session.add(_weak_structure(
        mock_user.id, 99, label="Therapy appointment booking"))
    await session.commit()

    await surface_proposals(session, mock_user.id)
    await session.commit()
    # Spend bounded per run; every call ledgered exactly once.
    assert 0 < len(client.calls) <= 12
    egress = await _egress(session, mock_user.id, "structure_labelling")
    assert len(egress) == len(client.calls)
    # Sensitive structure never reaches a prompt.
    assert not any("Therapy" in (p or "") for p in client.prompts)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dq_labeller_cap_refuses_before_egress(
        session, mock_user, monkeypatch):
    await set_ratification(session, mock_user.id, ratified=True)

    class RemoteFake(FakeModelClient):
        provider = "deepseek"
        remote = True

    client = _patch_fake_client(monkeypatch, RemoteFake(LABELLER_JSON))
    # Spend past the background cap: cap-check must refuse before
    # any egress-ledger row or model call.
    session.add(AIUsage(
        owner_user_id=mock_user.id, operation="seed", purpose="extract",
        surface="background", provider="deepseek",
        model="deepseek-flash", cost=0.30, shadow_cost=0.30))
    weak = _weak_structure(mock_user.id, 0)
    session.add(weak)
    await session.commit()

    await surface_proposals(session, mock_user.id)
    await session.commit()
    await session.refresh(weak)
    assert client.calls == []
    assert await _egress(session, mock_user.id) == []
    assert weak.label == "Bring 0"  # deterministic label stands
