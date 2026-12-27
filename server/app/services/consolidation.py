"""Evidence-linked longitudinal synthesis from coalesced dirty scopes."""

import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.logger import get_logger
from app.models.claims import MemoryClaim
from app.models.intelligence import DirtyScope, MemorySummary
from app.services.derivations import complete_derivation, fail_derivation, fingerprint, start_derivation
from app.services.retrieval import upsert_search_document

logger = get_logger(__name__)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# DW deferred-queue bounds: a known abstention (no transport, cap,
# sensitive withheld, transport down, unusable reply) defers its
# scope with backoff and queues ONCE per owner/reason/24h. The smoke
# failure was the opposite: every scope raised, logged ERROR with a
# traceback, and retried an hour later (110/126 typical, 106/57
# ignorer). Unexpected bugs still log ERROR, also with backoff.
_ABSTAIN_BACKOFF_HOURS = {
    "model_unconfigured": 6.0,
    "budget_cap": 6.0,
    "sensitive_withheld": 24.0,
}
_MAX_BACKOFF_HOURS = 24.0


def _abstain_reason(exc: Exception) -> str | None:
    """Classify a known abstention, or None for a real bug."""
    from app.services.cost_controls import DailyBudgetReached
    from app.services.egress_ledger import SensitiveEgressBlocked
    from app.services.memory_synthesis import SynthesisModelUnavailable
    from app.services.model_layer import ModelUnavailable
    from app.services.model_router import ModelConfigurationError

    if isinstance(exc, SynthesisModelUnavailable):
        return exc.reason
    if isinstance(exc, SensitiveEgressBlocked):
        return "sensitive_withheld"
    if isinstance(exc, DailyBudgetReached):
        return "budget_cap"
    if isinstance(exc, (ModelUnavailable, ModelConfigurationError)):
        return "model_unavailable"
    if isinstance(exc, RuntimeError) and "budget reached" in str(exc):
        return "budget_cap"
    return None


async def _attempt_count(session: AsyncSession, scope: DirtyScope) -> int:
    from sqlmodel import func

    from app.models.intelligence import DerivationAttempt, DerivationRun

    count = await session.scalar(
        select(func.count(DerivationAttempt.id))
        .join(DerivationRun,
              DerivationRun.id == DerivationAttempt.derivation_run_id)
        .where(DerivationRun.target_type == "dirty_scope",
               DerivationRun.target_id == scope.id,
               DerivationRun.purpose == "longitudinal_consolidation"))
    return int(count or 0)


async def _defer_scope(
        session: AsyncSession, scope: DirtyScope, *,
        reason: str) -> float:
    """Pending + bounded backoff; returns the backoff hours."""
    fixed = _ABSTAIN_BACKOFF_HOURS.get(reason)
    if fixed is not None:
        hours = fixed
    else:
        attempts = await _attempt_count(session, scope)
        hours = min(_MAX_BACKOFF_HOURS,
                    float(2 ** max(0, attempts - 1)))
    scope.status = "pending"
    scope.quiet_until = _now() + timedelta(hours=hours)
    scope.updated_at = _now()
    session.add(scope)
    return hours


async def consolidate_dirty_scopes(
    session: AsyncSession, *, limit: int = 20,
    allow_llm_synthesis: bool | None = None,
) -> int:
    """Consume mature invalidations with bounded, retryable model synthesis.

    DQ enablement: ``allow_llm_synthesis=None`` (production default)
    resolves per owner through the model-lane bundle -- ratified
    owners (bundle includes memory_synthesis, lane not switched off)
    or env force-on synthesize; everyone else's scopes stay pending
    and nothing egresses for them. Explicit True/False is the legacy
    operator/test override for every owner in the sweep.

    DW: known abstentions defer with backoff, one WARNING and one
    queue row per owner/reason per sweep-window -- no ERROR storm,
    no unbounded retry. A clean model completion clears the queue.
    """
    from app.core.config import settings
    from app.core.lifecycle_lock import lock_memory

    if not settings.INCREMENTAL_INTELLIGENCE_ENABLED:
        return 0
    if allow_llm_synthesis is False:
        return 0
    now = _now()
    scopes = (
        (
            await session.execute(
                select(DirtyScope)
                .where(
                    (DirtyScope.status.in_(("pending", "queued"))) |
                    ((DirtyScope.status == "running") & (DirtyScope.updated_at < now - timedelta(minutes=10))),
                    ~DirtyScope.reason.startswith("incremental:"),
                    (DirtyScope.quiet_until.is_(None)) | (DirtyScope.quiet_until <= now),
                )
                .order_by(DirtyScope.created_at)
                # Per-owner gating may skip disabled owners' scopes;
                # fetch wider so they cannot starve enabled owners
                # behind them in created_at order, process <= limit.
                .limit(limit if allow_llm_synthesis is True
                       else min(limit * 4, 200))
            )
        )
        .scalars()
        .all()
    )
    completed = 0
    processed = 0
    owner_enabled: dict[uuid.UUID, bool] = {}
    warned: set[tuple[uuid.UUID, str]] = set()
    suppressed_warnings = 0
    owners_model_completed: set[uuid.UUID] = set()
    owners_abstained: set[uuid.UUID] = set()
    for scope in scopes:
        if processed >= limit:
            break
        if allow_llm_synthesis is None:
            if scope.owner_user_id not in owner_enabled:
                from app.services.model_lanes import lane_enabled

                owner_enabled[scope.owner_user_id] = await lane_enabled(
                    session, scope.owner_user_id, "memory_synthesis")
            if not owner_enabled[scope.owner_user_id]:
                continue  # stays pending; ratification revives it
        processed += 1
        await lock_memory(session, scope.owner_user_id)
        await session.refresh(scope)
        if scope.status in {"resolved", "cancelled"} or (
            scope.status == "running" and scope.updated_at >= now - timedelta(minutes=10)
        ):
            continue
        scope.status = "running"
        scope.updated_at = now
        session.add(scope)
        try:
            summary, model_ran = await _consolidate_scope(session, scope)
            if scope.status == "cancelled":
                continue
            if summary is None:
                scope.status = "pending"
                scope.quiet_until = _now() + timedelta(hours=1)
                session.add(scope)
                continue
            scope.status = "resolved"
            scope.updated_at = _now()
            session.add(scope)
            completed += 1
            if model_ran:
                owners_model_completed.add(scope.owner_user_id)
        except Exception as exc:
            reason = _abstain_reason(exc)
            if reason is None:
                logger.exception(
                    "Longitudinal synthesis failed for scope %s",
                    scope.id)
                reason = "synthesis_failed"
            if not session.is_active:
                await session.rollback()
                await session.refresh(scope)
            if scope.status == "cancelled":
                continue
            owners_abstained.add(scope.owner_user_id)
            hours = await _defer_scope(session, scope, reason=reason)
            key = (scope.owner_user_id, reason)
            if key in warned:
                suppressed_warnings += 1
            else:
                warned.add(key)
                if reason != "synthesis_failed":
                    logger.warning(
                        "Longitudinal synthesis abstained (%s) for "
                        "owner %s: %s; scopes deferred %.0fh, queued "
                        "once", reason, scope.owner_user_id, exc,
                        hours)
                from app.services.model_lanes import (
                    record_model_queue_once,
                )

                await record_model_queue_once(
                    session, scope.owner_user_id,
                    purpose="longitudinal_synthesis", reason=reason,
                    target_type="memory_synthesis")
            await session.commit()
    if suppressed_warnings:
        logger.warning(
            "Longitudinal synthesis: %d further deferred scope(s) "
            "this sweep (same abstention, warnings suppressed)",
            suppressed_warnings)
    # A model completion with no abstention this sweep clears the
    # queued/paused label; a mixed sweep keeps it (work remains).
    for owner_id in owners_model_completed - owners_abstained:
        from app.services.audit import record_audit

        await record_audit(
            session, owner_user_id=owner_id, actor_type="system",
            action="model_run_complete",
            target_type="memory_synthesis",
            detail={"purpose": "longitudinal_synthesis"})
    await session.flush()
    return completed


async def _consolidate_scope(
        session: AsyncSession, scope: DirtyScope,
) -> tuple[MemorySummary | None, bool]:
    """(summary, model_ran). model_ran only when synthesis actually
    called a model -- a deterministic summary must not clear the
    queued/paused label or claim a model success (DW)."""
    from app.core.lifecycle_lock import lock_memory
    from app.services.context import disclosure_clause, target_visible
    from app.services.memory_dependencies import depend

    await lock_memory(session, scope.owner_user_id)
    entity_ids = {uuid.UUID(value) for value in scope.entity_ids}
    statement = select(MemoryClaim).where(
        MemoryClaim.owner_user_id == scope.owner_user_id,
        MemoryClaim.reconciliation_status.in_(("accepted", "corroborating", "pending", "conflicting")),
        MemoryClaim.invalidated_at.is_(None),
        disclosure_clause(scope.owner_user_id, "memory_claim", MemoryClaim.id, None),
    )
    if entity_ids:
        statement = statement.where((MemoryClaim.subject_entity_id.in_(entity_ids)) |
                                    (MemoryClaim.object_entity_id.in_(entity_ids)))
    elif scope.occurred_from or scope.occurred_until:
        # Period summaries must not silently include the owner's entire archive.
        if scope.occurred_from:
            statement = statement.where(MemoryClaim.valid_from >= scope.occurred_from)
        if scope.occurred_until:
            statement = statement.where(MemoryClaim.valid_from <= scope.occurred_until)
    claims = (await session.execute(
        statement.order_by(MemoryClaim.learned_at.desc(), MemoryClaim.id).limit(500)
    )).scalars().all()
    claims = [claim for claim in claims if await target_visible(
        session, user_id=scope.owner_user_id, target_type="memory_claim", target_id=claim.id, area_id=None,
    )]
    if entity_ids:
        claims = [
            claim for claim in claims if claim.subject_entity_id in entity_ids or claim.object_entity_id in entity_ids
        ]
    candidates = claims
    # Keep earlier context as well as the newest observations within the bounded
    # candidate window. A repeated recent signal must not erase the beginning.
    selected = [candidates[index // 2 if index % 2 == 0 else -(index // 2 + 1)]
                for index in range(min(len(candidates), 100))]
    claims, used_chars = [], 0
    for claim in selected:
        size = len(json.dumps(claim.data, default=str))
        if used_chars + size <= 28000:
            claims.append(claim)
            used_chars += size
    observations = [
        {
            "claim_id": str(claim.id),
            "kind": claim.kind,
            "predicate": claim.predicate,
            "value": claim.value,
            "valid_from": claim.valid_from.isoformat() if claim.valid_from else None,
            "valid_until": claim.valid_until.isoformat() if claim.valid_until else None,
            "quality_score": claim.quality_score,
            "statement": claim.data.get("statement"), "quote": (claim.data.get("quote") or "")[:4000],
            "subject": claim.data.get("subject"), "modality": claim.modality,
            "status": claim.reconciliation_status, "attribution": claim.data.get("attribution"),
            "source_type": claim.data.get("source_type"), "source_id": claim.data.get("source_id"),
            "observed_at": claim.data.get("observed_at"),
            "authority_class": claim.authority_class,
        }
        for claim in claims
    ]
    dependency_hash = fingerprint(
        {
            "entities": sorted(str(identifier) for identifier in entity_ids),
            "period": [scope.occurred_from, scope.occurred_until],
            "observations": observations,
        }
    )
    derivation_key = fingerprint(
        {
            "purpose": "grounded_longitudinal_synthesis_v2",
            "owner": str(scope.owner_user_id),
            "dependency_hash": dependency_hash,
        }
    )
    existing = (
        await session.execute(
            select(MemorySummary).where(
                MemorySummary.owner_user_id == scope.owner_user_id,
                MemorySummary.derivation_key == derivation_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None and not existing.is_superseded and not existing.invalidated_at:
        return existing, False
    quoted = [item for item in observations if item["quote"]]
    if quoted:
        # DW: abstain before creating a derivation attempt when no
        # transport exists -- unconfigured retries must not mint
        # attempt rows sweep after sweep.
        from app.services.memory_synthesis import (
            SynthesisModelUnavailable,
            synthesis_model_configured,
        )

        if not synthesis_model_configured():
            raise SynthesisModelUnavailable(
                "model_unconfigured",
                "memory synthesis abstains: no Fireworks helper "
                "and no summarization deployment configured; "
                "nothing egressed")
    run, attempt, should_run = await start_derivation(
        session,
        owner_user_id=scope.owner_user_id,
        purpose="longitudinal_consolidation",
        target_type="dirty_scope",
        target_id=scope.id,
        inputs={"dependency_hash": dependency_hash,
                "withdrawn_at": existing.invalidated_at if existing else None},
        processor="core.longitudinal_synthesis",
        processor_version="2",
        ontology_version="1",
        policy_snapshot={"reason": scope.reason, "materiality": scope.materiality},
        budget_snapshot={"claims": 100, "requests": 2, "tools": 0},
    )
    for claim in claims:
        await depend(session, scope.owner_user_id, "memory_claim", claim.id, "derivation_run", run.id)
    await depend(session, scope.owner_user_id, "dirty_scope", scope.id, "derivation_run", run.id)
    await session.commit()
    from app.services.memory_synthesis import synthesize_memory

    try:
        insights = await synthesize_memory(session, owner=scope.owner_user_id, run_id=run.id,
                                          observations=quoted) if quoted else []
    except Exception as exc:
        await lock_memory(session, scope.owner_user_id)
        await session.refresh(run)
        await session.refresh(scope)
        if run.status != "cancelled":
            await fail_derivation(session, run, attempt, exc)
        raise
    await lock_memory(session, scope.owner_user_id)
    await session.refresh(run)
    await session.refresh(scope)
    if run.status == "cancelled" or scope.status == "cancelled":
        return None, bool(quoted)
    # Exact dependencies permit withdrawal during I/O. Check access again before
    # publishing a new projection or replacing an old one.
    for claim in claims:
        await session.refresh(claim)
        if claim.invalidated_at or not await target_visible(
            session, user_id=scope.owner_user_id, target_type="memory_claim", target_id=claim.id, area_id=None,
        ):
            await fail_derivation(session, run, attempt, RuntimeError("Synthesis evidence changed"))
            raise RuntimeError("Synthesis evidence changed")
    scope_type = "entity" if len(entity_ids) == 1 else "period"
    scope_id = next(iter(entity_ids)) if len(entity_ids) == 1 else None
    summary_text = "\n".join(f"{item['kind']}: {item['text']}" for item in insights)
    summary_text = summary_text or _summary_text(scope, observations)
    summary = existing or MemorySummary(
        owner_user_id=scope.owner_user_id,
        scope_type=scope_type,
        scope_id=scope_id,
        period_from=scope.occurred_from,
        period_until=scope.occurred_until,
        summary_text=summary_text,
        observations=insights,
        evidence_refs=[{"type": "memory_claim", "id": str(claim.id)} for claim in claims],
        dependency_hash=dependency_hash,
        derivation_key=derivation_key,
        coverage={"claim_count": len(observations), "source_count": len(scope.source_refs),
                  "exhaustive": False, "claim_limit": 100, "interpretation": "revisable_synthesis"},
    )
    if existing:
        summary.summary_text = summary_text
        summary.observations = insights
        summary.is_superseded, summary.invalidated_at, summary.superseded_by = False, None, None
    previous = (
        (
            await session.execute(
                select(MemorySummary).where(
                    MemorySummary.owner_user_id == scope.owner_user_id,
                    MemorySummary.scope_type == scope_type,
                    MemorySummary.scope_id == scope_id,
                    MemorySummary.period_from == scope.occurred_from,
                    MemorySummary.period_until == scope.occurred_until,
                    MemorySummary.is_superseded == False,
                    MemorySummary.id != summary.id,
                )
            )
        )
        .scalars()
        .all()
    )
    session.add(summary)
    await session.flush()
    for claim in claims:
        await depend(session, scope.owner_user_id, "memory_claim", claim.id, "memory_summary", summary.id)
    for item in previous:
        item.is_superseded = True
        item.invalidated_at = _now()
        item.superseded_by = summary.id
        session.add(item)
    await upsert_search_document(
        session,
        source_type="memory_summary",
        source_id=summary.id,
        title=f"Memory summary: {scope.reason}",
        content=summary.summary_text,
        occurred_at=scope.occurred_until or scope.occurred_from,
        metadata={"owner_user_id": str(scope.owner_user_id), "scope_id": str(scope.id)},
    )
    if should_run:
        await complete_derivation(
            session,
            run,
            attempt,
            output_refs={"memory_summary_id": str(summary.id), "claim_count": len(observations)},
        )
    return summary, bool(quoted)


def _summary_text(scope: DirtyScope, observations: list[dict]) -> str:
    if not observations:
        return f"No reconciled claims currently support the {scope.reason} scope."
    lines = []
    for item in observations[:20]:
        text = item.get("statement") or item["quote"] or (
            str(item["predicate"]) + ": " + json.dumps(item.get("value"), default=str)
        )
        lines.append(f"{item.get('observed_at') or 'Undated'}: {text}")
    return "\n".join(lines)
