"""DW synthesis/ask seam: Fireworks routing or abstain-once.

Mock helper only -- no network, no raw key. Smoke disease: synthesis
deferred with an ERROR per scope per sweep (110/126 typical) because
ask/synthesis were general-provider lanes in a helper-only config,
and ask queued partial_no_key repeatedly.
"""

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.claims import MemoryClaim
from app.models.intelligence import DerivationAttempt, DirtyScope
from app.models.ownership import AgentAuditEvent
from app.services.amendments import set_sensitive_consent
from app.services.ask_pipeline import (
    AskCandidate,
    AskCheckerUnavailable,
    make_llm_answered_checker,
    run_ask_pipeline,
)
from app.services.consolidation import consolidate_dirty_scopes
from app.services.cost_controls import DailyBudgetReached
from app.services.egress_ledger import SensitiveEgressBlocked
from app.services.fireworks_client import PINNED_MODEL
from app.services.memory_synthesis import (
    SynthesisModelUnavailable,
    synthesize_memory,
)
from app.services.model_lanes import (
    lane_model_configured,
    record_model_queue_once,
    set_ratification,
)
from app.services.model_status import model_status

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
    monkeypatch.setattr(
        settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    for key in ("OPENROUTER_API_KEY", "GEMINI_API_KEY",
                "OPENCODE_ZEN_API_KEY", "HACK_CLUB_AI_API_KEY"):
        monkeypatch.setattr(settings, key, None, raising=False)


def _helper(tmp_path, contents, *, exit_code=0):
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
        "print(json.dumps(payloads[min(n, len(payloads) - 1)]))\n"
        f"sys.exit({exit_code})\n")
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
async def test_synthesis_routes_via_pinned_helper_with_walls(
        session, mock_user, monkeypatch, tmp_path):
    claim_id = uuid.uuid4()
    insight = {"insights": [{
        "kind": "reported", "text": "Studies calculus.",
        "support": [{"claim_id": str(claim_id),
                     "quote": "I study calculus"}]}]}
    script, argv_file, _ = _helper(tmp_path, [json.dumps(insight)])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    assert lane_model_configured("memory_synthesis")
    assert lane_model_configured("ask_pipeline")

    out = await synthesize_memory(
        session, owner=mock_user.id, run_id=uuid.uuid4(),
        observations=[_observation(claim_id, "I study calculus daily")])
    await session.commit()
    assert out[0]["text"] == "Studies calculus."
    argv = json.loads(argv_file.read_text())
    assert argv[0] == PINNED_MODEL  # pinned, never auto/router
    egress = await _audits(session, mock_user.id, "model_egress")
    assert len(egress) == 1
    assert egress[0].detail["purpose"] == "longitudinal_synthesis"
    assert egress[0].detail["provider"] == "fireworks"
    assert egress[0].detail["model"] == PINNED_MODEL
    usage = list((await session.execute(select(AIUsage).where(
        AIUsage.owner_user_id == mock_user.id))).scalars())
    assert len(usage) == 1 and usage[0].provider == "fireworks"
    assert usage[0].cost == pytest.approx(0.00045)
    assert usage[0].data["pricing"] == "measured"
    assert usage[0].data["served_model"] == "deepseek-v4p1-flash-1214"


@pytest.mark.asyncio
async def test_synthesis_sensitive_withheld_and_caps_before_call(
        session, mock_user, monkeypatch, tmp_path):
    claim_id = uuid.uuid4()
    script, _, count_file = _helper(tmp_path, ['{"insights": []}'])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    obs = [_observation(
        claim_id, "Therapy appointment booking due Jan 13")]
    with pytest.raises(SensitiveEgressBlocked):
        await synthesize_memory(
            session, owner=mock_user.id, run_id=uuid.uuid4(),
            observations=obs)
    await session.commit()
    assert _calls(count_file) == 0  # zero helper calls, zero egress
    assert await _audits(session, mock_user.id, "model_egress") == []
    withheld = await _audits(session, mock_user.id, "model_withheld")
    assert len(withheld) == 1
    assert withheld[0].detail["provider"] == "fireworks"

    await set_sensitive_consent(session, mock_user.id, {"health": True})
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", 0.001)
    with pytest.raises(DailyBudgetReached):
        await synthesize_memory(
            session, owner=mock_user.id, run_id=uuid.uuid4(),
            observations=obs)
    await session.commit()
    assert _calls(count_file) == 0  # cap refused before helper+ledger
    assert await _audits(session, mock_user.id, "model_egress") == []


@pytest.mark.asyncio
async def test_synthesis_ungrounded_reply_repairs_once_then_abstains(
        session, mock_user, monkeypatch, tmp_path):
    claim_id = uuid.uuid4()
    bad = {"insights": [{
        "kind": "reported", "text": "Invented.",
        "support": [{"claim_id": str(claim_id),
                     "quote": "never said this"}]}]}
    script, _, count_file = _helper(
        tmp_path, [json.dumps(bad), json.dumps(bad)])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    with pytest.raises(SynthesisModelUnavailable) as excinfo:
        await synthesize_memory(
            session, owner=mock_user.id, run_id=uuid.uuid4(),
            observations=[_observation(claim_id, "I study calculus")])
    assert excinfo.value.reason == "synthesis_reply_unusable"
    assert _calls(count_file) == 2  # one repair, bounded, no storm


@pytest.mark.asyncio
async def test_ask_checker_routes_via_helper_and_abstains_unconfigured(
        session, mock_user, monkeypatch, tmp_path):
    candidate = AskCandidate(
        id="c1", claim="Calculus is a real project in your life",
        evidence="Seen on 3 days", why_checked="Records do not settle it",
        p=0.7, unlocks=2.0, cost_of_wrong=2.0, kind=2, form="ratify")

    # Neither transport: typed abstention, honest pipeline label.
    checker = make_llm_answered_checker(
        session, owner_user_id=mock_user.id)
    with pytest.raises(AskCheckerUnavailable):
        await checker("evidence", [candidate])
    result = await run_ask_pipeline(
        [candidate], evidence_summary="evidence",
        suppression_patterns=[], answered_checker=checker)
    assert result.selected == []
    assert result.checker_error == "model_unconfigured"

    script, argv_file, count_file = _helper(
        tmp_path, ['{"c1": false}'])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    verdicts = await checker("evidence", [candidate])
    await session.commit()
    assert verdicts == {"c1": False}
    assert json.loads(argv_file.read_text())[0] == PINNED_MODEL
    egress = await _audits(session, mock_user.id, "model_egress")
    assert len(egress) == 1
    assert egress[0].detail["purpose"] == "ask_pipeline"
    assert egress[0].detail["provider"] == "fireworks"
    usage = list((await session.execute(select(AIUsage).where(
        AIUsage.owner_user_id == mock_user.id))).scalars())
    assert len(usage) == 1
    assert usage[0].operation == "model_lane:ask_pipeline"
    assert usage[0].cost == pytest.approx(0.00045)

    # Sensitive candidate, no consent: withheld, zero further calls.
    sensitive = AskCandidate(
        id="c2", claim="Therapy appointment is a real routine",
        evidence="Seen on 3 days", why_checked="Records do not settle it",
        p=0.7, unlocks=2.0, cost_of_wrong=2.0, kind=2, form="ratify")
    with pytest.raises(SensitiveEgressBlocked):
        await checker("evidence", [sensitive])
    await session.commit()
    assert _calls(count_file) == 1
    assert len(await _audits(session, mock_user.id, "model_withheld")) == 1


async def _seed_scope(session, owner_id, quote="I study calculus daily"):
    claim = MemoryClaim(
        owner_user_id=owner_id, kind="attribute", predicate="studies",
        value={"topic": "calculus"}, quality_score=0.95,
        reconciliation_status="accepted", extractor="test",
        extraction_version=1, ontology_version="1",
        derivation_key=uuid.uuid4().hex,
        data={"statement": quote, "quote": quote,
              "observed_at": "2027-01-04T12:00:00",
              "source_type": "note", "source_id": "s1"})
    scope = DirtyScope(
        owner_user_id=owner_id, reason="claim_reconciled",
        dependency_hash=uuid.uuid4().hex,
        quiet_until=datetime.now(UTC).replace(tzinfo=None)
        - timedelta(seconds=1))
    session.add_all([claim, scope])
    await session.flush()
    return claim, scope


@pytest.mark.asyncio
async def test_unconfigured_synthesis_abstains_once_no_error_storm(
        session, mock_user, caplog):
    await set_ratification(session, mock_user.id, ratified=True)
    scopes = [(await _seed_scope(session, mock_user.id))[1]
              for _ in range(3)]
    await session.commit()

    with caplog.at_level(logging.WARNING):
        assert await consolidate_dirty_scopes(session) == 0
    await session.commit()
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    warnings = [r for r in caplog.records
                if "abstained (model_unconfigured)" in r.getMessage()]
    assert errors == []  # no ERROR spam
    assert len(warnings) == 1  # loud once per owner/reason/sweep
    queue = await _audits(session, mock_user.id, "model_queue")
    assert len(queue) == 1
    assert queue[0].detail["reason"] == "model_unconfigured"
    assert queue[0].detail["purpose"] == "longitudinal_synthesis"
    attempts = list((await session.execute(
        select(DerivationAttempt))).scalars())
    assert attempts == []  # no attempt-row minting while unconfigured
    now = datetime.now(UTC).replace(tzinfo=None)
    for scope in scopes:
        await session.refresh(scope)
        assert scope.status == "pending"
        assert scope.quiet_until > now + timedelta(hours=5)  # 6h backoff

    # Forced re-sweep inside the window: still one queue row.
    for scope in scopes:
        scope.quiet_until = now - timedelta(seconds=1)
        session.add(scope)
    await session.commit()
    assert await consolidate_dirty_scopes(session) == 0
    await session.commit()
    assert len(await _audits(session, mock_user.id, "model_queue")) == 1

    status = await model_status(session, mock_user.id)
    lanes = {lane["id"]: lane for lane in status["lanes"]}
    assert lanes["memory_synthesis"]["state"] == "on_no_key"
    assert lanes["memory_synthesis"]["pending"] == 1


@pytest.mark.asyncio
async def test_helper_consolidation_completes_and_clears_queue_label(
        session, mock_user, monkeypatch, tmp_path):
    await set_ratification(session, mock_user.id, ratified=True)
    claim, scope = await _seed_scope(session, mock_user.id)
    await session.commit()
    insight = {"insights": [{
        "kind": "reported", "text": "Studies calculus.",
        "support": [{"claim_id": str(claim.id),
                     "quote": "I study calculus"}]}]}
    script, _, _ = _helper(tmp_path, [json.dumps(insight)])
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))

    assert await consolidate_dirty_scopes(session) == 1
    await session.commit()
    await session.refresh(scope)
    assert scope.status == "resolved"
    complete = await _audits(
        session, mock_user.id, "model_run_complete")
    assert [r.detail["purpose"] for r in complete] == [
        "longitudinal_synthesis"]
    status = await model_status(session, mock_user.id)
    lanes = {lane["id"]: lane for lane in status["lanes"]}
    assert lanes["memory_synthesis"]["model_configured"]
    assert lanes["ask_pipeline"]["model_configured"]
    assert lanes["memory_synthesis"]["state"] == "on_ready"
    assert status["overall"] != "partial_no_key"


@pytest.mark.asyncio
async def test_transport_failure_backs_off_without_error(
        session, mock_user, monkeypatch, tmp_path, caplog):
    await set_ratification(session, mock_user.id, ratified=True)
    _, scope = await _seed_scope(session, mock_user.id)
    await session.commit()
    script, _, count_file = _helper(
        tmp_path, ['{"insights": []}'], exit_code=3)
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))

    with caplog.at_level(logging.WARNING):
        assert await consolidate_dirty_scopes(session) == 0
    await session.commit()
    assert _calls(count_file) == 1  # no silent retry
    assert [r for r in caplog.records
            if r.levelno >= logging.ERROR] == []
    queue = await _audits(session, mock_user.id, "model_queue")
    assert len(queue) == 1
    assert queue[0].detail["reason"] == "model_unavailable"
    await session.refresh(scope)
    now = datetime.now(UTC).replace(tzinfo=None)
    assert now < scope.quiet_until <= now + timedelta(hours=1, minutes=1)


@pytest.mark.asyncio
async def test_queue_once_dedupes_until_success(session, mock_user):
    kwargs = dict(purpose="ask_pipeline", reason="model_unconfigured",
                  target_type="ask_pipeline")
    assert await record_model_queue_once(
        session, mock_user.id, **kwargs)
    assert not await record_model_queue_once(
        session, mock_user.id, **kwargs)
    await session.commit()
    assert len(await _audits(session, mock_user.id, "model_queue")) == 1
