"""INTEGRATION-28 cross-walls: DX + DY + DZ + EA + EB.

Seams pinned:
- DX depend/lineage/caps equivalence x DY batch egress per-capture
  + sensitive split (private lineage blocks one ref of a coalesced
  batch, sensitive item withheld per capture, kept captures ledger
  per capture, one usage row counted once by DX cap slices).
- DZ circle guard x EB cross-detector merge card / area
  consolidation: a merge card (adjudication pair, duplicate-area
  card, or a pre-existing card) must not identity-merge circle
  members into a different kind; circle+circle consolidation keeps
  members distinct and linked to the survivor grouping.
- EA front10/waiting/suppressed x EB merge card + DZ grouping
  card: EB duplicate-area card and the adjudication card for the
  same pair are one decision; det/llm circle cards dedupe across
  Circle: framing; consequential merge cards are never suppressed;
  accounting covers every row.
- DY cache/no-op x EB withhold aggregation: aggregation never folds
  into (or out of) a per-capture targeted withheld row; a withheld
  sensitive duplicate is never cache-served; a clean duplicate is
  cache-served with zero ledger growth.

Mock/scripted only; synthetic; no network.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.captures import Capture, ProcessingJob
from app.models.context import LifeArea, MemoryPolicy, ReviewItem
from app.models.inference import InferredStructure
from app.models.intelligence import MemoryDependency, MemoryReading
from app.models.kernel import Entity, Relation
from app.models.ownership import AgentAuditEvent
from app.services.ask_quality import FRONT_SIZE, plan_asks
from app.services.cost_controls import (
    DailyBudgetReached,
    Purpose,
    Surface,
    _spent,
    _spent_slices,
    check_caps,
)
from app.services.egress_ledger import egress_summary, record_model_withheld
from app.services.inbox import decide_review_item
from app.services.incremental import (
    queue_mature_scopes,
    record_evidence_change,
    run_incremental_job,
)
from app.services.inference import decide_structure
from app.services.merge_adjudication import (
    pair_key,
    structure_candidate_pairs,
)

pytestmark = [pytest.mark.integration]

BASE = datetime(2027, 1, 4, 9, 0)
PEOPLE = ["name:maya dev", "name:priya n"]
CIRCLE_LABEL = "maya dev, priya n"


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(settings, "INTELLIGENCE_QUIET_SECONDS", 0)
    monkeypatch.setattr(settings, "AI_DAILY_BUDGET_USD", None)
    monkeypatch.setattr(settings, "AI_MONTHLY_OPTIONAL_CEILING_CAD", None)
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", None)
    monkeypatch.setattr(settings, "AI_PURPOSE_DAILY_CAP_INTERPRET_USD", None)
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", None)
    monkeypatch.setattr(
        "app.services.retrieval.embedding_with_fallback",
        AsyncMock(side_effect=RuntimeError("lexical only")))


def _scripted(monkeypatch, provider="fireworks"):
    calls: list[dict[str, Any]] = []

    async def model(messages, info: AgentInfo) -> ModelResponse:
        prompt = next(
            part.content for message in messages
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, UserPromptPart))
        payload = json.loads(prompt)
        calls.append(payload)
        proposals = [{
            "span_id": item["span_id"],
            "observation": {"kind": "statement",
                            "statement": item["text"],
                            "quote": item["text"], "confidence": 0.99},
        } for item in payload["evidence"]]
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, {
                "summary": "Scripted", "proposals": proposals,
                "activities": []})],
            usage=RequestUsage(input_tokens=100, output_tokens=20))

    monkeypatch.setattr(
        "app.services.intelligence._configured_model",
        lambda *args: (FunctionModel(model), provider, "scripted"))
    return calls


async def _capture(session, owner, text, when):
    capture = Capture(user_id=owner.id, kind="note", status="ready",
                      captured_at=when, text_content=text)
    session.add(capture)
    await session.flush()
    await record_evidence_change(
        session, owner=owner.id, kind="capture",
        identifier=capture.id, occurred_at=when)
    return capture


async def _drain(session):
    await queue_mature_scopes(session)
    jobs = list((await session.execute(select(ProcessingJob).where(
        ProcessingJob.stage == "incremental_interpretation",
        ProcessingJob.status == "pending",
    ).order_by(ProcessingJob.created_at))).scalars())
    for job in jobs:
        await run_incremental_job(session, job)
    await session.commit()
    return jobs


async def _ledger(session, owner, action):
    return list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner.id,
        AgentAuditEvent.action == action))).scalars())


def _structure(owner_id, *, kind, detector, label, pattern=None,
               state="proposed"):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=0.8, label_confidence=0.8,
        pattern=pattern or {}, evidence_day_count=5,
        source_kinds=["calendar"],
        derivation_key=f"i28:{kind}:{uuid.uuid4().hex[:8]}",
        detector=detector)


# ------------------------------------------- DX x DY batch walls

async def test_dx_dy_batch_lineage_sensitive_depend_caps(
        session, mock_user, monkeypatch):
    calls = _scripted(monkeypatch)
    session.add(mock_user)
    await session.flush()
    kept = await _capture(session, mock_user, "Parser progress note.", BASE)
    private = await _capture(
        session, mock_user, "Private diary parser note.",
        BASE + timedelta(hours=1))
    sensitive = await _capture(
        session, mock_user,
        "My therapist said my anxiety medication dose changes Friday.",
        BASE + timedelta(hours=2))
    # Private policy lands after record time: DX bulk lineage must
    # block exactly this ref of the DY-coalesced batch.
    session.add(MemoryPolicy(
        user_id=mock_user.id, target_type="capture",
        target_id=private.id, visibility="private"))
    await session.commit()

    jobs = await _drain(session)
    assert len(jobs) == 1  # coalesced
    assert len(calls) == 1
    prompt = json.dumps(calls[0])
    assert "Parser progress" in prompt
    assert "Private diary" not in prompt
    assert "therapist" not in prompt
    # Per-capture egress: only the kept capture, batch_size 1.
    egress = [r for r in await _ledger(session, mock_user, "model_egress")
              if r.detail.get("purpose") == "incremental_interpretation"]
    assert [r.target_id for r in egress] == [str(kept.id)]
    assert egress[0].detail["batch_size"] == 1
    withheld = [r for r in await _ledger(session, mock_user, "model_withheld")
                if r.detail.get("purpose") == "incremental_interpretation"]
    assert [r.target_id for r in withheld] == [str(sensitive.id)]
    # DX depend upsert: merged-scope edges exist exactly once, and a
    # reading edge exists for the kept capture only.
    deps = list((await session.execute(select(MemoryDependency).where(
        MemoryDependency.owner_user_id == mock_user.id))).scalars())
    scope_edges = [(d.source_id, d.target_id) for d in deps
                   if d.target_type == "dirty_scope"
                   and d.source_type == "capture"]
    assert len(scope_edges) == len(set(scope_edges))
    readings = list((await session.execute(
        select(MemoryReading))).scalars())
    assert {r.capture_id for r in readings} == {kept.id}
    assert any(d.target_type == "memory_reading"
               and d.source_type == "evidence_span" for d in deps)
    # One usage row for the batch; DX cap slices count it once and
    # equal the legacy _spent() oracle; cap breach names the purpose.
    usages = list((await session.execute(select(AIUsage).where(
        AIUsage.operation == "incremental_interpretation"))).scalars())
    assert len(usages) == 1
    now = datetime.now(UTC).replace(tzinfo=None)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    slices = await _spent_slices(
        session, mock_user.id, day_start=day_start,
        month_start=month_start, purpose=Purpose.INTERPRET)
    assert slices["day"] == pytest.approx(
        await _spent(session, mock_user.id, day_start))
    assert slices["day_purpose"] == pytest.approx(await _spent(
        session, mock_user.id, day_start, purpose=Purpose.INTERPRET))
    session.add(AIUsage(
        owner_user_id=mock_user.id, provider="t", model="t",
        purpose="interpret", surface="background", cost=0.05,
        shadow_cost=0.0, created_at=now))
    await session.commit()
    monkeypatch.setattr(
        settings, "AI_PURPOSE_DAILY_CAP_INTERPRET_USD", 0.01)
    with pytest.raises(DailyBudgetReached, match="purpose_daily:interpret"):
        await check_caps(
            session, mock_user.id, purpose=Purpose.INTERPRET,
            surface=Surface.BACKGROUND, estimated_usd=0.0)


# ------------------------------------------- DZ x EB merge walls

async def test_dz_eb_cross_detector_never_pairs_multi_person(
        session, mock_user):
    # Circle-detector row whose kind was converted to a life-area
    # kind, same label as a project: EB same-label pairing must not
    # propose identity-merging the members into the project.
    circle = _structure(
        mock_user.id, kind="employment", detector="person_circle",
        label=CIRCLE_LABEL, pattern={"people": PEOPLE})
    project = _structure(
        mock_user.id, kind="project", detector="project",
        label=CIRCLE_LABEL)
    # Sanity: a genuine EB pair still pairs.
    job = _structure(mock_user.id, kind="employment", detector="org_role",
                     label="Sunshine Daycare")
    proj2 = _structure(mock_user.id, kind="project", detector="project",
                       label="Sunshine Daycare")
    session.add_all([circle, project, job, proj2])
    await session.flush()
    pairs = await structure_candidate_pairs(session, mock_user.id)
    paired = [{str(x.id), str(y.id)} for _k, _p, (x, y) in pairs]
    assert {str(circle.id), str(project.id)} not in paired
    assert {str(job.id), str(proj2.id)} in paired


async def test_dz_eb_area_card_and_stale_card_cannot_merge_circle(
        session, mock_user):
    maya = Entity(owner_user_id=mock_user.id, entity_type="person",
                  name="Maya Dev", canonical_key="maya dev",
                  data={}, confidence=0.9)
    priya = Entity(owner_user_id=mock_user.id, entity_type="person",
                   name="Priya N", canonical_key="priya n",
                   data={}, confidence=0.9)
    legacy_entity = Entity(
        owner_user_id=mock_user.id, entity_type="organization",
        name=CIRCLE_LABEL, canonical_key=CIRCLE_LABEL, data={},
        confidence=0.8)
    session.add_all([maya, priya, legacy_entity])
    await session.flush()
    legacy = _structure(
        mock_user.id, kind="employment", detector="person_circle",
        label=CIRCLE_LABEL, pattern={"people": PEOPLE}, state="ratified")
    legacy.entity_id = legacy_entity.id
    area = LifeArea(
        user_id=mock_user.id, slug="legacy-circle", name=CIRCLE_LABEL,
        definition={"source": "inferred_ratified",
                    "structure_id": str(legacy.id),
                    "kind": "employment"},
        is_active=True)
    session.add_all([legacy, area])
    await session.flush()
    legacy.life_area_id = area.id
    project = _structure(
        mock_user.id, kind="project", detector="project",
        label=CIRCLE_LABEL)
    session.add(project)
    await session.flush()
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=project.id, decision="ratify")
    await session.flush()
    # Duplicate name is stamped owner-visible, but no merge card is
    # raised against a multi-person side.
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "structure_merge"))).scalars())
    assert cards == []
    # A pre-existing/stale card for the pair still cannot merge them.
    stale = ReviewItem(
        user_id=mock_user.id, kind="structure_merge",
        source_type="life_area_duplicate", source_id=uuid.uuid4(),
        title=f'Are the two "{CIRCLE_LABEL}" areas the same?',
        consequential=True, status="pending",
        payload={"pair_kind": "structure",
                 "pair_key": pair_key("structure", legacy.id, project.id),
                 "left_id": str(legacy.id), "right_id": str(project.id),
                 "reason": "same_name_life_area",
                 "auto_apply": False, "decision_authority": "user_only"},
        choices=[{"id": "accept", "label": "Merge into one"},
                 {"id": "reject", "label": "Keep both separate"}])
    session.add(stale)
    await session.flush()
    with pytest.raises(ValueError, match="person_circle|explicit"):
        await decide_review_item(session, stale, "accept")
    await session.refresh(legacy)
    await session.refresh(project)
    await session.refresh(maya)
    await session.refresh(priya)
    assert legacy.state == "ratified"
    assert project.state == "ratified"
    assert maya.is_superseded is False
    assert priya.is_superseded is False


async def test_dz_eb_circle_circle_merge_keeps_members_distinct(
        session, mock_user):
    maya = Entity(owner_user_id=mock_user.id, entity_type="person",
                  name="Maya Dev", canonical_key="maya dev",
                  data={}, confidence=0.9)
    priya = Entity(owner_user_id=mock_user.id, entity_type="person",
                   name="Priya N", canonical_key="priya n",
                   data={}, confidence=0.9)
    session.add_all([maya, priya])
    await session.flush()
    circles = []
    for _ in range(2):
        circle = _structure(
            mock_user.id, kind="person_circle", detector="person_circle",
            label=CIRCLE_LABEL, pattern={"people": PEOPLE})
        session.add(circle)
        await session.flush()
        await decide_structure(
            session, owner_user_id=mock_user.id, structure_id=circle.id,
            decision="choose:person_circle")
        circles.append(circle)
    await session.flush()
    card = ReviewItem(
        user_id=mock_user.id, kind="structure_merge",
        source_type="merge_adjudication", source_id=uuid.uuid4(),
        title="Are these the same circle?", consequential=True,
        status="pending",
        payload={"pair_kind": "circle",
                 "pair_key": pair_key("circle", circles[0].id,
                                      circles[1].id),
                 "left_id": str(circles[0].id),
                 "right_id": str(circles[1].id),
                 "reason": "circle_member_jaccard",
                 "auto_apply": False, "decision_authority": "user_only"},
        choices=[{"id": "accept", "label": "Merge"},
                 {"id": "reject", "label": "Keep separate"}])
    session.add(card)
    await session.flush()
    await decide_review_item(session, card, "accept")
    await session.flush()
    for person in (maya, priya):
        await session.refresh(person)
        assert person.is_superseded is False
    survivor = next(c for c in circles if c.state == "ratified")
    entity = await session.get(Entity, survivor.entity_id)
    assert entity.entity_type == "person_circle"
    assert entity.data["members_distinct"] is True
    assert entity.data["identity_merge"] is False
    relations = list((await session.execute(select(Relation).where(
        Relation.predicate == "member_of",
        Relation.object_id == entity.id))).scalars())
    assert {maya.id, priya.id} <= {r.subject_id for r in relations}


# ------------------------------------------- EA x EB/DZ pile walls

def _item(kind, title, *, confidence=0.9, consequential=False,
          payload=None, source_type="test", expires_at=None,
          age_days=0):
    now = datetime(2027, 1, 20, 12, 0)
    return SimpleNamespace(
        id=uuid.uuid4(), kind=kind, title=title, payload=payload or {},
        confidence=confidence, priority="normal",
        consequential=consequential, source_type=source_type,
        source_id=uuid.uuid4(), expires_at=expires_at,
        created_at=now - timedelta(days=age_days), status="pending")


def test_ea_eb_dz_pile_accounting_and_dedupe():
    now = datetime(2027, 1, 20, 12, 0)
    pile = [_item("entity_merge", f"Merge distinct person{i} kappa{i}?",
                  confidence=0.9 - i * 0.01) for i in range(12)]
    key = "structure:aaaaaaaa:bbbbbbbb"
    eb_card = _item(
        "structure_merge",
        'Are the two "Sunshine Daycare" areas the same?',
        consequential=True, source_type="life_area_duplicate",
        payload={"pair_kind": "structure", "pair_key": key,
                 "reason": "same_name_life_area"})
    adjudication_card = _item(
        "structure_merge",
        'Are "Sunshine Daycare" and "Sunshine Daycare" the same?',
        consequential=True, source_type="merge_adjudication",
        payload={"pair_kind": "structure", "pair_key": key,
                 "reason": "same_label_cross_detector"})
    det_circle = _item(
        "inferred_structure", "A circle of people: maya dev, priya n",
        source_type="inferred_structure",
        payload={"kind": "person_circle",
                 "label": "Circle: maya dev, priya n",
                 "structure_id": str(uuid.uuid4())})
    llm_circle = _item(
        "inferred_structure", "maya dev, priya n",
        source_type="model_layer",
        payload={"structure_kind": "person_circle",
                 "label": "maya dev, priya n"})
    expired_merge = _item(
        "structure_merge", 'Are the two "Old Place" areas the same?',
        consequential=True, source_type="life_area_duplicate",
        expires_at=now - timedelta(days=1),
        payload={"pair_kind": "structure",
                 "pair_key": "structure:cccccccc:dddddddd",
                 "reason": "same_name_life_area"})
    expired_plain = _item(
        "inferred_structure", "Expired structure proposal",
        expires_at=now - timedelta(days=1),
        payload={"kind": "routine", "label": "Expired thing"})
    pile += [eb_card, adjudication_card, det_circle, llm_circle,
             expired_merge, expired_plain]
    plan = plan_asks(pile, now=now)
    acct = plan.accounting()
    assert acct["accounted_rows"] == acct["pending_rows"] == len(pile)
    assert len(plan.cards) <= FRONT_SIZE  # no exempt tiers in pile
    assert acct["suppressed_rows"] == 1
    assert plan.suppressed_reasons[str(expired_plain.id)] == "expired"
    all_cards = plan.cards + plan.waiting
    # EB card + adjudication card for one pair = one decision card.
    merge_cards = [c for c in all_cards
                   if (c.representative.payload or {}).get("pair_key")
                   == key]
    assert len(merge_cards) == 1
    assert merge_cards[0].member_count == 2
    # Det/llm circle cards dedupe across Circle: framing.
    circle_cards = [c for c in all_cards
                    if det_circle.id in {m.id for m in c.members}]
    assert len(circle_cards) == 1
    assert {m.id for m in circle_cards[0].members} == {
        det_circle.id, llm_circle.id}
    # Consequential merge card never suppressed, however old/expired.
    assert any(expired_merge.id in {m.id for m in c.members}
               for c in all_cards)
    assert all(c.bucket_reason in {"front", "rank_overflow", "decayed"}
               for c in all_cards)


# ------------------------------------------- DY x EB withhold walls

async def test_eb_aggregation_never_folds_targeted_rows(
        session, mock_user):
    session.add(mock_user)
    await session.flush()
    capture_id = uuid.uuid4()
    await record_model_withheld(
        session, mock_user.id, purpose="longitudinal_synthesis",
        provider="fireworks", model="m", remote=True,
        sensitive_categories=["health"], fallback="local_or_none",
        target_type="capture", target_id=capture_id)
    for _ in range(2):
        await record_model_withheld(
            session, mock_user.id, purpose="longitudinal_synthesis",
            provider="fireworks", model="m", remote=True,
            sensitive_categories=["health"],
            fallback="deterministic_summary_deferred",
            excluded_items=1, aggregate_window_hours=24.0)
    await session.commit()
    rows = await _ledger(session, mock_user, "model_withheld")
    targeted = [r for r in rows if r.target_id == str(capture_id)]
    aggregated = [r for r in rows if r.target_id is None]
    assert len(targeted) == 1
    assert "aggregated_count" not in targeted[0].detail
    assert len(aggregated) == 1
    assert aggregated[0].detail["aggregated_count"] == 2
    summary = await egress_summary(session, mock_user.id)
    assert summary["withheld_rows"] == 2
    assert summary["withheld_calls"] == 3


async def test_dy_cache_and_sensitive_duplicate_vs_aggregation(
        session, mock_user, monkeypatch):
    calls = _scripted(monkeypatch)
    session.add(mock_user)
    await session.flush()
    # Pre-existing EB aggregated synthesis withhold (standing state).
    await record_model_withheld(
        session, mock_user.id, purpose="longitudinal_synthesis",
        provider="fireworks", model="m", remote=True,
        sensitive_categories=["health"],
        fallback="deterministic_summary_deferred", excluded_items=1,
        aggregate_window_hours=24.0)
    await session.commit()

    clean_text = "I need to finish the Atlas parser."
    sensitive_text = (
        "My therapist said my anxiety medication dose changes Friday.")
    await _capture(session, mock_user, clean_text, BASE)
    await _drain(session)
    assert len(calls) == 1
    await _capture(session, mock_user, sensitive_text,
                   BASE + timedelta(hours=3))
    await _drain(session)
    assert len(calls) == 1  # withheld, no call
    # Identical sensitive duplicate: never cache-served, withheld
    # again as its own per-capture row.
    dup_sensitive = await _capture(
        session, mock_user, sensitive_text, BASE + timedelta(hours=3))
    jobs = await _drain(session)
    assert len(calls) == 1
    assert jobs[-1].output_refs["coverage"] == "withheld"
    await session.refresh(dup_sensitive)
    assert dup_sensitive.classification["reading"]["status"] == "withheld"
    # Identical clean duplicate: cache-served, zero ledger growth.
    egress_before = len(await _ledger(session, mock_user, "model_egress"))
    withheld_before = len(
        await _ledger(session, mock_user, "model_withheld"))
    dup_clean = await _capture(session, mock_user, clean_text, BASE)
    jobs = await _drain(session)
    assert len(calls) == 1
    assert jobs[-1].output_refs["coverage"] == "cached"
    assert len(await _ledger(session, mock_user, "model_egress")) \
        == egress_before
    assert len(await _ledger(session, mock_user, "model_withheld")) \
        == withheld_before
    await session.refresh(dup_clean)
    assert dup_clean.classification["reading"]["status"] == "completed"
    # DY per-capture withheld rows stayed targeted and separate; the
    # EB aggregated row was never folded into or bumped by them.
    rows = await _ledger(session, mock_user, "model_withheld")
    dy_rows = [r for r in rows
               if r.detail.get("purpose") == "incremental_interpretation"]
    assert len(dy_rows) == 2
    assert all(r.target_type == "capture" and r.target_id
               for r in dy_rows)
    assert all("aggregated_count" not in r.detail for r in dy_rows)
    eb_rows = [r for r in rows
               if r.detail.get("purpose") == "longitudinal_synthesis"]
    assert len(eb_rows) == 1
    assert eb_rows[0].detail["aggregated_count"] == 1


async def test_dx_lazy_openai_seam_still_resolves_module_global(
        session, mock_user, monkeypatch):
    # DX lazy imports: embeddings must resolve ai.AsyncOpenAI (the
    # seam tests/overrides patch), not a local openai import that
    # would egress to the real client.
    from app.services import ai
    from app.services.model_router import ModelDeployment, ModelRole

    deployment = ModelDeployment(
        role=ModelRole.EMBEDDING, provider="openrouter",
        model="openrouter/embed-1", api_key="test-key",
        api_base="https://api.example.com/v1", embedding_dimensions=3)
    monkeypatch.setattr(
        ai.model_router, "require", lambda role: [deployment])

    class FakeEmbeddings:
        async def create(self, *, model, input):
            return SimpleNamespace(
                data=[SimpleNamespace(index=0, embedding=[0.1, 0.2, 0.3])],
                usage=SimpleNamespace(prompt_tokens=4))

    monkeypatch.setattr(ai, "AsyncOpenAI", lambda **kw: SimpleNamespace(
        embeddings=FakeEmbeddings()))
    vectors = await ai.embeddings_with_fallback(
        ["parser note"], db_session=session, owner_user_id=mock_user.id)
    assert vectors == [[0.1, 0.2, 0.3]]
    rows = [r for r in await _ledger(session, mock_user, "model_egress")
            if r.detail.get("purpose") == "legacy_embedding"]
    assert len(rows) == 1
