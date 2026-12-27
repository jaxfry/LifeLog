"""INTEGRATION-27 cross-walls: DV (latency/batching) x DW (synthesis/ask seam).

DV made reasoning-off + per-purpose max_tokens the helper contract
(argv[3]=budget, argv[4]=effort); DW routed synthesis/ask through
that helper but called complete() with no purpose, so those lanes
inherited the flat 8192 ceiling DV exists to kill. Also pinned:
batch extraction/labeller through the real helper client keep
per-capture/one-row ledgers, caps refuse before any helper call,
and DW consent/cap walls still bind with DV argv in force.
Mock helper only; synthetic; no network.
"""

import json
import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.captures import Capture
from app.models.inference import InferredStructure
from app.models.ownership import AgentAuditEvent
from app.services.ask_pipeline import AskCandidate, make_llm_answered_checker
from app.services.cost_controls import DailyBudgetReached
from app.services.egress_ledger import SensitiveEgressBlocked
from app.services.fireworks_client import PINNED_MODEL
from app.services.memory_synthesis import synthesize_memory
from app.services.model_lanes import set_ratification
from app.services.model_wiring import run_extraction_sweep
from app.services.structure_labelling import (
    resolve_production_labeller,
    run_labelling_batch,
)

NOW = datetime(2027, 1, 4, 12, 0)
FLAGS = ("MODEL_NIGHTLY_ENABLED", "MODEL_EXTRACTION_ENABLED",
         "MODEL_STAKES_ENABLED", "MODEL_BRIEF_PHRASING_ENABLED",
         "MODEL_ASK_PIPELINE_ENABLED",
         "AUTOMATIC_MEMORY_SYNTHESIS_ENABLED")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for flag in FLAGS:
        monkeypatch.setattr(settings, flag, None)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", None)
    monkeypatch.setattr(settings, "FIREWORKS_MODEL", PINNED_MODEL)
    monkeypatch.setattr(settings, "FIREWORKS_REASONING_EFFORT", None,
                        raising=False)
    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    for key in ("OPENROUTER_API_KEY", "GEMINI_API_KEY",
                "OPENCODE_ZEN_API_KEY", "HACK_CLUB_AI_API_KEY"):
        monkeypatch.setattr(settings, key, None, raising=False)


def _helper(tmp_path, contents):
    """Mock chat.py: pops one content per call, records argv+calls."""
    argv_file = tmp_path / "argv.json"
    count_file = tmp_path / "count.txt"
    script = tmp_path / "chat.py"
    payloads = [{
        "served_model": "deepseek-v4p1-flash-1214",
        "model": "deepseek-v4p1-flash-1214",
        "content": content,
        "usage": {"prompt_tokens": 1000, "completion_tokens": 500,
                  "total_tokens": 1500, "cost": 0.00045},
    } for content in contents]
    script.write_text(
        "import json, sys, pathlib\n"
        f"count_file = pathlib.Path({str(count_file)!r})\n"
        "n = int(count_file.read_text()) if count_file.exists() else 0\n"
        "count_file.write_text(str(n + 1))\n"
        f"open({str(argv_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        f"payloads = {payloads!r}\n"
        "print(json.dumps(payloads[min(n, len(payloads) - 1)]))\n")
    return script, argv_file, count_file


def _calls(count_file):
    return int(count_file.read_text()) if count_file.exists() else 0


async def _audits(session, owner_id, action):
    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner_id))).scalars())
    return [r for r in rows if r.action == action]


def _observation(claim_id, quote):
    return {"claim_id": str(claim_id), "kind": "attribute",
            "predicate": "studies", "value": {}, "quote": quote,
            "statement": quote, "source_type": "note",
            "source_id": "s1", "observed_at": "2027-01-04T12:00:00"}


@pytest.mark.asyncio
async def test_synthesis_and_ask_get_dv_budget_and_reasoning_none(
        session, mock_user, monkeypatch, tmp_path):
    claim_id = uuid.uuid4()
    insight = {"insights": [{
        "kind": "reported", "text": "Studies calculus.",
        "support": [{"claim_id": str(claim_id),
                     "quote": "I study calculus"}]}]}
    script, argv_file, _ = _helper(
        tmp_path, [json.dumps(insight), '{"c1": false}'])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))

    out = await synthesize_memory(
        session, owner=mock_user.id, run_id=uuid.uuid4(),
        observations=[_observation(claim_id, "I study calculus daily")])
    await session.commit()
    assert out[0]["text"] == "Studies calculus."
    argv = json.loads(argv_file.read_text())
    assert argv[0] == PINNED_MODEL
    assert argv[2] == "2048"  # synthesis budget, not flat 8192
    assert argv[3] == "none"  # reasoning off reaches DW lane

    checker = make_llm_answered_checker(
        session, owner_user_id=mock_user.id)
    candidate = AskCandidate(
        id="c1", claim="Calculus is a real project in your life",
        evidence="Seen on 3 days", why_checked="Records do not settle it",
        p=0.7, unlocks=2.0, cost_of_wrong=2.0, kind=2, form="ratify")
    assert await checker("evidence", [candidate]) == {"c1": False}
    await session.commit()
    argv = json.loads(argv_file.read_text())
    assert argv[2] == "512"  # ask verdict budget (lane estimate)
    assert argv[3] == "none"


@pytest.mark.asyncio
async def test_synthesis_ask_walls_bind_before_helper(
        session, mock_user, monkeypatch, tmp_path):
    # Consent: sensitive synthesis withheld, zero calls/egress.
    script, _, count_file = _helper(tmp_path, ['{"insights": []}'])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    with pytest.raises(SensitiveEgressBlocked):
        await synthesize_memory(
            session, owner=mock_user.id, run_id=uuid.uuid4(),
            observations=[_observation(
                uuid.uuid4(), "Therapy appointment booking due Jan 13")])
    await session.commit()
    assert _calls(count_file) == 0
    assert await _audits(session, mock_user.id, "model_egress") == []
    assert len(await _audits(session, mock_user.id, "model_withheld")) == 1

    # Caps: ask checker refused before helper + egress row.
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", 0.001)
    checker = make_llm_answered_checker(
        session, owner_user_id=mock_user.id)
    candidate = AskCandidate(
        id="c1", claim="Calculus is a real project in your life",
        evidence="Seen on 3 days", why_checked="Records do not settle it",
        p=0.7, unlocks=2.0, cost_of_wrong=2.0, kind=2, form="ratify")
    with pytest.raises(DailyBudgetReached):
        await checker("evidence", [candidate])
    await session.commit()
    assert _calls(count_file) == 0
    assert await _audits(session, mock_user.id, "model_egress") == []


@pytest.mark.asyncio
async def test_batch_extraction_ledger_via_helper_and_cap_refusal(
        session, mock_user, monkeypatch, tmp_path):
    from app.services.fireworks_client import FireworksHelperModelClient

    for i in range(3):
        session.add(Capture(
            user_id=mock_user.id, kind="note", status="ready",
            captured_at=NOW, timezone="UTC", subject_kind="self",
            text_content=f"Homework {i} due Jan 1{i}"))
    await session.commit()
    script, argv_file, count_file = _helper(tmp_path, [json.dumps(
        {"captures": [{"index": i, "obligations": []}
                      for i in range(3)]})])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))

    swept = await run_extraction_sweep(
        session, client=FireworksHelperModelClient(), now=NOW)
    await session.commit()
    assert swept["captures"] == 3 and swept["failed"] == 0
    assert _calls(count_file) == 1  # one batch call for 3 captures
    argv = json.loads(argv_file.read_text())
    assert argv[2] == "3072" and argv[3] == "none"
    egress = await _audits(session, mock_user.id, "model_egress")
    assert len(egress) == 3  # one ledger row per capture
    assert all(r.detail["batch_size"] == 3 for r in egress)
    assert len({r.detail["prompt_hash"] for r in egress}) == 1
    usage = list((await session.execute(select(AIUsage).where(
        AIUsage.owner_user_id == mock_user.id))).scalars())
    assert len(usage) == 1  # usage recorded once for the one call
    assert usage[0].cost == pytest.approx(0.00045)

    # Cap refusal: fresh captures, helper never invoked, no egress.
    for i in range(2):
        session.add(Capture(
            user_id=mock_user.id, kind="note", status="ready",
            captured_at=NOW, timezone="UTC", subject_kind="self",
            text_content=f"Reading {i} due Jan 2{i}"))
    await session.commit()
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", 0.001)
    swept = await run_extraction_sweep(
        session, client=FireworksHelperModelClient(), now=NOW)
    await session.commit()
    assert _calls(count_file) == 1  # unchanged
    assert len(await _audits(session, mock_user.id, "model_egress")) == 3
    statuses = [r.get("status") for r in swept["results"].values()]
    assert statuses.count("budget_capped") == 2  # the fresh captures
    assert "complete" not in statuses


@pytest.mark.asyncio
async def test_labeller_batch_via_helper_one_call_one_row(
        session, mock_user, monkeypatch, tmp_path):
    await set_ratification(session, mock_user.id, ratified=True)
    structures = [InferredStructure(
        owner_user_id=mock_user.id, kind="project",
        label=f"Cluster {i}", state="proposed",
        label_source="detector", label_confidence=0.4,
        existence_confidence=0.8, evidence_day_count=5,
        source_kinds=["capture"], pattern={}, derivation_key=uuid.uuid4().hex, detector="test") for i in range(4)]
    session.add_all(structures)
    await session.commit()
    labels = {"labels": [{
        "structure_id": str(s.id), "kind": "project",
        "label": f"Named {i}", "label_confidence": 0.9,
        "rationale": "synthetic"} for i, s in enumerate(structures)]}
    script, argv_file, count_file = _helper(
        tmp_path, [json.dumps(labels)])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))

    labeller = await resolve_production_labeller(session, mock_user.id)
    assert labeller is not None
    assert await run_labelling_batch(structures, labeller) == 4
    await session.commit()
    assert _calls(count_file) == 1  # <=12 clusters, one call
    argv = json.loads(argv_file.read_text())
    assert argv[2] == "768" and argv[3] == "none"
    egress = [r for r in await _audits(session, mock_user.id, "model_egress")
              if r.detail.get("purpose") == "structure_labelling"]
    assert len(egress) == 1 and egress[0].detail["batch_size"] == 4
    usage = list((await session.execute(select(AIUsage).where(
        AIUsage.owner_user_id == mock_user.id))).scalars())
    assert len(usage) == 1 and usage[0].cost == pytest.approx(0.00045)

    # Cap refusal: deterministic labels stand, zero calls/egress.
    fresh = [InferredStructure(
        owner_user_id=mock_user.id, kind="project",
        label=f"Other {i}", state="proposed", label_source="detector",
        label_confidence=0.4, existence_confidence=0.8,
        evidence_day_count=5, source_kinds=["capture"], pattern={}, derivation_key=uuid.uuid4().hex, detector="test")
        for i in range(3)]
    session.add_all(fresh)
    await session.commit()
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", 0.001)
    assert await run_labelling_batch(fresh, labeller) == 0
    await session.commit()
    assert _calls(count_file) == 1
    egress = [r for r in await _audits(session, mock_user.id, "model_egress")
              if r.detail.get("purpose") == "structure_labelling"]
    assert len(egress) == 1
