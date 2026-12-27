"""DI+DQ: model lanes default ON once the owner ratifies (+ key present).

Disease (DISEASES-defaults-scorer.md s1): env-only default-off
flags meant the shipped product was the deterministic pipeline whose
F1 fails every gate, while the model quality that justifies the
product was never in the product path. The egress packet walls,
ledger-before-call and nested cost caps already exist; the missing
piece was one owner decision with an in-product surface.

Shape (copies school's healthy dormant-until-ratified pattern):

- Each lane flag is tri-state. ``None`` (unset, the default) = auto:
  the lane is ON for an owner who has ratified the model-lane bundle
  in product, unless that owner switched the lane off. ``True`` =
  operator force-on (legacy deployments; the operator is the owner
  on a self-hosted instance). ``False`` = operator hard-off kill
  switch that beats ratification. Env is now an override, not the
  only switch.
- Ratification and per-lane switches are owner audit events
  (append-only, content-free, latest wins): no migration, and the
  decision itself is in the same ledger as the egress it authorizes.
- Ratified but no key = enabled and abstaining (``on_no_key``):
  stub clients make zero calls, zero egress, no fake success; the
  status surface and banner say so. Deterministic fallback carries.
- Cost caps bind these lanes too. The DeepSeek-direct lanes used to
  bypass ``cost_controls.check_caps`` entirely (only the ask checker,
  via ``call_llm``, was capped); default-on without that wiring would
  spend uncapped. Every real-provider lane run now checks the nested
  caps BEFORE its egress-ledger row (a capped run ledgers no egress,
  because none happens) and records shadow-priced usage after a
  completed run so spend accumulates against the caps. Fake/stub
  clients spend nothing and are not gated, matching the existing
  injected-client convention; packet walls are untouched.
"""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.config import settings
from app.models.ownership import AgentAuditEvent
from app.services.cost_controls import (
    DailyBudgetReached,
    Purpose,
    Surface,
    check_caps,
    estimate_call_usd,
)

LANE_FLAGS: dict[str, str] = {
    "nightly_adjudication": "MODEL_NIGHTLY_ENABLED",
    "capture_extraction": "MODEL_EXTRACTION_ENABLED",
    "nightly_stakes": "MODEL_STAKES_ENABLED",
    "brief_phrasing": "MODEL_BRIEF_PHRASING_ENABLED",
    "ask_pipeline": "MODEL_ASK_PIPELINE_ENABLED",
    # DQ: longitudinal memory synthesis joins the bundle (was env-only
    # default-off, DI residual / R17). Its flag keeps the legacy env
    # name; tri-state semantics are identical to the other lanes.
    "memory_synthesis": "AUTOMATIC_MEMORY_SYNTHESIS_ENABLED",
}
LANES = tuple(LANE_FLAGS)

# Audit purposes (egress/queue/complete rows) per lane, for queue rows
# written when a cap refuses a run before any egress.
LANE_PURPOSES: dict[str, str] = {
    "nightly_adjudication": "nightly_inference",
    "capture_extraction": "obligation_extraction",
    "nightly_stakes": "stakes_tier",
    "brief_phrasing": "brief_phrasing",
    "ask_pipeline": "ask_pipeline",
    "memory_synthesis": "longitudinal_synthesis",
}

# Which nested-cap purpose each lane spends against. All background:
# none of these may touch the interactive reserve.
LANE_COST_PURPOSE: dict[str, Purpose] = {
    "nightly_adjudication": Purpose.INTERPRET,
    "capture_extraction": Purpose.EXTRACT,
    "nightly_stakes": Purpose.INTERPRET,
    "brief_phrasing": Purpose.BRIEF,
    "ask_pipeline": Purpose.INTERPRET,
    "memory_synthesis": Purpose.SYNTHESIS,
}

# Conservative per-run token estimates for the pre-flight cap check
# and shadow usage when the provider reply carries no token counts.
# Cheap-tier shadow rates make these fractions of a cent; the point
# is that a lane near a cap is refused before spending, and completed
# runs accumulate against the cap instead of counting as $0.
LANE_TOKEN_ESTIMATE: dict[str, tuple[int, int]] = {
    "nightly_adjudication": (20_000, 4_000),
    "capture_extraction": (4_000, 1_000),
    "nightly_stakes": (8_000, 2_000),
    "brief_phrasing": (4_000, 1_000),
    "ask_pipeline": (8_000, 512),
    "memory_synthesis": (12_000, 2_000),
}

RATIFICATION_ACTION = "model_lanes_ratification"
SWITCH_ACTION = "model_lane_switch"
_NON_SPENDING_PROVIDERS = {"stub", "fake", "test", "local", "ollama"}


def env_override(lane: str) -> bool | None:
    """Operator override for a lane: True force-on, False hard-off,
    None auto (owner ratification decides)."""
    value = getattr(settings, LANE_FLAGS[lane], None)
    return value if isinstance(value, bool) else None


def key_configured() -> bool:
    """Cheap-lane transport configured (no key material read).

    DU: the Fireworks Secure Vault helper counts -- its path being
    set and present is the configuration; the raw key never enters
    this process. DeepSeek-direct remains the legacy alternative."""
    from app.services.fireworks_client import fireworks_configured

    return fireworks_configured() or bool(
        getattr(settings, "DEEPSEEK_API_KEY", None))


# Lanes that historically ran only on the general provider stack
# (call_llm / _configured_model), not the DeepSeek-direct client.
# DW: a configured Fireworks helper now serves them too (pinned
# model, same consent/caps/ledger walls in their callers), so their
# "key" story is helper OR a configured general deployment -- stated
# per lane in model_status instead of collapsing into one flag.
GENERAL_PROVIDER_LANES = frozenset({"ask_pipeline", "memory_synthesis"})


def lane_model_configured(lane: str) -> bool:
    """Is a model actually configured for this lane? (No key material.)"""
    if lane not in GENERAL_PROVIDER_LANES:
        return key_configured()
    from app.services.fireworks_client import fireworks_configured

    if fireworks_configured():
        return True
    try:
        from app.services.model_router import ModelRole, model_router

        role = (ModelRole.SUMMARIZATION if lane == "memory_synthesis"
                else ModelRole.GENERAL)
        return bool(model_router.deployments_for(role))
    except Exception:
        return False


async def record_model_queue_once(
        session: AsyncSession, owner_id: uuid.UUID, *,
        purpose: str, reason: str, target_type: str,
        window_hours: float = 24.0, now: Any = None) -> bool:
    """DW: one durable queue row per owner/purpose/reason per window.

    The banner/status pending count is queue rows since last success;
    re-queueing the same abstention every sweep (110 synthesis ERRORs
    in the smoke) inflates that count and spams the ledger without
    adding information. A queue row already pending (after the last
    complete for this purpose) inside the window is the loud signal;
    a fresh failure after a success queues again immediately.
    Returns True when a row was written."""
    from datetime import UTC, datetime, timedelta

    moment = now or datetime.now(UTC).replace(tzinfo=None)
    rows = list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == owner_id,
            col(AgentAuditEvent.action).in_(
                ["model_queue", "model_run_complete"]),
        ).order_by(col(AgentAuditEvent.created_at).desc()))).scalars())
    for row in rows:
        if str((row.detail or {}).get("purpose") or "") != purpose:
            continue
        if row.action == "model_run_complete":
            break
        if (str((row.detail or {}).get("reason") or "") == reason
                and row.created_at >= moment - timedelta(
                    hours=window_hours)):
            return False  # already queued loudly; do not spam
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=owner_id, actor_type="system",
        action="model_queue", target_type=target_type,
        detail={"purpose": purpose, "reason": reason})
    return True


async def _owner_decisions(
        session: AsyncSession, owner_id: uuid.UUID) -> dict[str, Any]:
    """Latest ratification + per-lane switches from the audit ledger."""
    rows = list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == owner_id,
            col(AgentAuditEvent.action).in_(
                [RATIFICATION_ACTION, SWITCH_ACTION]),
        ))).scalars())
    # seq is written monotonically per owner; created_at ties (same
    # microsecond) must never resurrect an older decision.
    rows.sort(key=lambda r: (int((r.detail or {}).get("seq") or 0),
                             r.created_at))
    ratified = False
    ratified_at = None
    ratified_lanes: set[str] = set()
    switches: dict[str, bool] = {}
    for row in rows:
        detail = row.detail or {}
        if row.action == RATIFICATION_ACTION:
            ratified = bool(detail.get("ratified"))
            ratified_at = row.created_at if ratified else None
            # DQ consent scope: a ratification covers exactly the lanes
            # named when the owner decided. A lane added later (memory
            # synthesis) does NOT silently join an old ratification;
            # it needs re-ratification or an explicit per-lane switch.
            # Legacy rows without a lane list cover the original five.
            named = detail.get("lanes")
            ratified_lanes = (
                {str(x) for x in named if str(x) in LANE_FLAGS}
                if isinstance(named, list) and named
                else set(LANE_FLAGS) - {"memory_synthesis"})
            if not ratified:
                ratified_lanes = set()
        elif detail.get("lane") in LANE_FLAGS:
            switches[str(detail["lane"])] = bool(detail.get("enabled"))
    return {"ratified": ratified, "ratified_at": ratified_at,
            "ratified_lanes": ratified_lanes,
            "switches": switches, "decisions": len(rows)}


async def resolve_lanes(
        session: AsyncSession, owner_id: uuid.UUID) -> dict[str, Any]:
    """Per-owner lane enablement: env override > lane switch > bundle.

    ``enabled`` means the lane will run on schedule; with no key it
    abstains visibly (``on_no_key`` in model_status), it does not
    silently become off or fake a run.
    """
    decisions = await _owner_decisions(session, owner_id)
    lanes: dict[str, dict[str, Any]] = {}
    for lane in LANES:
        override = env_override(lane)
        switch = decisions["switches"].get(lane)
        if override is not None:
            enabled, source = override, (
                "env_force_on" if override else "env_hard_off")
        elif switch is False:
            enabled, source = False, "switched_off"
        elif decisions["ratified"] and lane in decisions["ratified_lanes"]:
            enabled, source = True, "ratified"
        elif decisions["ratified"] and switch is True:
            # Explicit per-lane switch-on after bundle ratification is
            # consent for a lane added after that ratification (DQ).
            enabled, source = True, "switched_on"
        elif decisions["ratified"]:
            enabled, source = False, "not_in_ratified_bundle"
        elif switch is True:
            # A per-lane switch-on without bundle ratification is not
            # consent to egress; the bundle decision comes first.
            enabled, source = False, "not_ratified"
        else:
            enabled, source = False, "not_ratified"
        lanes[lane] = {
            "enabled": enabled,
            "source": source,
            "env_override": override,
            "switch": switch,
            # In-product switch can only move auto lanes; an env
            # override is the operator's, stated honestly in the UI.
            "switchable": override is None,
        }
    return {
        "ratified": decisions["ratified"],
        "ratified_lanes": sorted(decisions["ratified_lanes"]),
        "ratified_at": (decisions["ratified_at"].isoformat()
                        if decisions["ratified_at"] else None),
        "key_configured": key_configured(),
        "lanes": lanes,
    }


async def lane_enabled(
        session: AsyncSession, owner_id: uuid.UUID, lane: str) -> bool:
    resolved = await resolve_lanes(session, owner_id)
    return bool(resolved["lanes"][lane]["enabled"])


async def any_lane_enabled(session: AsyncSession, lane: str) -> bool:
    """Scheduler gate: could this lane run for anyone tonight?"""
    override = env_override(lane)
    if override is not None:
        return override
    owner_ids = list((await session.execute(
        select(AgentAuditEvent.owner_user_id).where(
            col(AgentAuditEvent.action).in_(
                [RATIFICATION_ACTION, SWITCH_ACTION]),
        ).distinct())).scalars())
    for owner_id in owner_ids:
        if await lane_enabled(session, owner_id, lane):
            return True
    return False


async def ratified_owner_ids(session: AsyncSession) -> list[uuid.UUID]:
    """Owners whose latest bundle decision is ratified.

    Nightly owner discovery unions these in so a ratified owner with
    no events/commitments yet still gets an honest abstention row
    instead of vanishing from the lane results.
    """
    owner_ids = list((await session.execute(
        select(AgentAuditEvent.owner_user_id).where(
            AgentAuditEvent.action == RATIFICATION_ACTION,
        ).distinct())).scalars())
    return [oid for oid in owner_ids
            if (await _owner_decisions(session, oid))["ratified"]]


async def _record_decision(
        session: AsyncSession, owner_id: uuid.UUID, *,
        action: str, detail: dict[str, Any]) -> None:
    from app.services.audit import record_audit

    prior = await _owner_decisions(session, owner_id)
    await record_audit(
        session, owner_user_id=owner_id, actor_type="owner",
        action=action, target_type="model_lanes",
        detail={**detail, "seq": prior["decisions"] + 1})


async def set_ratification(
        session: AsyncSession, owner_id: uuid.UUID, *,
        ratified: bool) -> dict[str, Any]:
    """The one owner decision: model lanes on (egress+caps shown in
    the surface that calls this) or revoked back to deterministic."""
    await _record_decision(
        session, owner_id, action=RATIFICATION_ACTION,
        detail={"ratified": bool(ratified),
                "lanes": list(LANES),
                "key_configured_at_decision": key_configured()})
    return await resolve_lanes(session, owner_id)


async def set_lane_switch(
        session: AsyncSession, owner_id: uuid.UUID, *,
        lane: str, enabled: bool) -> dict[str, Any]:
    if lane not in LANE_FLAGS:
        raise ValueError(f"unknown model lane: {lane}")
    await _record_decision(
        session, owner_id, action=SWITCH_ACTION,
        detail={"lane": lane, "enabled": bool(enabled)})
    return await resolve_lanes(session, owner_id)


# ------------------------------------------------------------ cost caps

def _spends(provider: str | None) -> bool:
    return (provider or "") not in _NON_SPENDING_PROVIDERS


async def lane_budget_gate(
        session: AsyncSession, owner_id: uuid.UUID, lane: str, *,
        provider: str | None) -> dict[str, Any] | None:
    """Pre-egress cap check. Returns a budget_capped status dict (and
    queues the lane on the banner) when a nested cap refuses, else
    None. Must run BEFORE the lane's egress-ledger row: a capped run
    sends nothing, so the ledger must not claim egress."""
    if not _spends(provider):
        return None
    purpose = LANE_COST_PURPOSE[lane]
    in_est, out_est = LANE_TOKEN_ESTIMATE[lane]
    try:
        await check_caps(
            session, owner_id, purpose=purpose,
            surface=Surface.BACKGROUND,
            estimated_usd=estimate_call_usd(
                in_est, out_est, purpose=purpose,
                tier="fireworks" if provider == "fireworks" else "cheap"))
    except DailyBudgetReached as exc:
        from app.services.audit import record_audit

        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_queue", target_type=lane,
            detail={"purpose": LANE_PURPOSES[lane],
                    "reason": f"budget_cap:{exc.cap}",
                    "provider": provider})
        return {"status": "budget_capped", "cap": exc.cap,
                "lane": lane}
    return None


async def record_lane_usage(
        session: AsyncSession, owner_id: uuid.UUID, lane: str, *,
        provider: str | None, model: str | None,
        input_tokens: int = 0, output_tokens: int = 0,
        calls: int = 1, cost_usd: float | None = None,
        latency_ms: int | None = None,
        served_model: str | None = None) -> None:
    """Usage for a completed real-provider lane run, so its spend
    counts against the nested caps (never a silent $0).

    DU: when the transport measured the call (Fireworks helper),
    the provider-reported/computed cost and latency land on the row
    and caps enforce on max(cost, shadow) as everywhere else.
    Unmeasured runs keep the shadow-estimate behaviour."""
    if not _spends(provider):
        return
    from app.models.accounting import AIUsage
    from app.services.usage_accounting import record_usage

    in_est, out_est = LANE_TOKEN_ESTIMATE[lane]
    estimated = not (input_tokens or output_tokens)
    await record_usage(session, AIUsage(
        owner_user_id=owner_id, operation=f"model_lane:{lane}",
        purpose=LANE_COST_PURPOSE[lane].value, surface="background",
        provider=provider or "unknown", model=model or "unknown",
        input_tokens=input_tokens or in_est * max(1, calls),
        output_tokens=output_tokens or out_est * max(1, calls),
        cost=float(cost_usd) if cost_usd is not None else 0.0,
        latency_ms=int(latency_ms) if latency_ms is not None else 0,
        data={"lane": lane, "calls": calls,
              "tokens_estimated": estimated,
              "served_model": served_model,
              "pricing": ("measured" if cost_usd is not None
                          else "shadow_estimate")}))
