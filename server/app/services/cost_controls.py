"""Nested cost caps, shadow pricing, reservations, degradation, meter.

Implements megaloop/vision/cost-latency.md s6-s8: caps are controls, not a
dashboard. Enforcement always uses effective cost = max(charged, shadow) so
free-tier and unknown-cost records can never count as $0 against a cap.

Cap hierarchy (tightest binding cap wins):
  per-run -> per-purpose/day -> background-total/day -> monthly ceiling
  (background may use only 1 - interactive_reserve of the monthly ceiling;
  interactive recall/voice may use all of it). A legacy whole-owner daily
  cap (AI_DAILY_BUDGET_USD) still applies when configured.
"""

import uuid
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import case, func, or_, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIBudgetReservation, AIUsage


class Purpose(StrEnum):
    INTERPRET = "interpret"
    EXTRACT = "extract"
    VISION = "vision"
    STT = "stt"
    EMBED = "embed"
    BRIEF = "brief"
    RECALL = "recall"
    VOICE = "voice"
    SYNTHESIS = "synthesis"
    ESCALATE = "escalate"


class Surface(StrEnum):
    BACKGROUND = "background"
    INTERACTIVE = "interactive"


class DailyBudgetReached(RuntimeError):
    """A nested cost cap refused optional model work.

    Capture, the record, and deterministic surfacing are never gated by this;
    only metered model spend is. ``cap`` names the binding layer.
    """

    def __init__(self, cap: str, message: str | None = None) -> None:
        self.cap = cap
        super().__init__(
            message
            or f"AI budget cap reached ({cap}); preserved data remains available"
        )


# Alias: every cap refusal is this type so existing DailyBudgetReached
# handlers (defer, don't consume retries) keep working for all layers.
BudgetCapReached = DailyBudgetReached

# Shadow price anchors (vision s1), USD per 1M tokens unless noted.
TIER_RATES: dict[str, tuple[float, float]] = {
    "local": (0.0, 0.0),
    "cheap": (0.10, 0.40),
    # DU pinned Fireworks DeepSeek Flash rates ($0.15/$0.60 per 1M):
    # pre-flight cap estimates for fireworks must not under-price.
    "fireworks": (0.15, 0.60),
    "mid": (0.50, 2.00),
    "frontier": (2.00, 10.00),
    "embedding": (0.02, 0.0),
}
STT_SHADOW_USD_PER_MINUTE = 0.006
FREE_PROVIDERS = {"hackclub", "opencode_zen"}

_OPERATION_PURPOSE = {
    "incremental_interpretation": Purpose.INTERPRET,
    "embedding": Purpose.EMBED,
    "transcription": Purpose.STT,
    "interactive_assistant": Purpose.RECALL,
    "longitudinal_synthesis": Purpose.SYNTHESIS,
    "daily_summary": Purpose.SYNTHESIS,
    "summarization": Purpose.SYNTHESIS,
    "vision": Purpose.VISION,
    # Whole-document interpretation has its own $0.25 run budget; it is not
    # a vision batch for cap purposes.
    "document_ocr": Purpose.EXTRACT,
    "artifact_ocr": Purpose.VISION,
    "image_understanding": Purpose.VISION,
    "brief": Purpose.BRIEF,
    "voice": Purpose.VOICE,
    "escalation": Purpose.ESCALATE,
}
_INTERACTIVE_PURPOSES = {Purpose.RECALL, Purpose.VOICE}


def purpose_for_operation(operation: str | None) -> Purpose:
    if operation:
        lowered = operation.casefold()
        if lowered in _OPERATION_PURPOSE:
            return _OPERATION_PURPOSE[lowered]
        for key, purpose in _OPERATION_PURPOSE.items():
            if key in lowered:
                return purpose
        if "vision" in lowered or "ocr" in lowered or "image" in lowered:
            return Purpose.VISION
        if "summar" in lowered or "synthesis" in lowered:
            return Purpose.SYNTHESIS
    return Purpose.EXTRACT


def default_surface(purpose: Purpose) -> Surface:
    return Surface.INTERACTIVE if purpose in _INTERACTIVE_PURPOSES else Surface.BACKGROUND


def tier_for_provider(provider: str | None, purpose: Purpose) -> str:
    if purpose is Purpose.EMBED:
        return "embedding"
    if provider in {"local", "ollama", "whisperx", "tesseract"}:
        return "local"
    if provider == "fireworks":
        return "fireworks"
    return "cheap"


def shadow_cost_usd(
    input_tokens: int = 0,
    output_tokens: int = 0,
    *,
    tier: str = "cheap",
    purpose: Purpose | str | None = None,
    duration_seconds: float | None = None,
) -> float:
    """What a call would cost at anchor rates if free access ended."""
    if purpose is not None and str(purpose) == Purpose.STT.value and duration_seconds:
        return max(0.0, duration_seconds) / 60.0 * STT_SHADOW_USD_PER_MINUTE
    rate_in, rate_out = TIER_RATES.get(tier, TIER_RATES["cheap"])
    return (max(0, input_tokens) * rate_in + max(0, output_tokens) * rate_out) / 1_000_000


def estimate_call_usd(
    input_tokens: int, max_output_tokens: int, *, tier: str = "cheap",
    purpose: Purpose | str | None = None,
) -> float:
    """Pre-flight estimate (s8.3): input as counted, output at role ceiling."""
    return shadow_cost_usd(input_tokens, max_output_tokens, tier=tier, purpose=purpose)


def to_micro(usd: float) -> int:
    return round(max(0.0, usd) * 1_000_000)


def purpose_daily_cap(purpose: Purpose) -> float | None:
    return getattr(settings, f"AI_PURPOSE_DAILY_CAP_{purpose.value.upper()}_USD", None)


def run_cap(purpose: Purpose) -> float | None:
    return {
        Purpose.INTERPRET: settings.INTELLIGENCE_RUN_COST_USD,
        Purpose.VISION: settings.AI_VISION_RUN_CAP_USD,
        Purpose.SYNTHESIS: settings.AI_SYNTHESIS_RUN_CAP_USD,
    }.get(purpose)


def caps_snapshot() -> dict[str, Any]:
    return {
        "legacy_daily_usd": settings.AI_DAILY_BUDGET_USD,
        "background_daily_usd": settings.AI_BACKGROUND_DAILY_CAP_USD,
        "purpose_daily_usd": {p.value: purpose_daily_cap(p) for p in Purpose},
        "run_usd": {p.value: run_cap(p) for p in Purpose if run_cap(p) is not None},
        "monthly_warning_cad": settings.AI_MONTHLY_WARNING_CAD,
        "monthly_ceiling_cad": settings.AI_MONTHLY_OPTIONAL_CEILING_CAD,
        "interactive_reserve_fraction": settings.AI_INTERACTIVE_RESERVE_FRACTION,
        "max_interpret_runs_per_day": settings.AI_MAX_INTERPRET_RUNS_PER_DAY,
    }


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _effective():
    return case((AIUsage.cost >= AIUsage.shadow_cost, AIUsage.cost),
                else_=AIUsage.shadow_cost)


async def _spent(
    session: AsyncSession, owner: uuid.UUID, since: datetime, *,
    purpose: Purpose | None = None, surface: Surface | None = None,
    include_reservations: bool = True,
) -> float:
    query = select(func.coalesce(func.sum(_effective()), 0.0)).where(
        AIUsage.owner_user_id == owner, AIUsage.created_at >= since)
    if purpose is not None:
        query = query.where(AIUsage.purpose == purpose.value)
    if surface is Surface.BACKGROUND:
        # Legacy rows have no surface; count them as background (conservative).
        query = query.where(or_(AIUsage.surface == "background", AIUsage.surface.is_(None)))
    elif surface is Surface.INTERACTIVE:
        query = query.where(AIUsage.surface == "interactive")
    spent = float(await session.scalar(query) or 0.0)
    if include_reservations:
        rquery = select(func.coalesce(func.sum(AIBudgetReservation.estimated_micro_usd), 0)).where(
            AIBudgetReservation.owner_user_id == owner,
            AIBudgetReservation.status == "reserved",
            AIBudgetReservation.expires_at > _now(),
            AIBudgetReservation.created_at >= since,
        )
        if purpose is not None:
            rquery = rquery.where(AIBudgetReservation.purpose == purpose.value)
        if surface is not None:
            rquery = rquery.where(AIBudgetReservation.surface == surface.value)
        spent += float(await session.scalar(rquery) or 0) / 1_000_000
    return spent


def _breaches(spent: float, estimated: float, cap: float) -> bool:
    return spent >= cap or spent + estimated > cap


async def _spent_slices(
    session: AsyncSession, owner: uuid.UUID, *, day_start: datetime,
    month_start: datetime, purpose: Purpose,
) -> dict[str, float]:
    """All cap slices check_caps needs, in two queries (DX perf).

    Exactly the values the old sequence of _spent() calls returned
    (day total / day purpose / day background / month total / month
    background, usage effective cost + live reservations), computed
    with conditional sums over one scan each instead of up to five
    _spent() calls (ten queries) per model call. Note the preserved
    asymmetry: legacy usage rows with no surface count as background,
    reservations only when explicitly background.
    """
    eff = _effective()
    is_day = AIUsage.created_at >= day_start
    is_purpose = AIUsage.purpose == purpose.value
    is_background = or_(
        AIUsage.surface == "background", AIUsage.surface.is_(None))

    def _slice(*conds):
        expr = eff
        for cond in conds:
            expr = case((cond, expr), else_=0.0)
        return func.coalesce(func.sum(expr), 0.0)

    usage = (await session.execute(select(
        _slice(is_day),
        _slice(is_day, is_purpose),
        _slice(is_day, is_background),
        _slice(),
        _slice(is_background),
    ).where(
        AIUsage.owner_user_id == owner,
        AIUsage.created_at >= month_start,
    ))).one()

    micro = AIBudgetReservation.estimated_micro_usd
    r_is_day = AIBudgetReservation.created_at >= day_start
    r_is_purpose = AIBudgetReservation.purpose == purpose.value
    r_is_background = AIBudgetReservation.surface == "background"

    def _rslice(*conds):
        expr = micro
        for cond in conds:
            expr = case((cond, expr), else_=0)
        return func.coalesce(func.sum(expr), 0)

    reserved = (await session.execute(select(
        _rslice(r_is_day),
        _rslice(r_is_day, r_is_purpose),
        _rslice(r_is_day, r_is_background),
        _rslice(),
        _rslice(r_is_background),
    ).where(
        AIBudgetReservation.owner_user_id == owner,
        AIBudgetReservation.status == "reserved",
        AIBudgetReservation.expires_at > _now(),
        AIBudgetReservation.created_at >= month_start,
    ))).one()

    keys = ("day", "day_purpose", "day_background", "month",
            "month_background")
    return {
        key: float(usage[i] or 0.0) + float(reserved[i] or 0) / 1_000_000
        for i, key in enumerate(keys)
    }


async def check_caps(
    session: AsyncSession, owner: uuid.UUID, *, purpose: Purpose,
    surface: Surface, estimated_usd: float = 0.0,
) -> None:
    """Raise DailyBudgetReached if the tightest binding nested cap refuses.

    ``estimated_usd`` is the pre-flight cost of the call about to happen, so
    a call that would itself breach a cap is refused before spending.
    """
    now = _now()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    est = max(0.0, estimated_usd)

    cap_run = run_cap(purpose)
    if cap_run is not None and est > cap_run:
        raise DailyBudgetReached(f"run:{purpose.value}")

    cap_purpose = purpose_daily_cap(purpose)
    ceiling_cad = settings.AI_MONTHLY_OPTIONAL_CEILING_CAD
    need_day = settings.AI_DAILY_BUDGET_USD is not None
    need_purpose = cap_purpose is not None
    need_background = (
        surface is Surface.BACKGROUND
        and settings.AI_BACKGROUND_DAILY_CAP_USD is not None)
    need_month = ceiling_cad is not None
    if not (need_day or need_purpose or need_background or need_month):
        return
    spent = await _spent_slices(
        session, owner, day_start=day_start, month_start=month_start,
        purpose=purpose)

    if need_day and _breaches(spent["day"], est, settings.AI_DAILY_BUDGET_USD):
        # Message kept stable: callers/tests match on it.
        raise DailyBudgetReached(
            "daily", "Daily AI budget reached; preserved data remains available")

    if need_purpose and _breaches(spent["day_purpose"], est, cap_purpose):
        raise DailyBudgetReached(f"purpose_daily:{purpose.value}")

    if need_background and _breaches(
            spent["day_background"], est,
            settings.AI_BACKGROUND_DAILY_CAP_USD):
        raise DailyBudgetReached("background_daily")

    if need_month:
        ceiling_usd = ceiling_cad / settings.AI_USD_TO_CAD
        if surface is Surface.BACKGROUND:
            # Interactive reserve: background stops before the last slice.
            allowed = ceiling_usd * (1.0 - settings.AI_INTERACTIVE_RESERVE_FRACTION)
            if _breaches(spent["month_background"], est, allowed):
                raise DailyBudgetReached("monthly_ceiling_background_reserve")
        if _breaches(spent["month"], est, ceiling_usd):
            raise DailyBudgetReached("monthly_ceiling")


async def reserve_budget(
    session: AsyncSession, owner: uuid.UUID, *, purpose: Purpose,
    surface: Surface, estimated_usd: float,
) -> AIBudgetReservation:
    """Atomically check nested caps and hold ``estimated_usd`` against them.

    On Postgres an advisory transaction lock serializes reservers for one
    owner, so the check+insert cannot race; the hold then counts against
    caps for every later check until settled/released/expired. Callers
    should settle with actual effective cost or release on failure.
    """
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"lifelog-budget:{owner}"},
        )
    await check_caps(session, owner, purpose=purpose, surface=surface,
                     estimated_usd=estimated_usd)
    reservation = AIBudgetReservation(
        owner_user_id=owner, purpose=purpose.value, surface=surface.value,
        estimated_micro_usd=to_micro(estimated_usd),
        expires_at=_now() + timedelta(seconds=settings.AI_RESERVATION_TTL_SECONDS),
    )
    session.add(reservation)
    await session.flush()
    return reservation


async def settle_reservation(
    session: AsyncSession, reservation: AIBudgetReservation | None,
    *, actual_usd: float,
) -> None:
    if reservation is None or reservation.status != "reserved":
        return
    reservation.status = "settled"
    reservation.settled_micro_usd = to_micro(actual_usd)
    reservation.settled_at = _now()
    await session.flush()


async def release_reservation(
    session: AsyncSession, reservation: AIBudgetReservation | None,
) -> None:
    if reservation is None or reservation.status != "reserved":
        return
    reservation.status = "released"
    reservation.settled_at = _now()
    await session.flush()


def degradation_state(
    *, daily_background_fraction: float, monthly_fraction: float,
    provider_down: bool = False,
) -> dict[str, Any]:
    """Degradation ladder (vision s7). Pure: fractions in, directives out.

    Invariant at every rung: capture, the record, deterministic brief, and
    lexical recall never stop; only metered interpretation degrades, and
    deferred coverage stays queued with its reason.
    """
    if provider_down:
        rung = 5
    elif monthly_fraction >= 1.0:
        rung = 4
    elif daily_background_fraction >= 1.0:
        rung = 3
    elif daily_background_fraction >= 0.9:
        rung = 2
    elif daily_background_fraction >= 0.7:
        rung = 1
    else:
        rung = 0
    return {
        "rung": rung,
        "label": ["normal", "throttle", "cheapen", "pause_optional",
                  "monthly_ceiling", "provider_down"][rung],
        "quiet_window_seconds": 900 if rung >= 1 else settings.INTELLIGENCE_QUIET_SECONDS,
        "escalation_allowed": rung < 2,
        "vision_mode": "local_ocr_only" if rung >= 2 else "model_on_ocr_failure",
        "stt_mode": "local" if rung >= 2 else "local_default_cloud_escalation",
        "reasoning_effort": "none" if rung >= 2 else "low",
        "rerank_allowed": rung < 2,
        "background_llm_allowed": rung < 3,
        "interactive_llm_allowed": rung < 5,
        "capture_allowed": True,
        "deterministic_brief_allowed": True,
        "lexical_recall_allowed": True,
        "daily_background_fraction": round(daily_background_fraction, 4),
        "monthly_fraction": round(monthly_fraction, 4),
    }


async def current_degradation(
    session: AsyncSession, owner: uuid.UUID, *, provider_down: bool = False,
) -> dict[str, Any]:
    now = _now()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    cap = settings.AI_BACKGROUND_DAILY_CAP_USD
    daily_fraction = (
        await _spent(session, owner, day_start, surface=Surface.BACKGROUND) / cap
        if cap else 0.0
    )
    ceiling_cad = settings.AI_MONTHLY_OPTIONAL_CEILING_CAD
    monthly_fraction = 0.0
    if ceiling_cad:
        monthly_fraction = (
            await _spent(session, owner, month_start)
            / (ceiling_cad / settings.AI_USD_TO_CAD)
        )
    return degradation_state(
        daily_background_fraction=daily_fraction,
        monthly_fraction=monthly_fraction, provider_down=provider_down)


async def meter(session: AsyncSession, owner: uuid.UUID) -> dict[str, Any]:
    """User-facing per-purpose meter (vision s8.4): charged, shadow, caps."""
    now = _now()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    rows = (await session.execute(
        select(
            AIUsage.purpose,
            func.coalesce(func.sum(AIUsage.cost), 0.0),
            func.coalesce(func.sum(AIUsage.shadow_cost), 0.0),
            func.coalesce(func.sum(_effective()), 0.0),
            func.count(AIUsage.id),
            func.coalesce(func.avg(AIUsage.latency_ms), 0.0),
        ).where(AIUsage.owner_user_id == owner, AIUsage.created_at >= month_start)
        .group_by(AIUsage.purpose)
    )).all()
    by_purpose: dict[str, Any] = {}
    for purpose, charged, shadow, effective, count, avg_latency in rows:
        name = purpose or "unclassified"
        cap = purpose_daily_cap(Purpose(purpose)) if purpose in {p.value for p in Purpose} else None
        by_purpose[name] = {
            "charged_usd": float(charged), "shadow_usd": float(shadow),
            "effective_usd": float(effective), "records": int(count),
            "avg_latency_ms": round(float(avg_latency), 1),
            "daily_cap_usd": cap,
            "spent_today_usd": (
                await _spent(session, owner, day_start, purpose=Purpose(purpose),
                             include_reservations=False)
                if purpose in {p.value for p in Purpose} else None
            ),
        }
    charged_month = sum(v["charged_usd"] for v in by_purpose.values())
    shadow_month = sum(v["shadow_usd"] for v in by_purpose.values())
    effective_month = sum(v["effective_usd"] for v in by_purpose.values())
    reserved = float(await session.scalar(
        select(func.coalesce(func.sum(AIBudgetReservation.estimated_micro_usd), 0)).where(
            AIBudgetReservation.owner_user_id == owner,
            AIBudgetReservation.status == "reserved",
            AIBudgetReservation.expires_at > now)) or 0) / 1_000_000
    effective_cad = effective_month * settings.AI_USD_TO_CAD
    return {
        "period_start": month_start.isoformat(),
        "charged_usd": charged_month,
        "shadow_usd": shadow_month,
        "effective_usd": effective_month,
        "effective_cad": effective_cad,
        "reserved_usd": reserved,
        "by_purpose": by_purpose,
        "caps": caps_snapshot(),
        "warning": effective_cad >= settings.AI_MONTHLY_WARNING_CAD,
        "optional_ceiling_reached": (
            settings.AI_MONTHLY_OPTIONAL_CEILING_CAD is not None
            and effective_cad >= settings.AI_MONTHLY_OPTIONAL_CEILING_CAD),
        "degradation": await current_degradation(session, owner),
        "plain": (
            f"This month: charged ${charged_month:.2f} "
            f"(shadow ${shadow_month:.2f} if free access ended). "
            "Capture and the deterministic brief are never capped."
        ),
    }
