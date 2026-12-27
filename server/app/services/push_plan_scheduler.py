"""CM scheduler caller for the CA whole-cap push plan.

CA shipped ``plan_owner_pushes`` as the whole-schedule planning
contract (ratified lead+main, provisional lead, digest, one daily +
rolling-weekly budget, tier-A displacement) but no timer ever
applied it: automatic displacement of a pending lower-tier push by
a proven tier-A S1 awaited a scheduler, and provisional/digest
minting only happened when the owner happened to open a surface.

This sweep is that caller. Per owner, bounded and isolated:

1. ``plan_owner_pushes`` allocates against every push already on
   the schedule (caps/quiet hours from the owner's settings;
   cap 0 defers proactive work counted, a ratified explicit owner
   reminder still plans and counts).
2. ``apply_push_displacements`` cancels only the pending,
   non-explicit pushes the plan displaced -- and only for
   candidates this run will actually materialize, so a bounded-out
   candidate never destroys a scheduled push for nothing.
   Delivered pushes are never displaced (re-checked at apply).
3. Planned fires materialize through the existing delivery paths,
   never by copying ``plan.plans`` fire times into rows:
   ratified candidates go through ``ensure_due_reminder`` (which
   re-checks quarantine / requires-review / auto-activation /
   explicit timing / quiet hours / sleep anchor and is idempotent),
   provisional/digest candidates through
   ``sweep_inbox_escalations`` (hedged naming, hard 21:00-08:00
   night guard + quiet clamp, budget re-check; planning or
   scheduling a provisional ratifies nothing). A candidate the
   plan deferred or marked no-push is never handed to a delivery
   path by this sweep, so the cap the plan enforced cannot be
   busted by the materializer. Delivery-guard refusals are
   counted with a reason, not silently claimed as planned.
4. One content-free audit row per owner summarizes counts,
   deferred reasons, explicit-bypass fires and the allocation;
   an identical no-op re-plan does not re-audit, and a re-run
   mints nothing twice (already-planned candidates are skipped).

One owner's failure rolls back only that owner (savepoint, then
commit per owner) and never blocks the rest. No model egress, no
titles in audit/stats: candidate ids are hashed in the audit.
"""

import hashlib
import json
import uuid
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.logger import get_logger

logger = get_logger(__name__)

AUDIT_ACTION = "push_plan_applied"
DEFAULT_OWNER_LIMIT = 100
DEFAULT_PER_OWNER_PLAN_LIMIT = 50


def _hash_id(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


async def _relevant_owner_ids(
    session: AsyncSession, *, owner_limit: int,
) -> tuple[list[uuid.UUID], bool]:
    """Owners with plannable work, deterministic order, bounded.

    Relevant = a planned/in-progress or suggested commitment (CZ2
    direct suggested entries have no card; integration-17), a
    pending review card, or a pending push already spending the
    budget. Returns
    (ids, truncated) so a bound hit is reported, never silent.
    """
    from app.models.context import ReviewItem
    from app.models.files import Commitment, Notification
    from app.services.stakes_gate import PUSH_NOTIFICATION_KINDS

    owners: set[uuid.UUID] = set()
    for stmt in (
        select(Commitment.owner_user_id).where(
            Commitment.status.in_(
                ["planned", "in_progress", "suggested"])).distinct(),
        select(ReviewItem.user_id).where(
            ReviewItem.status == "pending").distinct(),
        select(Notification.owner_user_id).where(
            Notification.status == "pending",
            Notification.kind.in_(list(PUSH_NOTIFICATION_KINDS)),
        ).distinct(),
    ):
        owners.update(
            row for row in (await session.execute(stmt)).scalars()
            if row is not None)
    ordered = sorted(owners, key=str)
    return ordered[:owner_limit], len(ordered) > owner_limit


async def _owner_wake(session: AsyncSession, owner_id: uuid.UUID) -> time:
    """Ratified personal-day wake (sleep end / boundary), else 07:00."""
    from app.models.planning import PlanningProfile
    from app.services.personal_day import anchor_config, parse_wall_time

    profile = await session.scalar(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == owner_id))
    anchor = anchor_config(profile.data) if profile else None
    if anchor:
        wake = parse_wall_time(anchor.get("sleep_end")) \
            or parse_wall_time(anchor.get("boundary_time"))
        if wake is not None:
            return wake
    return time(7, 0)


async def _apply_owner_plan(
    session: AsyncSession,
    owner_id: uuid.UUID,
    *,
    now: datetime,
    per_owner_plan_limit: int,
    daily_cap: int | None,
    weekly_cap: int | None,
) -> dict[str, Any]:
    # Integration-23 (DF x CM): a pending standalone held push must
    # reconcile on the scheduler cadence even when the plan carries
    # no candidate for it -- an owner who started deciding (or
    # decided the pile) after the 09:00 slot was scheduled would
    # otherwise still get the stale lead push, because the plan
    # suppresses the lead candidate and no sweep ever ran to cancel
    # it. One sweep reconciles/converts/refreshes the slot under
    # its own caps/attention walls; it cannot mint a second
    # standalone while the slot exists.
    from app.models.files import Commitment, Notification
    from app.models.ownership import AgentAuditEvent
    from app.services.audit import record_audit
    from app.services.commitments import ensure_due_reminder
    from app.services.escalation import NOTIFICATION_KIND, sweep_inbox_escalations
    from app.services.stakes_gate import (
        PushPlan,
        apply_push_displacements,
        plan_owner_pushes,
    )

    pending_standalone = any(
        (row.payload or {}).get("standalone_held_due")
        for row in list((await session.execute(select(Notification).where(
            Notification.owner_user_id == owner_id,
            Notification.kind == NOTIFICATION_KIND,
            Notification.status == "pending",
        ))).scalars()))
    if pending_standalone:
        await sweep_inbox_escalations(session, owner_id, now=now)

    wake = await _owner_wake(session, owner_id)
    plan = await plan_owner_pushes(
        session, owner_id, now=now, wake=wake,
        daily_cap=daily_cap, weekly_cap=weekly_cap)

    # Bounded per owner: materialize at most N planned fires, in
    # the plan's stakes order. The rest defer counted this run;
    # the next interval re-plans them against the then-schedule.
    bounded = plan.plans[:per_owner_plan_limit]
    overflow = plan.plans[per_owner_plan_limit:]
    deferred = list(plan.deferred) + [
        {"id": entry["id"], "reason": "scheduler_bound",
         "day": str(entry["fire_at"])[:10]}
        for entry in overflow
    ]
    materialize_ids = {entry["id"] for entry in bounded}
    # Displacements only for candidates actually materialized:
    # cancelling a push for a bounded-out candidate frees a slot
    # nobody takes and loses the scheduled push for nothing.
    applicable = PushPlan(displaced=[
        entry for entry in plan.displaced
        if entry.get("displaced_by") in materialize_ids
    ])
    displaced = await apply_push_displacements(
        session, owner_id, applicable)

    ratified_ids = list(dict.fromkeys(
        entry["id"] for entry in bounded if entry["shape"] == "ratified"))
    provisional_ids = list(dict.fromkeys(
        entry["id"] for entry in bounded
        if entry["shape"] == "provisional"))
    digest_planned = any(
        entry["shape"] == "digest" for entry in bounded)
    explicit_bypass_fires = sum(
        1 for entry in bounded if entry.get("explicit"))

    materialized = 0
    delivery_deferred: list[dict[str, Any]] = []
    for candidate_id in ratified_ids:
        try:
            commitment = await session.get(
                Commitment, uuid.UUID(candidate_id))
        except (ValueError, TypeError):
            commitment = None
        if commitment is None or commitment.owner_user_id != owner_id:
            delivery_deferred.append(
                {"id": candidate_id, "reason": "candidate_gone"})
            continue
        notice = await ensure_due_reminder(session, commitment)
        if notice is None or notice.status in {"dismissed", "cancelled"}:
            # Delivery guard refused (quarantined, requires-review,
            # unconfirmed auto-activation, owner dismissed, ...).
            # The plan allocated a slot; nothing was minted, and
            # the refusal is counted rather than claimed.
            delivery_deferred.append(
                {"id": candidate_id, "reason": "delivery_guard"})
        else:
            materialized += 1

    if provisional_ids or digest_planned:
        # One sweep mints the hedged lead(s) and/or today's digest
        # under its own night/quiet/budget re-checks, now that
        # displacements freed the slots the plan allocated.
        sweep = await sweep_inbox_escalations(
            session, owner_id, now=now)
        lead_ids = {
            lead["review_item_id"] for lead in sweep.get("leads", [])}
        materialized += len(lead_ids & set(provisional_ids))
        for candidate_id in provisional_ids:
            if candidate_id not in lead_ids:
                delivery_deferred.append({
                    "id": candidate_id,
                    "reason": sweep.get("suppressed_reason")
                    or "provisional_not_scheduled",
                })
        if digest_planned:
            # FS: a coalesced sensitive count line riding an
            # already-allocated push is materialized allocation,
            # not a delivery deferral. FX: same for a named
            # digest coalesced onto an allocated push.
            if sweep.get("notification_id") or sweep.get(
                    "sensitive_count_appended_to") or sweep.get(
                    "digest_coalesced_onto"):
                materialized += 1
            else:
                delivery_deferred.append({
                    "id": next(
                        entry["id"] for entry in bounded
                        if entry["shape"] == "digest"),
                    "reason": sweep.get("suppressed_reason")
                    or "digest_not_scheduled",
                })

    all_deferred = deferred + delivery_deferred
    deferred_reasons = dict(Counter(
        entry["reason"] for entry in all_deferred))
    allocated = {
        day.isoformat(): count
        for day, count in sorted(plan.allocated.items())
    }
    summary: dict[str, Any] = {
        "planned_fires": len(bounded),
        "materialized": materialized,
        "displaced": displaced,
        "already_planned": len(plan.already_planned),
        "no_push": len(plan.no_push),
        "deferred": len(all_deferred),
        "deferred_reasons": deferred_reasons,
        "explicit_bypass_fires": explicit_bypass_fires,
        "allocated": allocated,
    }
    # Audit once per distinct state: a no-op re-plan with the same
    # deferred set and allocation does not spam the ledger every
    # interval, but any materialization/displacement always audits.
    fingerprint = hashlib.sha256(json.dumps({
        "deferred": sorted(
            (_hash_id(str(e["id"])), e["reason"]) for e in all_deferred),
        "no_push": sorted(_hash_id(i) for i in plan.no_push),
        "allocated": allocated,
    }, sort_keys=True).encode()).hexdigest()[:32]
    if bounded or all_deferred or plan.no_push or plan.already_planned:
        last = (await session.execute(
            select(AgentAuditEvent).where(
                AgentAuditEvent.owner_user_id == owner_id,
                AgentAuditEvent.action == AUDIT_ACTION,
            ).order_by(
                col(AgentAuditEvent.created_at).desc(),
                col(AgentAuditEvent.id).desc(),
            ).limit(1))).scalars().first()
        duplicate = (
            not materialized and not displaced and last is not None
            and (last.detail or {}).get("fingerprint") == fingerprint)
        if not duplicate:
            await record_audit(
                session, owner_user_id=owner_id, actor_type="proactive",
                action=AUDIT_ACTION,
                detail={
                    **summary,
                    "deferred_ids": sorted(
                        _hash_id(str(e["id"])) for e in all_deferred),
                    "fingerprint": fingerprint,
                },
            )
    return summary


async def run_push_plan_sweep(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    owner_limit: int = DEFAULT_OWNER_LIMIT,
    per_owner_plan_limit: int = DEFAULT_PER_OWNER_PLAN_LIMIT,
    owner_ids: list[uuid.UUID] | None = None,
    daily_cap: int | None = None,
    weekly_cap: int | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Apply the whole-cap push plan for every relevant owner.

    Bounded (owners per run, planned fires per owner), idempotent,
    failure-isolated per owner. ``daily_cap``/``weekly_cap`` default
    to each owner's attention settings (cap 0 / attention off
    defers proactive work; explicit owner reminders bypass and
    count). Returns content-free aggregate counts.
    """
    moment = now or datetime.now(UTC).replace(tzinfo=None)
    if owner_ids is None:
        owners, truncated = await _relevant_owner_ids(
            session, owner_limit=max(1, owner_limit))
    else:
        owners, truncated = list(owner_ids)[:max(1, owner_limit)], \
            len(owner_ids) > max(1, owner_limit)
    totals: dict[str, Any] = {
        "owners": 0, "owners_truncated": truncated, "errors": 0,
        "planned_fires": 0, "materialized": 0, "displaced": 0,
        "already_planned": 0, "no_push": 0, "deferred": 0,
        "deferred_reasons": {}, "explicit_bypass_fires": 0,
    }
    for owner_id in owners:
        try:
            async with session.begin_nested():
                summary = await _apply_owner_plan(
                    session, owner_id, now=moment,
                    per_owner_plan_limit=max(1, per_owner_plan_limit),
                    daily_cap=daily_cap, weekly_cap=weekly_cap)
            if commit:
                await session.commit()
        except Exception:
            await session.rollback()
            totals["errors"] += 1
            logger.exception(
                "Push-plan sweep failed for owner %s", owner_id)
            continue
        totals["owners"] += 1
        for field in ("planned_fires", "materialized", "displaced",
                      "already_planned", "no_push", "deferred",
                      "explicit_bypass_fires"):
            totals[field] += summary[field]
        for reason, count in summary["deferred_reasons"].items():
            totals["deferred_reasons"][reason] = \
                totals["deferred_reasons"].get(reason, 0) + count
    return totals


def register_push_plan_scheduler(
    scheduler: Any, *, enabled: bool = True,
    interval_minutes: int = 15, runner: Any = None,
) -> bool:
    """Wire the sweep into APScheduler: single instance, coalesced,
    first run delayed past startup. Returns whether registered."""
    if not enabled or runner is None:
        return False
    scheduler.add_job(
        runner,
        "interval",
        minutes=max(5, interval_minutes),
        id="push_plan_scheduler",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
        next_run_time=datetime.now(UTC) + timedelta(minutes=2),
    )
    return True
