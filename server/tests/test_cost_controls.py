"""Nested cost caps, shadow pricing, reservations, ladder, router, meter.

Synthetic only; no provider calls. Caps must bind as controls (vision s6),
unknown/free cost must never count as $0 (s8.2 #1), and reservations must
close the check-then-spend race (s8.2 #2).
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIBudgetReservation, AIUsage
from app.services import ai
from app.services.cost_controls import (
    DailyBudgetReached,
    Purpose,
    Surface,
    check_caps,
    degradation_state,
    meter,
    release_reservation,
    reserve_budget,
    settle_reservation,
    shadow_cost_usd,
)
from app.services.model_router import ModelRole, model_router
from app.services.usage_accounting import monthly_usage, record_usage


def _usage(owner, **kw):
    defaults = dict(owner_user_id=owner, provider="test", model="test")
    return AIUsage(**{**defaults, **kw})


@pytest.mark.unit
def test_shadow_pricing_anchors():
    assert shadow_cost_usd(1_000_000, 1_000_000) == pytest.approx(0.50)  # cheap
    assert shadow_cost_usd(1_000_000, 0, tier="embedding") == pytest.approx(0.02)
    assert shadow_cost_usd(duration_seconds=600, purpose=Purpose.STT) == pytest.approx(0.06)
    assert shadow_cost_usd(10_000, 10_000, tier="local") == 0.0


@pytest.mark.unit
def test_caps_ship_on_with_vision_defaults():
    assert settings.AI_BACKGROUND_DAILY_CAP_USD == 0.25
    assert settings.AI_PURPOSE_DAILY_CAP_INTERPRET_USD == 0.15
    assert settings.AI_PURPOSE_DAILY_CAP_VISION_USD == 0.10
    assert settings.AI_PURPOSE_DAILY_CAP_SYNTHESIS_USD == 0.05
    assert settings.AI_MONTHLY_WARNING_CAD == 5
    assert settings.AI_MONTHLY_OPTIONAL_CEILING_CAD == 10
    assert settings.AI_INTERACTIVE_RESERVE_FRACTION == 0.20
    assert settings.OPENROUTER_REASONING_EFFORT == "low"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_record_usage_fills_purpose_tier_surface_shadow_micro(session, mock_user):
    row = _usage(mock_user.id, provider="hackclub", operation="incremental_interpretation",
                 input_tokens=100_000, output_tokens=10_000, cost=0.0,
                 data={"cost_known": True, "pricing": "configured_access"})
    await record_usage(session, row)
    await session.commit()
    assert row.purpose == "interpret" and row.surface == "background"
    assert row.tier == "cheap"
    # Free access charged $0 but shadow is real money at cheap-tier rates.
    assert row.shadow_cost == pytest.approx(0.014)
    assert row.effective_cost == pytest.approx(0.014)
    assert row.shadow_cost_micro_usd == 14_000 and row.cost_micro_usd == 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unknown_cost_counts_at_shadow_not_zero(session, mock_user, monkeypatch):
    monkeypatch.setattr(settings, "AI_PURPOSE_DAILY_CAP_INTERPRET_USD", 0.01)
    await record_usage(session, _usage(
        mock_user.id, operation="incremental_interpretation",
        input_tokens=200_000, output_tokens=0, cost=0.0,
        data={"cost_known": False, "pricing": "unknown"}))
    await session.commit()
    with pytest.raises(DailyBudgetReached) as exc:
        await check_caps(session, mock_user.id, purpose=Purpose.INTERPRET,
                         surface=Surface.BACKGROUND)
    assert exc.value.cap == "purpose_daily:interpret"
    usage = await monthly_usage(session, mock_user.id)
    assert usage["estimated_usd"] == 0.0
    assert usage["shadow_usd"] == pytest.approx(0.02)
    assert usage["effective_usd"] == pytest.approx(0.02)
    assert usage["unknown_cost_records"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_tightest_nested_cap_wins_and_estimate_refuses_preflight(session, mock_user):
    # Purpose cap (vision $0.10) binds before background total ($0.25).
    session.add(_usage(mock_user.id, purpose="vision", surface="background", cost=0.09))
    await session.commit()
    with pytest.raises(DailyBudgetReached) as exc:
        await check_caps(session, mock_user.id, purpose=Purpose.VISION,
                         surface=Surface.BACKGROUND, estimated_usd=0.02)
    assert exc.value.cap == "purpose_daily:vision"
    # A single run over its per-run cap is refused before any spend check.
    with pytest.raises(DailyBudgetReached) as exc:
        await check_caps(session, mock_user.id, purpose=Purpose.SYNTHESIS,
                         surface=Surface.BACKGROUND, estimated_usd=0.06)
    assert exc.value.cap == "run:synthesis"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_background_daily_cap_does_not_block_interactive(session, mock_user):
    session.add(_usage(mock_user.id, purpose="interpret", surface="background", cost=0.25))
    await session.commit()
    with pytest.raises(DailyBudgetReached) as exc:
        await check_caps(session, mock_user.id, purpose=Purpose.EXTRACT,
                         surface=Surface.BACKGROUND)
    assert exc.value.cap == "background_daily"
    # Moment of need still served: interactive is not background-capped.
    await check_caps(session, mock_user.id, purpose=Purpose.RECALL,
                     surface=Surface.INTERACTIVE, estimated_usd=0.001)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_monthly_ceiling_reserves_interactive_slice(session, mock_user, monkeypatch):
    # Ceiling CAD 1.40 = USD 1.00; background may use only 80% of it.
    monkeypatch.setattr(settings, "AI_MONTHLY_OPTIONAL_CEILING_CAD", 1.40)
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", None)
    monkeypatch.setattr(settings, "AI_PURPOSE_DAILY_CAP_EXTRACT_USD", None)
    old = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
    if old.month != datetime.now(UTC).month:
        pytest.skip("month boundary")
    session.add(_usage(mock_user.id, purpose="extract", surface="background",
                       cost=0.85, created_at=old))
    await session.commit()
    with pytest.raises(DailyBudgetReached) as exc:
        await check_caps(session, mock_user.id, purpose=Purpose.EXTRACT,
                         surface=Surface.BACKGROUND, estimated_usd=0.01)
    assert exc.value.cap == "monthly_ceiling_background_reserve"
    # Interactive reserve still has room.
    await check_caps(session, mock_user.id, purpose=Purpose.RECALL,
                     surface=Surface.INTERACTIVE, estimated_usd=0.01)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reservation_blocks_second_spender_until_released(session, mock_user, monkeypatch):
    monkeypatch.setattr(settings, "AI_PURPOSE_DAILY_CAP_VISION_USD", 0.05)
    first = await reserve_budget(session, mock_user.id, purpose=Purpose.VISION,
                                 surface=Surface.BACKGROUND, estimated_usd=0.04)
    await session.commit()
    # Check-then-spend race closed: the hold counts against the cap.
    with pytest.raises(DailyBudgetReached):
        await reserve_budget(session, mock_user.id, purpose=Purpose.VISION,
                             surface=Surface.BACKGROUND, estimated_usd=0.04)
    await release_reservation(session, first)
    await session.commit()
    second = await reserve_budget(session, mock_user.id, purpose=Purpose.VISION,
                                  surface=Surface.BACKGROUND, estimated_usd=0.04)
    await settle_reservation(session, second, actual_usd=0.03)
    await session.commit()
    rows = (await session.execute(select(AIBudgetReservation))).scalars().all()
    assert {r.status for r in rows} == {"released", "settled"}
    assert [r.settled_micro_usd for r in rows if r.status == "settled"] == [30_000]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_expired_reservation_no_longer_counts(session, mock_user, monkeypatch):
    monkeypatch.setattr(settings, "AI_PURPOSE_DAILY_CAP_VISION_USD", 0.05)
    session.add(AIBudgetReservation(
        owner_user_id=mock_user.id, purpose="vision", surface="background",
        estimated_micro_usd=50_000,
        expires_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)))
    await session.commit()
    await check_caps(session, mock_user.id, purpose=Purpose.VISION,
                     surface=Surface.BACKGROUND, estimated_usd=0.04)


@pytest.mark.unit
@pytest.mark.parametrize("daily,monthly,down,rung", [
    (0.0, 0.0, False, 0), (0.7, 0.0, False, 1), (0.9, 0.0, False, 2),
    (1.0, 0.0, False, 3), (0.0, 1.0, False, 4), (0.0, 0.0, True, 5),
])
def test_degradation_ladder_rungs(daily, monthly, down, rung):
    state = degradation_state(daily_background_fraction=daily,
                              monthly_fraction=monthly, provider_down=down)
    assert state["rung"] == rung
    # Invariants at every rung: capture/brief/lexical recall never stop.
    assert state["capture_allowed"] and state["deterministic_brief_allowed"]
    assert state["lexical_recall_allowed"]
    if rung >= 1:
        assert state["quiet_window_seconds"] == 900
    if rung >= 2:
        assert not state["escalation_allowed"]
        assert state["vision_mode"] == "local_ocr_only"
        assert state["stt_mode"] == "local"
    if rung >= 3:
        assert not state["background_llm_allowed"]


@pytest.mark.unit
def test_router_selects_cheapest_meeting_privacy_and_latency_floors(monkeypatch):
    monkeypatch.setattr("app.services.model_router.settings.OPENROUTER_API_KEY", "k")
    monkeypatch.setattr("app.services.model_router.settings.OPENCODE_ZEN_API_KEY", "k")
    monkeypatch.setattr("app.services.model_router.settings.HACK_CLUB_AI_API_KEY", "k")
    monkeypatch.setattr("app.services.model_router.settings.GEMINI_API_KEY", "k")
    picked = model_router.select(ModelRole.ASSISTANT, max_attempts=2)
    assert len(picked) == 2  # interactive fallback shares one deadline
    assert picked[0].price_tier == "free" and picked[0].latency_class == "fast"
    assert all(d.privacy and d.price_tier and d.latency_class for d in picked)
    fast = model_router.select(ModelRole.ASSISTANT, max_latency_class="fast")
    assert all(d.latency_class == "fast" for d in fast)
    # No local deployment configured: privacy floor refuses rather than
    # silently sending a sensitive scope to a remote provider.
    with pytest.raises(Exception, match="privacy_floor"):
        model_router.select(ModelRole.ASSISTANT, privacy_floor="local")
    readiness = model_router.readiness()["assistant"]
    assert readiness["price_tiers"] and readiness["privacy"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_meter_groups_by_purpose_with_caps_and_ladder(session, mock_user):
    await record_usage(session, _usage(
        mock_user.id, provider="hackclub", operation="incremental_interpretation",
        input_tokens=100_000, output_tokens=0, cost=0.0, latency_ms=120))
    await record_usage(session, _usage(
        mock_user.id, operation="interactive_assistant",
        input_tokens=10_000, output_tokens=1_000, cost=0.002, latency_ms=300))
    await session.commit()
    detail = await meter(session, mock_user.id)
    assert detail["charged_usd"] == pytest.approx(0.002)
    assert detail["shadow_usd"] > detail["charged_usd"]
    assert detail["by_purpose"]["interpret"]["daily_cap_usd"] == 0.15
    assert detail["by_purpose"]["recall"]["records"] == 1
    assert detail["caps"]["background_daily_usd"] == 0.25
    assert detail["degradation"]["rung"] == 0
    assert "shadow" in detail["plain"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_call_llm_reserves_and_settles(session, mock_user, monkeypatch):
    monkeypatch.setattr(ai, "_PROVIDERS",
                        [{"model": "openai/test", "api_key": "k", "provider_name": "test"}])
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"),
                                 finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10),
        _hidden_params={"response_cost": 0.0})
    monkeypatch.setattr(ai.litellm, "acompletion", AsyncMock(return_value=response))
    result = await ai.call_llm(
        session, "system", "user",
        session_context={"owner_user_id": str(mock_user.id), "operation": "artifact_ocr"},
        role=ModelRole.VISION)
    assert result == "ok"
    reservations = (await session.execute(select(AIBudgetReservation))).scalars().all()
    assert len(reservations) == 1 and reservations[0].status == "settled"
    assert reservations[0].purpose == "vision"
    usage = (await session.execute(select(AIUsage))).scalars().one()
    assert usage.purpose == "vision" and usage.shadow_cost > 0


@pytest.mark.asyncio
@pytest.mark.integration
async def test_call_llm_refused_preflight_when_cap_exhausted(session, mock_user, monkeypatch):
    session.add(_usage(mock_user.id, purpose="vision", surface="background", cost=0.10))
    await session.commit()
    called = AsyncMock()
    monkeypatch.setattr(ai.litellm, "acompletion", called)
    with pytest.raises(DailyBudgetReached):
        await ai.call_llm(
            session, "system", "user",
            session_context={"owner_user_id": str(mock_user.id), "operation": "artifact_ocr"},
            role=ModelRole.VISION)
    called.assert_not_called()  # refused before spending, not after
