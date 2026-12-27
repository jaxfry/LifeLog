"""DI: model lanes default ON once ratified (+key), switchable off,
honest no-key abstention, ledger-before-call, cost caps binding.

Synthetic only; fake clients, no network, no real key material.
"""

import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import Settings, settings
from app.models.accounting import AIUsage
from app.models.auth import User
from app.models.captures import Capture
from app.models.ownership import AgentAuditEvent
from app.services.model_lanes import (
    LANES,
    lane_budget_gate,
    resolve_lanes,
    set_lane_switch,
    set_ratification,
)
from app.services.model_layer import FakeModelClient
from app.services.model_status import model_status
from app.services.model_wiring import (
    run_brief_phrasing_for_owner,
    run_capture_extraction,
    run_extraction_sweep,
    run_model_nightly_lanes,
)

NOW = datetime(2027, 1, 4, 12, 0)
FLAGS = ("MODEL_NIGHTLY_ENABLED", "MODEL_EXTRACTION_ENABLED",
         "MODEL_STAKES_ENABLED", "MODEL_BRIEF_PHRASING_ENABLED",
         "MODEL_ASK_PIPELINE_ENABLED")
EXTRACTION_JSON = json.dumps({"obligations": [{
    "title": "Essay", "status": "active", "date_phrase": "Jan 13",
    "date_candidates": ["2027-01-13"], "uncertain": False,
    "quote": "Essay due Jan 13", "responsible_party": "self",
    "confidence": "certain"}]})


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _auto_env(monkeypatch):
    """Env unset (auto) unless a test sets an override explicitly."""
    for flag in FLAGS:
        monkeypatch.setattr(settings, flag, None)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", None)


async def _user(session) -> User:
    user = User(username=f"di-{uuid.uuid4().hex[:8]}",
                email=f"di-{uuid.uuid4().hex[:8]}@example.test",
                hashed_password="x")
    session.add(user)
    await session.flush()
    return user


async def _capture(session, user) -> Capture:
    capture = Capture(
        user_id=user.id, kind="note", captured_at=NOW,
        timezone="America/Vancouver", text_content="Essay due Jan 13",
        subject_kind="self", status="ready")
    session.add(capture)
    await session.flush()
    return capture


async def _audits(session, user, action=None):
    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == user.id))).scalars())
    return [r for r in rows if action is None or r.action == action]


@pytest.mark.asyncio
async def test_ratify_plus_key_turns_all_lanes_on(
        session: AsyncSession, monkeypatch):
    user = await _user(session)
    # Key alone is not consent: unratified lanes stay off.
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "test-key")
    resolved = await resolve_lanes(session, user.id)
    assert not any(v["enabled"] for v in resolved["lanes"].values())
    status = await model_status(session, user.id, now=_now())
    assert status["overall"] == "all_off"
    assert "ratify" in status["next_step"].lower()

    await set_ratification(session, user.id, ratified=True)
    resolved = await resolve_lanes(session, user.id)
    assert resolved["ratified"] is True
    assert all(resolved["lanes"][lane]["enabled"] for lane in LANES)
    assert all(resolved["lanes"][lane]["source"] == "ratified"
               for lane in LANES)
    status = await model_status(session, user.id, now=_now())
    # DQ: DeepSeek key readies DeepSeek lanes only; ask/synthesis use
    # the general provider (unconfigured here) and must not read ready.
    assert status["overall"] == "partial_no_key"
    states = {lane["id"]: lane["state"] for lane in status["lanes"]}
    assert states["nightly_adjudication"] == "on_ready"
    assert states["ask_pipeline"] == "on_no_key"
    assert states["memory_synthesis"] == "on_no_key"
    assert status["ratification"]["ratified"] is True
    assert status["cost_caps"]["background_daily_usd"] == 0.25

    # Revoking returns the bundle to deterministic-only.
    await set_ratification(session, user.id, ratified=False)
    resolved = await resolve_lanes(session, user.id)
    assert not any(v["enabled"] for v in resolved["lanes"].values())


@pytest.mark.asyncio
async def test_per_lane_switch_off_respected(
        session: AsyncSession, monkeypatch):
    user = await _user(session)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "test-key")
    await set_ratification(session, user.id, ratified=True)
    await set_lane_switch(
        session, user.id, lane="capture_extraction", enabled=False)
    await set_lane_switch(
        session, user.id, lane="brief_phrasing", enabled=False)
    resolved = await resolve_lanes(session, user.id)
    assert resolved["lanes"]["capture_extraction"]["enabled"] is False
    assert resolved["lanes"]["capture_extraction"]["source"] == "switched_off"
    assert resolved["lanes"]["nightly_stakes"]["enabled"] is True

    capture = await _capture(session, user)
    result = await run_capture_extraction(session, capture, now=NOW)
    assert result["status"] == "disabled"
    brief = await run_brief_phrasing_for_owner(session, user.id, now=NOW)
    assert brief["status"] == "disabled"
    assert await _audits(session, user, "model_egress") == []

    # Switching back on restores the ratified default.
    await set_lane_switch(
        session, user.id, lane="capture_extraction", enabled=True)
    resolved = await resolve_lanes(session, user.id)
    assert resolved["lanes"]["capture_extraction"]["enabled"] is True


@pytest.mark.asyncio
async def test_env_overrides_beat_ratification(
        session: AsyncSession, monkeypatch):
    user = await _user(session)
    await set_ratification(session, user.id, ratified=True)
    monkeypatch.setattr(settings, "MODEL_STAKES_ENABLED", False)
    monkeypatch.setattr(settings, "MODEL_EXTRACTION_ENABLED", True)
    resolved = await resolve_lanes(session, user.id)
    assert resolved["lanes"]["nightly_stakes"] == {
        "enabled": False, "source": "env_hard_off",
        "env_override": False, "switch": None, "switchable": False}
    assert resolved["lanes"]["capture_extraction"]["source"] == "env_force_on"

    other = await _user(session)  # never ratified
    resolved = await resolve_lanes(session, other.id)
    assert resolved["lanes"]["capture_extraction"]["enabled"] is True
    assert resolved["lanes"]["nightly_adjudication"]["enabled"] is False


@pytest.mark.asyncio
async def test_ratified_no_key_abstains_with_visible_state(
        session: AsyncSession):
    user = await _user(session)
    await set_ratification(session, user.id, ratified=True)
    status = await model_status(session, user.id, now=_now())
    assert status["overall"] == "enabled_no_key"
    assert "not working" in status["headline"]
    assert all(lane["state"] == "on_no_key" for lane in status["lanes"])
    assert all(lane["ever_succeeded"] is False for lane in status["lanes"])

    capture = await _capture(session, user)
    swept = await run_extraction_sweep(session, now=NOW)
    assert swept["enabled"] is True  # ratified: lane is on...
    assert swept["results"][str(capture.id)]["status"] == "no_model_configured"
    lanes = await run_model_nightly_lanes(session, now=NOW)
    assert lanes["adjudication"]["results"][str(user.id)]["status"] == \
        "no_model_configured"
    # ...but abstention is honest: zero egress, zero fake completions.
    assert await _audits(session, user, "model_egress") == []
    assert await _audits(session, user, "model_run_complete") == []


@pytest.mark.asyncio
async def test_egress_ledger_row_lands_before_the_call(
        session: AsyncSession, monkeypatch):
    user = await _user(session)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "test-key")
    await set_ratification(session, user.id, ratified=True)
    capture = await _capture(session, user)
    seen_at_call = {}

    class LedgerWatchingClient(FakeModelClient):
        async def complete(self, packet, prompt=None):
            rows = await _audits(session, user, "model_egress")
            seen_at_call["egress_rows"] = len(rows)
            seen_at_call["purpose"] = (
                rows[0].detail.get("purpose") if rows else None)
            return await super().complete(packet, prompt=prompt)

    client = LedgerWatchingClient(EXTRACTION_JSON)
    result = await run_capture_extraction(
        session, capture, client=client, now=NOW)
    assert result["status"] == "complete"
    assert seen_at_call == {"egress_rows": 1,
                            "purpose": "obligation_extraction"}


@pytest.mark.asyncio
async def test_cost_cap_binds_before_egress(
        session: AsyncSession, monkeypatch):
    user = await _user(session)
    monkeypatch.setattr(settings, "DEEPSEEK_API_KEY", "test-key")
    await set_ratification(session, user.id, ratified=True)
    # Background spend already past the $0.25/day nested cap.
    session.add(AIUsage(
        owner_user_id=user.id, operation="seed", purpose="extract",
        surface="background", provider="deepseek", model="deepseek-flash",
        cost=0.30, shadow_cost=0.30))
    await session.flush()
    capture = await _capture(session, user)
    # Production path (no injected client): the cap must refuse
    # before any egress-ledger row or network call.
    result = await run_capture_extraction(session, capture, now=NOW)
    assert result["status"] == "budget_capped"
    assert result["cap"] in {"background_daily", "purpose_daily:extract"}
    assert await _audits(session, user, "model_egress") == []
    queued = await _audits(session, user, "model_queue")
    assert len(queued) == 1
    assert queued[0].detail["reason"].startswith("budget_cap:")
    # Banner-visible: status shows the lane paused, not ready/fake.
    status = await model_status(session, user.id, now=_now())
    lane = next(x for x in status["lanes"]
                if x["id"] == "capture_extraction")
    assert lane["pending"] == 1
    # The gate binds the other DeepSeek-direct lanes too.
    for lane_id in ("nightly_adjudication", "nightly_stakes",
                    "brief_phrasing"):
        capped = await lane_budget_gate(
            session, user.id, lane_id, provider="deepseek")
        assert capped is not None and capped["status"] == "budget_capped"


@pytest.mark.asyncio
async def test_ratification_and_switch_api(async_client, mock_user):
    response = await async_client.post(
        "/api/v1/model/ratification", json={"ratified": True})
    assert response.status_code == 200
    body = response.json()
    assert body["ratification"]["ratified"] is True
    # No key in the test env: enabled, abstaining, said plainly.
    assert body["overall"] == "enabled_no_key"
    assert all(lane["enabled"] for lane in body["lanes"])

    response = await async_client.post(
        "/api/v1/model/lanes/ask_pipeline/switch",
        json={"enabled": False})
    assert response.status_code == 200
    lane = next(x for x in response.json()["lanes"]
                if x["id"] == "ask_pipeline")
    assert lane["enabled"] is False and lane["source"] == "switched_off"

    response = await async_client.post(
        "/api/v1/model/lanes/nope/switch", json={"enabled": False})
    assert response.status_code == 404


def test_healthy_defaults_unchanged():
    fields = Settings.model_fields
    # School dormant-until-ratified, signup bootstrap-only, APNs off,
    # model lanes auto (ratification decides), caps on.
    assert fields["SCHOOL_ENABLED"].default is None
    assert fields["SELF_SERVE_SIGNUP_ENABLED"].default is False
    assert fields["APNS_ENABLED"].default is False
    for flag in FLAGS:
        assert fields[flag].default is None
    assert fields["AI_BACKGROUND_DAILY_CAP_USD"].default == 0.25
