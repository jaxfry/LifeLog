"""Bounded, deterministic longitudinal consolidation from coalesced dirty scopes."""

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.claims import MemoryClaim
from app.models.intelligence import DirtyScope, MemorySummary
from app.services.derivations import complete_derivation, fingerprint, start_derivation
from app.services.retrieval import upsert_search_document


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def consolidate_dirty_scopes(session: AsyncSession, *, limit: int = 20) -> int:
    """Consume mature invalidations without a free-running model agent.

    Consolidation is a deterministic, evidence-linked projection. A future model
    synthesis can be added as a separate versioned derivation; this baseline is
    intentionally safe to schedule and easy to inspect.
    """
    now = _now()
    scopes = (
        (
            await session.execute(
                select(DirtyScope)
                .where(
                    DirtyScope.status.in_(("pending", "queued")),
                    (DirtyScope.quiet_until.is_(None)) | (DirtyScope.quiet_until <= now),
                )
                .order_by(DirtyScope.created_at)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    completed = 0
    for scope in scopes:
        scope.status = "running"
        scope.updated_at = now
        session.add(scope)
        try:
            await _consolidate_scope(session, scope)
            scope.status = "resolved"
            scope.updated_at = _now()
            session.add(scope)
            completed += 1
        except Exception:
            scope.status = "pending"
            scope.updated_at = _now()
            session.add(scope)
            raise
    await session.flush()
    return completed


async def _consolidate_scope(session: AsyncSession, scope: DirtyScope) -> MemorySummary:
    entity_ids = {uuid.UUID(value) for value in scope.entity_ids}
    statement = select(MemoryClaim).where(
        MemoryClaim.owner_user_id == scope.owner_user_id,
        MemoryClaim.reconciliation_status.in_(("accepted", "corroborating")),
        MemoryClaim.invalidated_at.is_(None),
    )
    claims = (await session.execute(statement)).scalars().all()
    if entity_ids:
        claims = [
            claim for claim in claims if claim.subject_entity_id in entity_ids or claim.object_entity_id in entity_ids
        ]
    claims = claims[:100]
    observations = [
        {
            "claim_id": str(claim.id),
            "kind": claim.kind,
            "predicate": claim.predicate,
            "valid_from": claim.valid_from.isoformat() if claim.valid_from else None,
            "valid_until": claim.valid_until.isoformat() if claim.valid_until else None,
            "quality_score": claim.quality_score,
        }
        for claim in claims
    ]
    dependency_hash = fingerprint(
        {
            "scope": scope.dependency_hash,
            "claim_ids": [str(claim.id) for claim in claims],
            "claim_states": [claim.reconciliation_status for claim in claims],
        }
    )
    derivation_key = fingerprint(
        {
            "purpose": "deterministic_longitudinal_consolidation",
            "scope_id": str(scope.id),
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
    if existing is not None:
        return existing
    run, attempt, should_run = await start_derivation(
        session,
        owner_user_id=scope.owner_user_id,
        purpose="longitudinal_consolidation",
        target_type="dirty_scope",
        target_id=scope.id,
        inputs={"dependency_hash": dependency_hash},
        processor="core.deterministic_consolidation",
        processor_version="1",
        ontology_version="1",
        policy_snapshot={"reason": scope.reason, "materiality": scope.materiality},
    )
    scope_type = "entity" if len(entity_ids) == 1 else "period"
    scope_id = next(iter(entity_ids)) if len(entity_ids) == 1 else None
    summary = MemorySummary(
        owner_user_id=scope.owner_user_id,
        scope_type=scope_type,
        scope_id=scope_id,
        period_from=scope.occurred_from,
        period_until=scope.occurred_until,
        summary_text=_summary_text(scope, observations),
        observations=observations,
        evidence_refs=scope.source_refs,
        dependency_hash=dependency_hash,
        derivation_key=derivation_key,
        coverage={"claim_count": len(observations), "source_count": len(scope.source_refs)},
    )
    previous = (
        (
            await session.execute(
                select(MemorySummary).where(
                    MemorySummary.owner_user_id == scope.owner_user_id,
                    MemorySummary.scope_type == scope_type,
                    MemorySummary.scope_id == scope_id,
                    MemorySummary.is_superseded == False,
                )
            )
        )
        .scalars()
        .all()
    )
    session.add(summary)
    await session.flush()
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
    return summary


def _summary_text(scope: DirtyScope, observations: list[dict]) -> str:
    if not observations:
        return f"No reconciled claims currently support the {scope.reason} scope."
    predicates = ", ".join(sorted({str(item["predicate"]) for item in observations})[:8])
    return (
        f"LifeLog reconciled {len(observations)} evidence-backed claim(s) for {scope.reason}. "
        f"Current predicates: {predicates}."
    )
