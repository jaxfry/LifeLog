"""Forget cascade into derived inferences, open loops and entities.

Row deletion in the source graph (capture erase, commitment forget,
source disconnect-erase) used to leave the derived layer behind:
inferred structures kept their evidence/labels, memberships kept
assigning erased intervals, open loops kept quoting erased text, and
entities whose only lineage vanished stayed as orphan facts. This
cascade runs inside the same transaction as the source forget:

- StructureEvidence / MembershipAssignment rows pointing at erased ids
  are deleted. A structure whose support evidence is now empty is
  forgotten entirely (row, memberships, its structure claim, its user
  constraints, its review/search projections) and tombstoned by
  derivation key so the detector cannot re-propose it from the same
  pattern. A structure with surviving evidence keeps living on that
  evidence with recomputed day count / last-evidence time.
- Open loops: evidence entries quoting erased ids or forgotten text
  are stripped. A loop with no evidence left is scrubbed to a dropped
  tombstone (no title/quote/draft/counterparty label retained) and its
  dedupe key is tombstoned so re-detection cannot resurrect it.
- Entities that were only reachable through erased lineage (forgotten
  structure, erased claim/relation/measurement/mention) and now have
  no relations, measurements, mentions, claims or structures left are
  deleted with their aliases and tombstoned by identity key. Entities
  with any surviving lineage are untouched.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.claims import EntityMention, MemoryClaim
from app.models.context import ReviewItem
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
    UserConstraint,
)
from app.models.intelligence import MemorySummary
from app.models.kernel import Entity, EntityAlias, EntityMerge, Measurement, Relation
from app.models.open_loops import OpenLoop
from app.models.retrieval import EmbeddingRecord, SearchDocument
from app.services.forget_tombstones import record_tombstones


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _mentions_erased(value: Any, erased_strs: set[str], needles: set[str]) -> bool:
    text = json.dumps(value, default=str) if not isinstance(value, str) else value
    if any(erased in text for erased in erased_strs):
        return True
    lowered = text.casefold()
    return any(needle and needle.casefold() in lowered for needle in needles)


async def _delete_search_projections(
    session: AsyncSession, owner_user_id: uuid.UUID, source_ids: set[uuid.UUID]
) -> int:
    if not source_ids:
        return 0
    doc_ids = list((await session.execute(
        select(SearchDocument.id).where(
            SearchDocument.owner_user_id == owner_user_id,
            col(SearchDocument.source_id).in_(list(source_ids)),
        )
    )).scalars())
    if doc_ids:
        await session.execute(delete(EmbeddingRecord).where(
            col(EmbeddingRecord.search_document_id).in_(doc_ids)))
        await session.execute(delete(SearchDocument).where(
            col(SearchDocument.id).in_(doc_ids)))
    return len(doc_ids)


async def _entity_has_lineage(session: AsyncSession, entity_id: uuid.UUID) -> bool:
    checks = [
        select(Relation.id).where(or_(
            Relation.subject_id == entity_id, Relation.object_id == entity_id)),
        select(Measurement.id).where(Measurement.entity_id == entity_id),
        select(EntityMention.id).where(EntityMention.resolved_entity_id == entity_id),
        select(MemoryClaim.id).where(or_(
            MemoryClaim.subject_entity_id == entity_id,
            MemoryClaim.object_entity_id == entity_id)),
        select(InferredStructure.id).where(
            InferredStructure.entity_id == entity_id),
        select(MemorySummary.id).where(
            MemorySummary.scope_type == "entity",
            MemorySummary.scope_id == entity_id),
    ]
    for stmt in checks:
        if (await session.execute(stmt.limit(1))).scalars().first() is not None:
            return True
    return False


async def cascade_forget_derived(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    erased_ids: set[uuid.UUID],
    needles: set[str] | None = None,
    candidate_entity_ids: set[uuid.UUID] | None = None,
) -> dict[str, int]:
    """Cascade a source forget into structures/loops/entities.

    ``erased_ids`` are ids being deleted by the caller (captures, spans,
    events, source records, claims, commitments...). Call before or
    after the caller's own deletes, inside the same transaction; this
    function only reads/writes derived-layer rows.
    """
    needles = {n.strip() for n in (needles or set()) if n and len(n.strip()) >= 4}
    erased_strs = {str(value) for value in erased_ids}
    counts: dict[str, int] = {
        "structure_evidence_deleted": 0,
        "memberships_deleted": 0,
        "structures_forgotten": 0,
        "structures_recomputed": 0,
        "constraints_deleted": 0,
        "open_loops_scrubbed": 0,
        "open_loops_forgotten": 0,
        "entities_deleted": 0,
        "measurements_deleted": 0,
        "relations_deleted": 0,
        "tombstones_recorded": 0,
    }
    entity_candidates: set[uuid.UUID] = set(candidate_entity_ids or set())

    # --- measurements/relations whose only lineage is an erased source --
    # Callers delete some of these by event/file; chunk-sourced relations
    # and any class a caller missed are closed here so an entity whose
    # only support was erased can actually become an orphan below.
    if erased_ids:
        erased_list = list(erased_ids)
        for model, source_attrs, count_key in (
            (Measurement, ("source_event_id", "source_file_id"),
             "measurements_deleted"),
            (Relation,
             ("source_event_id", "source_file_id", "source_chunk_id"),
             "relations_deleted"),
        ):
            condition = or_(*(
                col(getattr(model, attr)).in_(erased_list)
                for attr in source_attrs
            ))
            rows = list((await session.execute(
                select(model).where(
                    model.owner_user_id == owner_user_id, condition)
            )).scalars())
            for row in rows:
                for attr in ("entity_id", "subject_id", "object_id"):
                    value = getattr(row, attr, None)
                    if isinstance(value, uuid.UUID):
                        entity_candidates.add(value)
            if rows:
                result = await session.execute(delete(model).where(
                    model.owner_user_id == owner_user_id, condition))
                counts[count_key] = int(result.rowcount or 0)
        await session.flush()

    # --- memberships pointing at erased intervals -------------------------
    if erased_ids:
        result = await session.execute(delete(MembershipAssignment).where(
            MembershipAssignment.owner_user_id == owner_user_id,
            col(MembershipAssignment.target_id).in_(list(erased_ids)),
        ))
        counts["memberships_deleted"] += int(result.rowcount or 0)

    # --- structures: strip erased evidence, forget or recompute ----------
    affected_structure_ids: set[uuid.UUID] = set()
    if erased_ids:
        rows = list((await session.execute(
            select(StructureEvidence).where(
                col(StructureEvidence.target_id).in_(list(erased_ids)))
        )).scalars())
        # Only this owner's structures (evidence rows carry no owner).
        if rows:
            owned = set((await session.execute(
                select(InferredStructure.id).where(
                    InferredStructure.owner_user_id == owner_user_id,
                    col(InferredStructure.id).in_(
                        list({row.structure_id for row in rows})),
                )
            )).scalars())
            for row in rows:
                if row.structure_id in owned:
                    affected_structure_ids.add(row.structure_id)
                    await session.delete(row)
                    counts["structure_evidence_deleted"] += 1
            await session.flush()

    # Structures whose claim was erased lose their truth-layer anchor too.
    if erased_ids:
        claim_linked = list((await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_user_id,
                col(InferredStructure.claim_id).in_(list(erased_ids)),
            )
        )).scalars())
        for structure in claim_linked:
            structure.claim_id = None
            session.add(structure)
            affected_structure_ids.add(structure.id)
        if claim_linked:
            await session.flush()

    forgotten_structure_ids: set[uuid.UUID] = set()
    for structure_id in affected_structure_ids:
        structure = await session.get(InferredStructure, structure_id)
        if structure is None or structure.owner_user_id != owner_user_id:
            continue
        remaining = list((await session.execute(
            select(StructureEvidence).where(
                StructureEvidence.structure_id == structure_id,
                StructureEvidence.role == "support",
            )
        )).scalars())
        if remaining:
            days = {row.occurred_at.date() for row in remaining}
            structure.evidence_day_count = len(days)
            structure.last_evidence_at = max(row.occurred_at for row in remaining)
            structure.updated_at = _utcnow()
            session.add(structure)
            counts["structures_recomputed"] += 1
            continue
        # No support left: forget the structure itself.
        if structure.entity_id is not None:
            entity_candidates.add(structure.entity_id)
        counts["tombstones_recorded"] += await record_tombstones(
            session, owner_user_id, "structure_derivation",
            [structure.derivation_key])
        if structure.claim_id is not None:
            claim = await session.get(MemoryClaim, structure.claim_id)
            if claim is not None and claim.owner_user_id == owner_user_id:
                counts["tombstones_recorded"] += await record_tombstones(
                    session, owner_user_id, "claim_derivation",
                    [claim.derivation_key])
                await session.delete(claim)
        result = await session.execute(delete(MembershipAssignment).where(
            MembershipAssignment.owner_user_id == owner_user_id,
            MembershipAssignment.structure_id == structure_id,
        ))
        counts["memberships_deleted"] += int(result.rowcount or 0)
        result = await session.execute(delete(UserConstraint).where(
            UserConstraint.owner_user_id == owner_user_id,
            UserConstraint.structure_id == structure_id,
        ))
        counts["constraints_deleted"] += int(result.rowcount or 0)
        await session.execute(delete(StructureEvidence).where(
            StructureEvidence.structure_id == structure_id))
        await session.execute(delete(ReviewItem).where(
            ReviewItem.user_id == owner_user_id,
            ReviewItem.source_id == structure_id,
        ))
        # Structures superseded by this one must not dangle.
        for child in (await session.execute(
            select(InferredStructure).where(
                InferredStructure.superseded_by == structure_id)
        )).scalars():
            child.superseded_by = None
            session.add(child)
        await session.delete(structure)
        forgotten_structure_ids.add(structure_id)
        counts["structures_forgotten"] += 1
    if affected_structure_ids:
        await session.flush()
    counts["search_documents_deleted"] = await _delete_search_projections(
        session, owner_user_id, forgotten_structure_ids)

    # --- open loops: strip erased quotes, tombstone empty loops ----------
    loops = list((await session.execute(
        select(OpenLoop).where(OpenLoop.owner_user_id == owner_user_id)
    )).scalars())
    for loop in loops:
        evidence = list(loop.evidence or [])
        kept = [
            entry for entry in evidence
            if not _mentions_erased(entry, erased_strs, needles)
        ]
        title_hit = _mentions_erased(loop.title, erased_strs, needles)
        draft_hit = bool(loop.draft_text) and _mentions_erased(
            loop.draft_text, erased_strs, needles)
        if len(kept) == len(evidence) and not title_hit and not draft_hit:
            continue
        if kept and not title_hit:
            loop.evidence = kept
            if draft_hit:
                loop.draft_text = None
                loop.draft_state = "discarded"
            loop.updated_at = _utcnow()
            session.add(loop)
            counts["open_loops_scrubbed"] += 1
            continue
        # Nothing quotable remains (or the title itself is the forgotten
        # content): scrub to a content-free dropped tombstone.
        counts["tombstones_recorded"] += await record_tombstones(
            session, owner_user_id, "open_loop_dedupe", [loop.dedupe_key])
        loop.state = "dropped"
        loop.title = "[forgotten]"
        loop.evidence = []
        loop.topic_tokens = []
        loop.counterparty_label = None
        loop.why_now = None
        loop.closure_evidence = {}
        loop.draft_text = None
        loop.draft_state = "discarded"
        loop.data = {}
        loop.resolution_label = "not_a_loop"
        loop.updated_at = _utcnow()
        session.add(loop)
        counts["open_loops_forgotten"] += 1
    await session.flush()

    # --- entities whose only lineage vanished ----------------------------
    for entity_id in entity_candidates:
        entity = await session.get(Entity, entity_id)
        if entity is None or entity.owner_user_id != owner_user_id:
            continue
        if await _entity_has_lineage(session, entity_id):
            continue
        identity = entity.canonical_key or (
            f"{entity.identity_namespace}:{entity.external_identity}"
            if entity.identity_namespace and entity.external_identity else None)
        if identity:
            counts["tombstones_recorded"] += await record_tombstones(
                session, owner_user_id, "entity_identity",
                [f"{entity.entity_type}:{identity}"])
        await session.execute(delete(EntityAlias).where(
            EntityAlias.entity_id == entity_id))
        # Merge snapshots can carry the forgotten entity's name/data.
        await session.execute(delete(EntityMerge).where(or_(
            EntityMerge.survivor_id == entity_id,
            EntityMerge.merged_id == entity_id,
        )))
        await session.execute(delete(ReviewItem).where(
            ReviewItem.user_id == owner_user_id,
            ReviewItem.source_id == entity_id,
        ))
        for other in (await session.execute(
            select(Entity).where(Entity.superseded_by == entity_id)
        )).scalars():
            other.superseded_by = None
            session.add(other)
        await session.delete(entity)
        counts["entities_deleted"] += 1
    await session.flush()
    return counts
