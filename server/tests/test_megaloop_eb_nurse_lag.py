"""EB nurse p2 lag (c27 partial ~day10): duplicate life areas,
withdrawn churn, sensitive-withhold volume.

Synthetic only. Consent wall unchanged throughout: blocked text
never egresses; what changes is granularity (per-item partition,
aggregated accounting) and proposal surfacing (merge card, never a
silent merge of distinct same-name orgs).
"""

import json
import uuid

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.context import ContextLink, LifeArea, ReviewItem
from app.models.inference import InferredStructure
from app.models.ownership import AgentAuditEvent
from app.services.egress_ledger import (
    SensitiveEgressBlocked,
    egress_summary,
)
from app.services.inbox import decide_review_item
from app.services.inference import _below_floor_state, decide_structure
from app.services.memory_synthesis import (
    _partition_observations,
    synthesize_memory,
)
from app.services.merge_adjudication import structure_candidate_pairs

pytestmark = [pytest.mark.integration]


def _structure(owner_id, *, kind, detector, label="Sunshine Daycare",
               pattern=None, state="proposed"):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=0.7, label_confidence=0.6,
        pattern=pattern or {}, evidence_day_count=5,
        source_kinds=["calendar"],
        derivation_key=f"eb:{kind}:{uuid.uuid4().hex[:8]}",
        detector=detector)


async def _areas(session, owner_id):
    return list((await session.execute(select(LifeArea).where(
        LifeArea.user_id == owner_id))).scalars())


# ------------------------------------------------- duplicate life areas

async def test_same_name_ratify_proposes_merge_never_silent(
        session, mock_user):
    job = _structure(mock_user.id, kind="employment", detector="org_role")
    proj = _structure(mock_user.id, kind="project", detector="project")
    session.add_all([job, proj])
    await session.flush()
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=job.id, decision="ratify")
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=proj.id, decision="ratify")
    await session.flush()

    areas = await _areas(session, mock_user.id)
    # Both minted (distinct until owner says same), both stamped.
    assert len(areas) == 2
    assert all(a.is_active for a in areas)
    assert all((a.definition or {}).get("duplicate_name", {})
               .get("status") == "proposal_open" for a in areas)
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.kind == "structure_merge",
        ReviewItem.source_type == "life_area_duplicate"))).scalars())
    assert len(cards) == 1
    assert cards[0].payload["reason"] == "same_name_life_area"
    assert cards[0].payload["decision_authority"] == "user_only"

    # A link on the weaker area moves on accepted merge; one area left.
    weaker_area_id = proj.life_area_id
    session.add(ContextLink(
        life_area_id=weaker_area_id, target_type="event",
        target_id=uuid.uuid4(), role="member",
        source="inferred_ratified", confidence=0.7, data={}))
    await session.flush()
    await decide_review_item(session, cards[0], "accept")
    await session.flush()
    areas = await _areas(session, mock_user.id)
    active = [a for a in areas if a.is_active]
    assert len(active) == 1
    links = list((await session.execute(select(ContextLink).where(
        ContextLink.life_area_id == active[0].id))).scalars())
    assert len(links) == 1


async def test_exact_identity_reuses_area_no_duplicate(session, mock_user):
    pattern = {"identity_key": "org_role:org:place:sunshine"}
    a = _structure(mock_user.id, kind="employment", detector="org_role",
                   pattern=dict(pattern))
    b = _structure(mock_user.id, kind="client", detector="org_role",
                   pattern=dict(pattern))
    session.add_all([a, b])
    await session.flush()
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=a.id, decision="ratify")
    await decide_structure(session, owner_user_id=mock_user.id,
                           structure_id=b.id, decision="ratify")
    await session.flush()
    assert len(await _areas(session, mock_user.id)) == 1
    assert a.life_area_id == b.life_area_id


async def test_cross_detector_same_label_pairs_for_adjudication(
        session, mock_user):
    job = _structure(mock_user.id, kind="employment", detector="org_role",
                     state="ratified")
    proj = _structure(mock_user.id, kind="project", detector="project",
                      state="ratified")
    session.add_all([job, proj])
    await session.flush()
    pairs = await structure_candidate_pairs(session, mock_user.id)
    assert any(p.reason == "same_label_cross_detector"
               and {str(x.id), str(y.id)} == {str(job.id), str(proj.id)}
               for _k, p, (x, y) in pairs)
    # Pairing merged nothing.
    assert job.state == proj.state == "ratified"


# ------------------------------------------------------- withdrawn churn

def test_below_floor_hysteresis_and_reason():
    pattern: dict = {}
    # First near-floor dip: tentative candidate, named hold, no withdraw.
    assert _below_floor_state(0.35, pattern) == "candidate"
    assert pattern["proposal_holds"] == ["below_forming_floor"]
    assert "withdrawn_reason" not in pattern
    # Second consecutive dip: withdrawn, with reason recorded.
    assert _below_floor_state(0.35, pattern) == "withdrawn"
    assert pattern["withdrawn_reason"] == "below_forming_floor"
    # Deep drop withdraws at once, also with reason.
    deep: dict = {}
    assert _below_floor_state(0.10, deep) == "withdrawn"
    assert deep["withdrawn_reason"] == "below_forming_floor"


# ------------------------------------------------ sensitive-withhold volume

def _obs(quote):
    return {"claim_id": str(uuid.uuid4()), "kind": "attribute",
            "predicate": "notes", "value": {}, "quote": quote,
            "statement": quote, "source_type": "note",
            "source_id": "s1", "observed_at": "2027-01-04T12:00:00"}


def test_partition_excludes_only_blocked_items():
    included, excluded, blocked = _partition_observations(
        [_obs("Daycare drop-off for Noah at 08:15"),
         _obs("Prepare union bargaining notes for local 221"),
         _obs("Medication rounds on 4-west unit")],
        consent={})
    assert [o["quote"] for o in included] == [
        "Daycare drop-off for Noah at 08:15"]
    assert excluded == {"politics_union": 1, "health": 1}
    assert set(blocked) == {"politics_union", "health"}
    # Consent-on restores that category only.
    included, excluded, _ = _partition_observations(
        [_obs("Prepare union bargaining notes")],
        consent={"politics_union": True})
    assert len(included) == 1 and excluded == {}


def _helper(tmp_path, contents):
    argv_file = tmp_path / "argv.json"
    count_file = tmp_path / "count.txt"
    script = tmp_path / "chat.py"
    payloads = [{
        "served_model": "deepseek-v4p1-flash-1214",
        "content": content, "input_tokens": 100, "output_tokens": 10,
        "cost_usd": 0.00045, "latency_ms": 5} for content in contents]
    script.write_text(
        "import json, sys\n"
        f"payloads = {payloads!r}\n"
        f"count_file = {str(count_file)!r}\n"
        "try:\n    n = int(open(count_file).read())\nexcept Exception:\n"
        "    n = 0\n"
        "open(count_file, 'w').write(str(n + 1))\n"
        f"open({str(argv_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        "print(json.dumps(payloads[min(n, len(payloads) - 1)]))\n")
    return script, argv_file, count_file


async def test_synthesis_partial_partition_serves_rest(
        session, mock_user, monkeypatch, tmp_path):
    clean = _obs("Daycare drop-off for Noah at 08:15")
    insight = {"insights": [{
        "kind": "reported", "text": "Daycare drop-off is routine.",
        "support": [{"claim_id": clean["claim_id"],
                     "quote": "Daycare drop-off for Noah"}]}]}
    script, argv_file, _ = _helper(tmp_path, [json.dumps(insight)])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    out = await synthesize_memory(
        session, owner=mock_user.id, run_id=uuid.uuid4(),
        observations=[clean,
                      _obs("Prepare union bargaining notes for local 221")])
    await session.commit()
    assert out[0]["text"] == "Daycare drop-off is routine."
    # Blocked text never egressed.
    assert "bargaining" not in argv_file.read_text()
    egress = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "model_egress"))).scalars())
    assert len(egress) == 1
    assert egress[0].detail["excluded"] == {"sensitive:politics_union": 1}
    summary = await egress_summary(session, mock_user.id)
    assert summary["withheld_categories"]["politics_union"] == 1
    assert "politics_union" in summary["withheld_reason"]


async def test_all_blocked_withheld_rows_aggregate(
        session, mock_user, monkeypatch, tmp_path):
    script, _, count_file = _helper(tmp_path, ['{"insights": []}'])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    for _ in range(3):
        with pytest.raises(SensitiveEgressBlocked):
            await synthesize_memory(
                session, owner=mock_user.id, run_id=uuid.uuid4(),
                observations=[
                    _obs("Prepare union bargaining notes for local 221")])
        await session.commit()
    assert not count_file.exists()  # zero helper calls
    withheld = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "model_withheld"))).scalars())
    # One row, exact count, owner-visible reason (was: one row/scope).
    assert len(withheld) == 1
    assert withheld[0].detail["aggregated_count"] == 3
    assert withheld[0].detail["excluded_items"] == 3
    assert "politics_union" in withheld[0].detail["withheld_reason"]
    summary = await egress_summary(session, mock_user.id)
    assert summary["withheld_rows"] == 1
    assert summary["withheld_calls"] == 3
    assert summary["withheld_by_purpose"] == {
        "longitudinal_synthesis": 3}
