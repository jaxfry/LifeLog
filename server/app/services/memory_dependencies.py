"""Dependency invalidation for the existing evidence and projection lifecycle.

Edges contain identifiers only. They survive erasure, preventing stale worker
results from silently restoring a projection whose source was withdrawn.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.lifecycle_lock import lock_memory
from app.models.intelligence import MemoryDependency


async def source_owner(session: AsyncSession, kind: str, identifier: uuid.UUID) -> uuid.UUID | None:
    from app.models.captures import Capture
    from app.models.claims import MemoryClaim
    from app.models.evidence import EvidenceDocument, EvidenceSpan
    from app.models.files import ContentChunk, FileAttachment
    from app.models.ingest import Event
    from app.models.intelligence import MemoryReading
    from app.models.kernel import Entity, Relation
    from app.models.sources import SourceConnection

    models = {"capture": Capture, "event": Event, "file_attachment": FileAttachment,
              "artifact_chunk": ContentChunk, "evidence_document": EvidenceDocument, "evidence_span": EvidenceSpan,
              "memory_claim": MemoryClaim, "memory_reading": MemoryReading, "entity": Entity, "relation": Relation,
              "source_connection": SourceConnection}
    model = models.get(kind)
    row = await session.get(model, identifier) if model else None
    if row is None:
        return None
    if kind == "artifact_chunk":
        return await source_owner(session, "file_attachment", row.file_id)
    if kind == "evidence_span":
        return await source_owner(session, "evidence_document", row.document_id)
    return getattr(row, "owner_user_id", None) or getattr(row, "user_id", None)


async def depend(
    session: AsyncSession,
    owner: uuid.UUID | None,
    source_type: str,
    source_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
) -> None:
    if owner is None or (source_type, source_id) == (target_type, target_id):
        return
    existing = await session.scalar(
        select(MemoryDependency.id).where(
            MemoryDependency.owner_user_id == owner,
            MemoryDependency.source_type == source_type,
            MemoryDependency.source_id == source_id,
            MemoryDependency.target_type == target_type,
            MemoryDependency.target_id == target_id,
        )
    )
    if existing is None:
        session.add(
            MemoryDependency(
                owner_user_id=owner,
                source_type=source_type,
                source_id=source_id,
                target_type=target_type,
                target_id=target_id,
            )
        )
        await session.flush()


async def reset_inputs(session: AsyncSession, owner: uuid.UUID | None, kind: str, identifier: uuid.UUID) -> None:
    await session.execute(
        delete(MemoryDependency).where(
            MemoryDependency.owner_user_id == owner,
            MemoryDependency.target_type == kind,
            MemoryDependency.target_id == identifier,
        )
    )


async def invalidate_day(session: AsyncSession, owner: uuid.UUID | None, day: str) -> None:
    from app.models.processing import DailySummary

    if owner is None:
        return
    summaries = (
        (
            await session.execute(
                select(DailySummary.id).where(
                    DailySummary.owner_user_id == owner,
                    DailySummary.logical_date == day,
                )
            )
        )
        .scalars()
        .all()
    )
    if summaries:
        await invalidate(session, owner, {("daily_summary", identifier) for identifier in summaries},
                         include_owner_memory=False)


async def invalidate(
    session: AsyncSession,
    owner: uuid.UUID,
    sources: set[tuple[str, uuid.UUID]],
    *,
    preserve_source_search: bool = False,
    include_owner_memory: bool = True,
) -> set[tuple[str, uuid.UUID]]:
    """Withdraw derived content immediately, preserving original user evidence."""
    from app.models.assistant_context import ConversationTurn
    from app.models.captures import ProcessingJob
    from app.models.claims import MemoryClaim
    from app.models.intelligence import DerivationRun, MemoryReading, MemorySummary
    from app.models.processing import DailySummary, TimelineEntry
    from app.models.retrieval import EmbeddingRecord, SearchDocument

    await lock_memory(session, owner)
    # Refreshing a disposable projection is not a privacy/source withdrawal.
    # Only source/policy changes invalidate every interpretation that searched
    # owner memory; otherwise a day refresh can erase the memories it summarizes.
    if include_owner_memory:
        sources = sources | {("owner_memory", owner)}
    seen = set(sources)
    replay_refs = []
    pending = list(sources)
    while pending:
        kind, identifier = pending.pop()
        edges = (
            (
                await session.execute(
                    select(MemoryDependency).where(
                        MemoryDependency.owner_user_id == owner,
                        MemoryDependency.source_type == kind,
                        MemoryDependency.source_id == identifier,
                    )
                )
            )
            .scalars()
            .all()
        )
        for edge in edges:
            target = (edge.target_type, edge.target_id)
            if target not in seen:
                seen.add(target)
                pending.append(target)
    for kind, identifier in seen:
        docs = list(
            (
                await session.execute(
                    select(SearchDocument.id).where(
                        SearchDocument.owner_user_id == owner,
                        SearchDocument.source_type == kind,
                        SearchDocument.source_id == identifier,
                    )
                )
            ).scalars()
        )
        preserve_original = preserve_source_search and (kind, identifier) in sources and kind in {
            "capture", "event", "file_attachment",
        }
        if docs and not preserve_original:
            await session.execute(delete(EmbeddingRecord).where(EmbeddingRecord.search_document_id.in_(docs)))
            await session.execute(delete(SearchDocument).where(SearchDocument.id.in_(docs)))
        await session.execute(
            update(ProcessingJob)
            .where(ProcessingJob.target_type == kind, ProcessingJob.target_id == identifier)
            .values(output_refs={})
        )
        await session.execute(
            update(ProcessingJob)
            .where(
                ProcessingJob.target_type == kind,
                ProcessingJob.target_id == identifier,
                ProcessingJob.status.in_(["pending", "running"]),
            )
            .values(status="cancelled", completed_at=datetime.now(UTC).replace(tzinfo=None))
        )
        await session.execute(
            update(DerivationRun)
            .where(
                DerivationRun.owner_user_id == owner,
                DerivationRun.target_type == kind,
                DerivationRun.target_id == identifier,
            )
            .values(status="cancelled", output_refs={})
        )
        if kind == "derivation_run":
            run = await session.get(DerivationRun, identifier)
            if run and run.owner_user_id == owner:
                run.status, run.output_refs = "cancelled", {}
                session.add(run)
                if run.processor == "core.incremental_interpretation" and run.target_type == "dirty_scope":
                    from app.models.intelligence import DirtyScope

                    affected = await session.get(DirtyScope, run.target_id)
                    if affected and affected.status != "cancelled":
                        replay_refs.extend(affected.source_refs)
                        affected.status = "cancelled"
                        session.add(affected)
                        await session.execute(update(ProcessingJob).where(
                            ProcessingJob.target_type == "dirty_scope", ProcessingJob.target_id == affected.id,
                            ProcessingJob.stage == "incremental_interpretation",
                        ).values(status="cancelled", output_refs={}))
        elif kind == "dirty_scope":
            from app.models.intelligence import DirtyScope

            scope = await session.get(DirtyScope, identifier)
            if scope and scope.owner_user_id == owner:
                if scope.reason.startswith("incremental:") and scope.status != "resolved":
                    replay_refs.extend(scope.source_refs)
                scope.status = "cancelled"
                session.add(scope)
        # Originals are never removed here. These are disposable interpretations.
        if kind == "evidence_document":
            from app.models.evidence import EvidenceDocument, EvidenceSpan

            row = await session.get(EvidenceDocument, identifier)
            if row and row.owner_user_id == owner and row.parser == "core.document_context":
                row.full_text, row.structure, row.is_superseded = "", {"source_withdrawn": True}, True
                session.add(row)
                await session.execute(update(EvidenceSpan).where(EvidenceSpan.document_id == row.id)
                                      .values(text="", locator={}))
        elif kind == "daily_summary":
            row = await session.get(DailySummary, identifier)
            if row and row.owner_user_id == owner:
                row.summary_text, row.key_activities, row.open_loops = "Source changed; rebuild required.", [], []
                row.inferences, row.mood, row.productivity_score, row.status = [], None, None, "ready"
                session.add(row)
        elif kind == "timeline":
            row = await session.get(TimelineEntry, identifier)
            if row and row.owner_user_id == owner:
                row.activity, row.notes, row.tags, row.inferences = "Source changed", None, [], []
                row.evidence_event_ids = []
                row.category, row.confidence = None, None
                session.add(row)
        elif kind == "memory_summary":
            row = await session.get(MemorySummary, identifier)
            if row and row.owner_user_id == owner:
                row.summary_text, row.observations, row.evidence_refs = "Source withdrawn", [], []
                row.is_superseded = True
                session.add(row)
        elif kind == "memory_reading":
            row = await session.get(MemoryReading, identifier)
            if row and row.owner_user_id == owner:
                row.summary, row.observations, row.is_superseded, row.status = None, [], True, "superseded"
                session.add(row)
        elif kind == "memory_claim":
            row = await session.get(MemoryClaim, identifier)
            if row and row.owner_user_id == owner:
                from app.services.reconciliation import _invalidate_projection_if_unsupported

                await _invalidate_projection_if_unsupported(session, row)
                row.value, row.data = None, {"source_withdrawn": True}
                row.reconciliation_status, row.invalidated_at = "superseded", datetime.now(UTC).replace(tzinfo=None)
                session.add(row)
        elif kind == "entity":
            from app.models.claims import EntityMention, EntityResolutionDecision
            from app.models.kernel import Entity

            row = await session.get(Entity, identifier)
            identity_methods = {"explicit_reference", "explicit_context_reference", "shared_subject_url",
                                "confirmed_subject_reference"}
            if row and row.owner_user_id == owner and (row.data or {}).get("origin") in identity_methods:
                # This identity was derived from the withdrawn reference. Keep
                # independent observations, but retract the shared assignment.
                row.name, row.canonical_key, row.is_superseded = None, None, True
                row.data = {"origin": "explicit_reference", "source_withdrawn": True}
                session.add(row)
                await session.execute(update(MemoryClaim).where(
                    MemoryClaim.owner_user_id == owner, MemoryClaim.subject_entity_id == identifier,
                ).values(subject_entity_id=None))
                await session.execute(update(EntityMention).where(
                    EntityMention.owner_user_id == owner, EntityMention.resolved_entity_id == identifier,
                ).values(resolved_entity_id=None, resolution_status="unresolved"))
                await session.execute(update(EntityResolutionDecision).where(
                    EntityResolutionDecision.candidate_entity_id == identifier,
                    EntityResolutionDecision.method.in_(identity_methods),
                    EntityResolutionDecision.outcome == "accepted",
                ).values(outcome="superseded"))
        elif kind == "review_item":
            from app.models.context import ReviewItem

            row = await session.get(ReviewItem, identifier)
            if row and row.user_id == owner:
                row.title, row.summary, row.payload = "Source withdrawn", None, {}
                row.choices, row.status = [], "dismissed"
                session.add(row)
        elif kind == "work_breakdown_item":
            from app.models.planning import WorkBreakdownItem

            row = await session.get(WorkBreakdownItem, identifier)
            if row and row.owner_user_id == owner:
                row.title, row.status = "Source withdrawn", "cancelled"
                session.add(row)
        elif kind == "commitment":
            from app.models.files import Commitment, Notification

            row = await session.get(Commitment, identifier)
            if row and row.owner_user_id == owner:
                # Withdraw copied interpretations, not independent user records.
                row.data = {**row.data, "action_steps": [], "action_reading_ids": []}
                # A user-confirmed commitment is an independent user record,
                # not a copied interpretation: withdrawing its source photo
                # must not cancel/rename accepted work (delete-photo guard).
                if row.data.get("auto_activated") and not (
                    row.data.get("user_confirmed") or row.data.get("confirmed_via")
                ):
                    row.status = "cancelled"
                    row.title, row.description = "Source withdrawn", None
                    row.due_at = None
                    row.data = {"source_withdrawn": True, "capture_ids": row.data.get("capture_ids", [])}
                    from app.services.commitments import outstanding_notifications

                    await session.execute(update(Notification).where(
                        Notification.commitment_id == row.id, outstanding_notifications(),
                    ).values(status="cancelled"))
                session.add(row)
        elif kind == "conversation_turn" and (kind, identifier) not in sources:
            row = await session.get(ConversationTurn, identifier)
            if row and row.role == "assistant":
                row.content, row.result = "Response withdrawn because its evidence changed.", {}
                row.retracted_at = datetime.now(UTC).replace(tzinfo=None)
                session.add(row)
    await session.flush()
    # Withdrawing one source must not silently abandon unrelated preserved
    # evidence that happened to share its pending batch.
    if replay_refs:
        from app.services.incremental import record_evidence_change

        for ref in replay_refs:
            identifier = uuid.UUID(ref["id"])
            if (ref["type"], identifier) not in seen:
                await record_evidence_change(session, owner=owner, kind=ref["type"], identifier=identifier,
                                             occurred_at=datetime.fromisoformat(ref["occurred_at"]))
    return seen
