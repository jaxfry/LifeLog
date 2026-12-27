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
    # DX perf: one INSERT ... ON CONFLICT DO NOTHING instead of
    # SELECT-then-INSERT+flush (the SELECT was the single most frequent
    # statement in a harness cell: 4437/7d). The unique constraint
    # uq_memory_dependency makes this exact; the row is visible to later
    # queries in the same transaction just as after the old flush.
    dialect = session.bind.dialect.name if session.bind is not None else ""
    values = {
        "id": uuid.uuid4(),
        "owner_user_id": owner,
        "source_type": source_type,
        "source_id": source_id,
        "target_type": target_type,
        "target_id": target_id,
    }
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as _insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as _insert
    else:
        _insert = None
    if _insert is None:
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
            session.add(MemoryDependency(**values))
            await session.flush()
        return
    await session.execute(
        _insert(MemoryDependency).values(**values).on_conflict_do_nothing(
            index_elements=[
                "owner_user_id", "source_type", "source_id",
                "target_type", "target_id",
            ]
        )
    )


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


async def descendant_targets(
    session: AsyncSession, owner: uuid.UUID, sources: set[tuple[str, uuid.UUID]],
) -> set[tuple[str, uuid.UUID]]:
    """Transitive dependency descendants of ``sources`` (roots included)."""
    seen = set(sources)
    pending = list(sources)
    while pending:
        kind, identifier = pending.pop()
        edges = (
            await session.execute(
                select(MemoryDependency.target_type, MemoryDependency.target_id).where(
                    MemoryDependency.owner_user_id == owner,
                    MemoryDependency.source_type == kind,
                    MemoryDependency.source_id == identifier,
                )
            )
        ).all()
        for target in edges:
            target = (target[0], target[1])
            if target not in seen:
                seen.add(target)
                pending.append(target)
    return seen


# Kinds whose copied policy/link must follow a privacy rescope so area
# views keep working; everything else is governed by lineage checks.
_RESCOPE_POLICY_KINDS = frozenset({
    "capture", "event", "file_attachment", "evidence_document", "evidence_span",
    "memory_reading", "memory_claim", "review_item", "commitment",
})
# Disposable interpretations: withdrawn on rescope (rebuilt under the new
# scope), unlike owner work product (pending/accepted review items,
# commitments, claims, readings), which a privacy change must never lose.
_RESCOPE_DISPOSABLE_KINDS = frozenset({
    "daily_summary", "memory_summary", "timeline", "conversation_turn",
})
_VISIBILITY_RANK = {"global": 0, "selected_areas": 1, "private": 2}


async def rescope_privacy(
    session: AsyncSession,
    owner: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    *,
    visibility: str,
    allowed_area_ids: list[uuid.UUID] | list[str] | None = None,
    sensitivity: str | None = None,
    reason: str | None = None,
) -> dict:
    """Apply a privacy change without withdrawing the owner's own work.

    Tightening (or widening) a capture's scope is not a source withdrawal:
    pending obligations stay pending and owner-visible (re-tagged to an
    allowed area), accepted work stays accepted, and claims/readings keep
    their content. Copied policies and area links on descendants follow
    the new scope, disposable projections are withdrawn for rebuild, and
    a not-yet-read capture is re-queued for interpretation in the new
    scope instead of being silently abandoned with understanding pending
    forever. Returns a report of what was preserved/re-queued.
    """
    from app.models.captures import Capture, ProcessingJob
    from app.models.context import MemoryPolicy, ReviewItem
    from app.models.intelligence import DirtyScope, MemoryReading, MemorySummary
    from app.models.processing import DailySummary, TimelineEntry
    from app.models.retrieval import EmbeddingRecord, SearchDocument
    from app.services.context import link_target, set_policy

    await lock_memory(session, owner)
    allowed = [str(area) for area in (allowed_area_ids or [])]
    roots: set[tuple[str, uuid.UUID]] = {(target_type, target_id)}
    capture: Capture | None = None
    if target_type == "capture":
        capture = await session.get(Capture, target_id)
        if capture is not None and capture.user_id == owner:
            # Direct relations the dependency graph may not fully edge:
            # review items, readings, evidence, claims, commitments.
            from app.models.claims import MemoryClaim
            from app.models.evidence import EvidenceDocument, EvidenceSpan
            from app.models.files import Commitment

            for item_id in (await session.execute(select(ReviewItem.id).where(
                ReviewItem.user_id == owner, ReviewItem.capture_id == target_id,
            ))).scalars():
                roots.add(("review_item", item_id))
            for reading_id in (await session.execute(select(MemoryReading.id).where(
                MemoryReading.owner_user_id == owner, MemoryReading.capture_id == target_id,
            ))).scalars():
                roots.add(("memory_reading", reading_id))
            document_ids = list((await session.execute(select(EvidenceDocument.id).where(
                EvidenceDocument.owner_user_id == owner,
                EvidenceDocument.capture_id == target_id,
            ))).scalars())
            roots.update(("evidence_document", doc_id) for doc_id in document_ids)
            if document_ids:
                for span_id in (await session.execute(select(EvidenceSpan.id).where(
                    EvidenceSpan.document_id.in_(document_ids),
                ))).scalars():
                    roots.add(("evidence_span", span_id))
            for claim_id in (await session.execute(select(MemoryClaim.id).where(
                MemoryClaim.owner_user_id == owner,
                MemoryClaim.data["capture_id"].as_string() == str(target_id),
            ))).scalars():
                roots.add(("memory_claim", claim_id))
            for record in (await session.execute(select(Commitment).where(
                Commitment.owner_user_id == owner,
            ))).scalars():
                if str(target_id) in ((record.data or {}).get("capture_ids") or []):
                    roots.add(("commitment", record.id))
    targets = await descendant_targets(session, owner, roots)

    prior = (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == owner, MemoryPolicy.target_type == target_type,
        MemoryPolicy.target_id == target_id,
    ))).scalars().first()
    prior_visibility = prior.visibility if prior else "global"
    prior_allowed = {str(area) for area in (prior.allowed_area_ids or [])} if prior else set()
    tightening = (
        _VISIBILITY_RANK.get(visibility, 0) > _VISIBILITY_RANK.get(prior_visibility, 0)
        or (visibility == prior_visibility == "selected_areas"
            and not set(allowed) >= prior_allowed)
    )

    # Withdraw disposable projections + their search docs; keep the rest.
    disposable = {(kind, identifier) for kind, identifier in targets
                  if kind in _RESCOPE_DISPOSABLE_KINDS
                  and (kind, identifier) != (target_type, target_id)}
    for kind, identifier in disposable:
        docs = list((await session.execute(select(SearchDocument.id).where(
            SearchDocument.owner_user_id == owner,
            SearchDocument.source_type == kind,
            SearchDocument.source_id == identifier,
        ))).scalars())
        if docs:
            await session.execute(delete(EmbeddingRecord).where(
                EmbeddingRecord.search_document_id.in_(docs)))
            await session.execute(delete(SearchDocument).where(
                SearchDocument.id.in_(docs)))
        if kind == "daily_summary":
            row = await session.get(DailySummary, identifier)
            if row and row.owner_user_id == owner:
                row.summary_text, row.key_activities, row.open_loops = (
                    "Source changed; rebuild required.", [], [])
                row.inferences, row.mood, row.productivity_score = [], None, None
                row.status = "ready"
                session.add(row)
        elif kind == "memory_summary":
            row = await session.get(MemorySummary, identifier)
            if row and row.owner_user_id == owner:
                row.summary_text, row.observations, row.evidence_refs = (
                    "Source withdrawn", [], [])
                row.is_superseded = True
                session.add(row)
        elif kind == "timeline":
            row = await session.get(TimelineEntry, identifier)
            if row and row.owner_user_id == owner:
                row.activity, row.notes, row.tags, row.inferences = (
                    "Source changed", None, [], [])
                row.evidence_event_ids = []
                row.category, row.confidence = None, None
                session.add(row)
        elif kind == "conversation_turn":
            from app.models.assistant_context import ConversationTurn

            row = await session.get(ConversationTurn, identifier)
            if row and row.role == "assistant":
                row.content, row.result = (
                    "Response withdrawn because its evidence changed.", {})
                row.retracted_at = datetime.now(UTC).replace(tzinfo=None)
                session.add(row)

    # Cancel stale-scope interpretation scopes; remember what to re-read.
    # Running scopes count: a rescope that lands while the reader model is
    # in flight must cancel the scope itself, not only its job. Cancelling
    # only the job left the scope "running" forever, and the requeue below
    # then deduped onto that dead scope (record_evidence_change returns the
    # prior non-cancelled scope), so the obligation was silently lost and
    # reading stayed pending with no worker pass able to recover it.
    replay_refs: list[dict] = []
    scope_ids = [identifier for kind, identifier in targets if kind == "dirty_scope"]
    pending_scopes = list((await session.execute(select(DirtyScope).where(
        DirtyScope.owner_user_id == owner,
        DirtyScope.status.in_(["pending", "queued", "running"]),
    ))).scalars()) if target_type == "capture" else []
    if scope_ids:
        # Descendant scopes of a non-capture rescope target are stale too,
        # including one already running.
        known = {scope.id for scope in pending_scopes}
        pending_scopes.extend(
            scope for scope in (await session.execute(select(DirtyScope).where(
                DirtyScope.owner_user_id == owner,
                DirtyScope.id.in_(scope_ids),
                DirtyScope.status.in_(["pending", "queued", "running"]),
            ))).scalars() if scope.id not in known
        )
    root_ref_ids = {str(identifier) for _kind, identifier in roots}
    cancelled_scope_ids: list[uuid.UUID] = []
    for scope in pending_scopes:
        refs = scope.source_refs or []
        if scope.id in scope_ids or any(
                str(ref.get("id")) in root_ref_ids for ref in refs if isinstance(ref, dict)):
            if scope.reason.startswith("incremental:"):
                replay_refs.extend(ref for ref in refs if isinstance(ref, dict))
            scope.status = "cancelled"
            session.add(scope)
            cancelled_scope_ids.append(scope.id)
    scope_ids = list(dict.fromkeys([*scope_ids, *cancelled_scope_ids]))
    if scope_ids:
        await session.execute(
            update(ProcessingJob).where(
                ProcessingJob.target_type == "dirty_scope",
                ProcessingJob.target_id.in_(scope_ids),
                ProcessingJob.status.in_(["pending", "running"]),
            ).values(status="cancelled",
                     completed_at=datetime.now(UTC).replace(tzinfo=None)))

    # Policies + links follow the new scope; review items stay decided as
    # they were, pending ones re-tagged into an allowed area.
    preserved_pending = 0
    for kind, identifier in sorted(targets, key=lambda item: (item[0], str(item[1]))):
        if kind not in _RESCOPE_POLICY_KINDS:
            continue
        # Spans need their own policy/link too: the reader gates each span
        # with target_visible(area), and a span created before the capture
        # was area-linked would otherwise reject as source_unavailable.
        await set_policy(
            session, owner, kind, identifier, visibility=visibility,
            allowed_area_ids=allowed,
            sensitivity=sensitivity if (kind, identifier) == (target_type, target_id) else None,
            reason=reason if (kind, identifier) == (target_type, target_id) else None,
        )
        if visibility == "selected_areas":
            for area in allowed:
                await link_target(session, uuid.UUID(area), kind, identifier,
                                  source="privacy_scope")
        if kind == "review_item":
            item = await session.get(ReviewItem, identifier)
            if item is not None and item.user_id == owner:
                if visibility == "selected_areas" and allowed and (
                        item.life_area_id is None
                        or str(item.life_area_id) not in allowed):
                    item.life_area_id = uuid.UUID(allowed[0])
                item.payload = {**(item.payload or {}), "privacy_scope": {
                    "visibility": visibility, "allowed_area_ids": allowed}}
                item.updated_at = datetime.now(UTC).replace(tzinfo=None)
                session.add(item)
                if item.status == "pending":
                    preserved_pending += 1
    await session.flush()

    # Re-queue interpretation in the new scope when work was pending or
    # the capture was never read; private captures are never processed.
    requeued = 0
    if capture is not None and visibility == "private":
        # Preservation only: say so in the stored reading state instead of
        # leaving a cancelled job's "pending" behind forever. A completed
        # reading (obligations already surfaced) is preserved as-is.
        reading_state = (capture.classification or {}).get("reading") or {}
        if reading_state.get("status") in {None, "pending", "running", "deferred"}:
            capture.classification = {
                **(capture.classification or {}),
                "reading": {"status": "disabled", "reason": "private"},
                "actions": {"status": "disabled"},
            }
            session.add(capture)
    if capture is not None and visibility != "private":
        from app.services.context import capture_processable
        from app.services.incremental import record_evidence_change

        if capture_processable(capture):
            seen_refs: set[tuple[str, str]] = set()
            refs = []
            for ref in replay_refs:
                key = (str(ref.get("type")), str(ref.get("id")))
                if key not in seen_refs and key[0] in {
                        "capture", "evidence_document", "evidence_span", "event"}:
                    seen_refs.add(key)
                    refs.append(ref)
            if not refs:
                has_reading = await session.scalar(select(MemoryReading.id).where(
                    MemoryReading.owner_user_id == owner,
                    MemoryReading.capture_id == capture.id,
                    MemoryReading.is_superseded == False,
                ).limit(1))
                if has_reading is None and (capture.text_content or any(
                        kind == "evidence_document" for kind, _id in roots)):
                    refs = [{"type": "capture", "id": str(capture.id),
                             "occurred_at": capture.captured_at.isoformat()}]
            own_ref_ids = {str(capture.id)} | {
                str(identifier) for kind, identifier in roots
                if kind in {"evidence_document", "evidence_span"}}
            for ref in refs:
                scope = await record_evidence_change(
                    session, owner=owner, kind=ref["type"],
                    identifier=uuid.UUID(ref["id"]),
                    occurred_at=datetime.fromisoformat(ref["occurred_at"]),
                    immediate=True, requeue=True,
                )
                if scope is not None and scope.status in {"pending", "queued"}:
                    requeued += 1
                    if str(ref.get("id")) in own_ref_ids:
                        capture.classification = {
                            **(capture.classification or {}),
                            "reading": {"status": "pending", "scope_id": str(scope.id)},
                            "actions": {"status": "waiting_for_understanding"},
                        }
                        session.add(capture)
    if capture is not None and tightening:
        # A DayStory built from the wider scope must rebuild, not leak.
        from app.services.summarizer import _capture_logical_date

        await invalidate_day(session, owner, _capture_logical_date(capture))
    await session.flush()
    return {
        "visibility": visibility,
        "allowed_area_ids": allowed,
        "tightening": tightening,
        "pending_review_items_preserved": preserved_pending,
        "disposable_projections_withdrawn": len(disposable),
        "interpretation_requeued": requeued,
    }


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
