"""DU Fireworks model-on adapter: helper subprocess transport.

Mock helper only -- no network, no raw key anywhere. The one live
synthetic probe is documented in megaloop/impl/DU.md, not run here.
"""

import json
from datetime import datetime

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.captures import Capture
from app.models.ownership import AgentAuditEvent
from app.services.amendments import set_sensitive_consent
from app.services.fireworks_client import (
    PINNED_MODEL,
    FireworksConfig,
    FireworksHelperModelClient,
    fireworks_configured,
)
from app.services.model_lanes import key_configured, set_ratification
from app.services.model_layer import EvidencePacket, ModelUnavailable
from app.services.model_status import model_status
from app.services.model_wiring import run_capture_extraction
from app.services.nightly_adjudication import default_model_client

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
    for key in ("OPENROUTER_API_KEY", "GEMINI_API_KEY",
                "OPENCODE_ZEN_API_KEY", "HACK_CLUB_AI_API_KEY"):
        monkeypatch.setattr(settings, key, None, raising=False)


def _helper(tmp_path, payload, *, exit_code=0):
    """Mock chat.py: records argv, prints payload JSON."""
    argv_file = tmp_path / "argv.json"
    script = tmp_path / "chat.py"
    script.write_text(
        "import json, sys\n"
        f"open({str(argv_file)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        f"print(json.dumps({payload!r}))\n"
        f"sys.exit({exit_code})\n")
    return script, argv_file


def _payload(content='{"obligations": []}', **usage):
    base = {"prompt_tokens": 1000, "completion_tokens": 500,
            "total_tokens": 1500, "cost": 0.00045}
    base.update(usage)
    return {"served_model": "deepseek-v4p1-flash-1214",
            "model": "deepseek-v4p1-flash-1214",
            "content": content, "usage": base}


def _packet():
    return EvidencePacket(scope_subject_id=None, items=[],
                          candidates=[], corrections=[], excluded={})


@pytest.mark.asyncio
async def test_parses_content_usage_cost_latency_and_budgets_tokens(
        tmp_path):
    script, argv_file = _helper(tmp_path, _payload())
    client = FireworksHelperModelClient(FireworksConfig(
        helper_path=str(script), max_tokens=10))  # below floor
    resp = await client.complete(_packet(), prompt="synthetic")
    assert resp.raw_text == '{"obligations": []}'
    assert resp.provider == "fireworks" and resp.model == PINNED_MODEL
    assert resp.served_model == "deepseek-v4p1-flash-1214"
    assert (resp.input_tokens, resp.output_tokens) == (1000, 500)
    assert resp.cost_usd == pytest.approx(0.00045)
    assert resp.latency_ms is not None and resp.latency_ms >= 0
    argv = json.loads(argv_file.read_text())
    assert argv[0] == PINNED_MODEL and argv[1] == "synthetic"
    # DV: reasoning off by default, so the 2000 floor no longer
    # inflates a small configured ceiling; effort rides argv[3].
    assert argv[2] == "64" and argv[3] == "none"


@pytest.mark.asyncio
async def test_cost_computed_at_pinned_rates_when_unreported(tmp_path):
    payload = _payload()
    del payload["usage"]["cost"]
    script, _ = _helper(tmp_path, payload)
    client = FireworksHelperModelClient(
        FireworksConfig(helper_path=str(script)))
    resp = await client.complete(_packet(), prompt="x")
    # 1000*$0.15/1M + 500*$0.60/1M
    assert resp.cost_usd == pytest.approx(0.00045)
    assert client.calls[0]["cost_source"] == "computed_pinned_rate"


@pytest.mark.asyncio
async def test_failure_abstains_loudly(tmp_path):
    with pytest.raises(ModelUnavailable, match="auto/router"):
        FireworksHelperModelClient(FireworksConfig(
            helper_path=str(tmp_path / "chat.py"), model="auto"))
    missing = FireworksHelperModelClient(FireworksConfig(
        helper_path=str(tmp_path / "nope.py")))
    with pytest.raises(ModelUnavailable, match="not configured"):
        await missing.complete(_packet(), prompt="x")

    script, _ = _helper(tmp_path, {
        **_payload(), "served_model": "some-router-model",
        "model": "some-router-model"})
    with pytest.raises(ModelUnavailable, match="does not match"):
        await FireworksHelperModelClient(FireworksConfig(
            helper_path=str(script))).complete(_packet(), prompt="x")

    script, _ = _helper(tmp_path, _payload(content=""))
    with pytest.raises(ModelUnavailable, match="empty content"):
        await FireworksHelperModelClient(FireworksConfig(
            helper_path=str(script))).complete(_packet(), prompt="x")

    script, _ = _helper(tmp_path, _payload(), exit_code=3)
    with pytest.raises(ModelUnavailable, match="exited 3"):
        await FireworksHelperModelClient(FireworksConfig(
            helper_path=str(script))).complete(_packet(), prompt="x")


@pytest.mark.asyncio
async def test_helper_config_is_the_cheap_transport(
        session, mock_user, monkeypatch, tmp_path):
    script, _ = _helper(tmp_path, _payload())
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "legacy-key")
    assert fireworks_configured() and key_configured()
    client = default_model_client()  # helper wins over DeepSeek
    assert isinstance(client, FireworksHelperModelClient)
    assert client.remote is True  # every remote wall stays in force

    await set_ratification(session, mock_user.id, ratified=True)
    await session.commit()
    status = await model_status(session, mock_user.id)
    assert status["provider"]["name"] == "fireworks"
    assert status["provider"]["model"] == PINNED_MODEL
    assert status["provider"]["key_env"] == "FIREWORKS_HELPER_PATH"
    lanes = {lane["id"]: lane for lane in status["lanes"]}
    for lane in ("nightly_adjudication", "capture_extraction",
                 "nightly_stakes", "brief_phrasing"):
        assert lanes[lane]["model_configured"], lane
    # DW: the helper serves ask/synthesis too (pinned, same walls),
    # so no lane is left partial_no_key in this configuration.
    assert lanes["ask_pipeline"]["model_configured"]
    assert lanes["memory_synthesis"]["model_configured"]
    assert status["overall"] != "partial_no_key"


@pytest.mark.asyncio
async def test_sensitive_wall_ledger_and_measured_usage(
        session, mock_user, monkeypatch, tmp_path):
    """Ratified + fireworks remote: sensitive capture withheld with
    no consent (zero helper calls, zero egress); consent restores
    egress with ledger-before-call and measured cost on usage."""
    script, argv_file = _helper(tmp_path, _payload())
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    await set_ratification(session, mock_user.id, ratified=True)
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 4, 12, 0),
        timezone="America/Vancouver", subject_kind="self",
        text_content="Therapy appointment booking due Jan 13")
    session.add(capture)
    await session.commit()

    result = await run_capture_extraction(
        session, capture, now=datetime(2027, 1, 4, 12, 0))
    await session.commit()
    assert result["status"] == "withheld", result
    assert not argv_file.exists()  # helper never invoked
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id))).scalars())
    assert [a for a in audits if a.action == "model_egress"] == []

    await set_sensitive_consent(session, mock_user.id, {"health": True})
    await session.commit()
    result = await run_capture_extraction(
        session, capture, now=datetime(2027, 1, 4, 12, 0))
    await session.commit()
    assert result["status"] == "complete", result
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id))).scalars())
    egress = [a for a in audits if a.action == "model_egress"]
    assert len(egress) == 1
    assert egress[0].detail["provider"] == "fireworks"
    assert egress[0].detail["model"] == PINNED_MODEL
    assert egress[0].detail["sensitive_categories"] == ["health"]
    assert "Therapy" not in json.dumps(egress[0].detail)
    usage = list((await session.execute(select(AIUsage).where(
        AIUsage.owner_user_id == mock_user.id))).scalars())
    assert len(usage) == 1
    assert usage[0].provider == "fireworks"
    assert usage[0].cost == pytest.approx(0.00045)
    assert usage[0].data["pricing"] == "measured"
    assert usage[0].data["served_model"] == "deepseek-v4p1-flash-1214"
    assert usage[0].latency_ms >= 0


@pytest.mark.asyncio
async def test_caps_bind_before_helper_call(
        session, mock_user, monkeypatch, tmp_path):
    script, argv_file = _helper(tmp_path, _payload())
    monkeypatch.setattr(settings, "FIREWORKS_HELPER_PATH", str(script))
    # Fireworks pre-flight estimate for extraction (4k/1k at pinned
    # rates = $0.0012) breaches a $0.001 background cap.
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", 0.001)
    await set_ratification(session, mock_user.id, ratified=True)
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 4, 12, 0),
        timezone="America/Vancouver", subject_kind="self",
        text_content="Essay draft due Jan 13")
    session.add(capture)
    await session.commit()
    result = await run_capture_extraction(
        session, capture, now=datetime(2027, 1, 4, 12, 0))
    await session.commit()
    assert result["status"] == "budget_capped", result
    assert not argv_file.exists()  # cap refused before any egress
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id))).scalars())
    assert [a for a in audits if a.action == "model_egress"] == []
    assert any(a.action == "model_queue" and "budget_cap" in str(
        (a.detail or {}).get("reason")) for a in audits)
