"""Disconnect & erase a source connection (connectors-design.md section 2).

Pause keeps data; disconnect-and-erase is the other, distinct action:
secrets, checkpoints, source records, raw logs, events and captures
whose sole provenance is this connection are deleted, derivations
(claims, structures, memberships, open-loop quotes, relations,
measurements, search projections, orphan entities) cascade, and
multi-source facts survive on their remaining evidence. Derived
commitments whose only evidence vanished are never silently kept or
dropped: they are detached and routed to the Inbox as a keep/drop
decision. A post-erase verification recounts every reachable class
and the receipt reports counts per class plus the verification result.

Upstream token revocation is adapter-specific and no adapter exposes
it yet, so the receipt says so plainly and tells the user what to
revoke provider-side. Backups/exports already taken are out of scope
and the receipt says that too. No fake promises.
"""

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.captures import Capture
from app.models.claims import ClaimEvidence, FactEvidence, MemoryClaim
from app.models.context import ContextLink, MemoryPolicy, ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, CommitmentProgress
from app.models.ingest import Event, RawLog
from app.models.intelligence import DirtyScope, MemoryDependency, MemoryReading
from app.models.kernel import Measurement, Relation
from app.models.processing import Session as LifeSession
from app.models.processing import TimelineEntry
from app.models.retrieval import EmbeddingRecord, SearchDocument
from app.models.school import AcademicSourceLink, AcademicSubmission, AcademicSubmissionState
from app.models.sources import (
    SourceCheckpoint,
    SourceConnection,
    SourceRecord,
    SourceSecret,
)
from app.services.audit import record_audit
from app.services.forget_cascade import cascade_forget_derived
from app.services.forget_tombstones import record_tombstones
from app.services.source_secrets import erase_source_secrets, scrub_sensitive_config


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for item in value.values() for s in _strings(item)]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return []


async def _count(session: AsyncSession, stmt: Any) -> int:
    return len(list((await session.execute(stmt)).scalars()))


async def disconnect_and_erase_source(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    connection: SourceConnection,
) -> tuple[dict[str, Any], list[Path]]:
    """Erase everything reachable from ``connection``. Caller commits.

    Returns (receipt, stored_file_paths) -- paths are capture originals
    the caller must clean up after commit (durable outbox pattern).
    """
    if connection.user_id != owner_user_id:
        raise ValueError("Source connection not found")
    counts: dict[str, int] = {}
    stored_paths: list[Path] = []

    records = list((await session.execute(
        select(SourceRecord).where(SourceRecord.connection_id == connection.id)
    )).scalars())
    record_ids = {row.id for row in records}
    raw_logs = list((await session.execute(
        select(RawLog).where(RawLog.source_connection_id == connection.id)
    )).scalars())
    raw_ids = {row.id for row in raw_logs}
    events = list((await session.execute(
        select(Event).where(col(Event.source_log_id).in_(list(raw_ids)))
    )).scalars()) if raw_ids else []
    event_ids = {row.id for row in events}
    captures = list((await session.execute(
        select(Capture).where(
            Capture.user_id == owner_user_id,
            Capture.source_connection_id == connection.id,
        )
    )).scalars())
    capture_ids = {row.id for row in captures}
    session_ids = {row.session_id for row in events if row.session_id}

    # Tombstone the source records (scoped to this connection, so a
    # deliberate reconnect as a new connection can re-import) and stop
    # polling before anything else.
    counts["tombstones_recorded"] = await record_tombstones(
        session, owner_user_id, "source_record",
        [f"{connection.id}:{row.external_key}" for row in records])
    connection.is_active = False
    connection.status = "disconnected"
    connection.config = scrub_sensitive_config(connection.config or {})
    connection.updated_at = _utcnow()
    session.add(connection)
    await session.flush()

    counts["secrets_deleted"] = await erase_source_secrets(session, connection.id)
    result = await session.execute(delete(SourceCheckpoint).where(
        SourceCheckpoint.connection_id == connection.id))
    counts["checkpoints_deleted"] = int(result.rowcount or 0)

    # Commitments sourced only from this connection's captures: snapshot
    # before capture erase detaches them, so each gets a keep/drop Inbox
    # decision instead of being silently kept.
    sole_commitments: list[Commitment] = []
    if capture_ids:
        for commitment in (await session.execute(
            select(Commitment).where(Commitment.owner_user_id == owner_user_id)
        )).scalars():
            refs = {str(v) for v in (commitment.data or {}).get("capture_ids", [])}
            if refs and refs <= {str(v) for v in capture_ids}:
                sole_commitments.append(commitment)

    # Captures go through the full capture-erase path (originals,
    # evidence, claims, conversation scrub, derived cascade).
    from app.services.capture_privacy import erase_capture

    counts["captures_deleted"] = 0
    for capture in captures:
        paths, _report = await erase_capture(
            session, capture=capture, owner_user_id=owner_user_id)
        stored_paths.extend(paths)
        counts["captures_deleted"] += 1

    # Derived copies quoting this source's content (chat answers,
    # summaries, notifications...) must not outlive the erase. Capture
    # erase scrubbed capture text; event/raw-only sources (email,
    # calendar) had no such pass -- close that here with needles from
    # the erased events/raw payloads themselves.
    from app.services.conversation_scrub import (
        distinctive_needles,
        scrub_derived_copies,
    )

    needle_texts: list[str] = []
    for event in events:
        needle_texts.extend(_strings(event.data or {}))
    for raw in raw_logs:
        needle_texts.extend(_strings(raw.payload or {}))
    needles = distinctive_needles(needle_texts) | {
        str(value) for value in (event_ids | raw_ids | record_ids)
    }
    scrub_counts = await scrub_derived_copies(
        session, owner_user_id, needles=needles,
        invalidate_claims=False)
    counts.update({f"scrub_{k}": v for k, v in scrub_counts.items() if v})
    from app.services.cache import invalidate_cache

    await invalidate_cache()


    keep_drop_items = 0
    for commitment in sole_commitments:
        still = await session.get(Commitment, commitment.id)
        if still is None:
            continue  # unaccepted sole-source work was deleted, reported below
        existing = (await session.execute(
            select(ReviewItem.id).where(
                ReviewItem.user_id == owner_user_id,
                ReviewItem.source_type == "commitment",
                ReviewItem.source_id == still.id,
            ).limit(1)
        )).scalars().first()
        if existing is not None:
            continue
        session.add(ReviewItem(
            user_id=owner_user_id, kind="source_erased_commitment",
            source_type="commitment", source_id=still.id,
            title=f"Keep or drop: {still.title}"[:500],
            summary=(
                "This commitment came only from a source you disconnected "
                "and erased. Keep it as your own record, or drop it."),
            payload={"commitment_id": str(still.id),
                     "erased_connection_id": str(connection.id)},
            choices=[
                {"id": "keep", "label": "Keep commitment"},
                {"id": "drop", "label": "Drop commitment"},
            ],
            consequential=True,
        ))
        keep_drop_items += 1
    counts["commitment_keep_drop_items"] = keep_drop_items
    await session.flush()

    # Evidence documents derived from erased events: per-event reader
    # spans and flood digests (member ids in structure). These carry the
    # event text / digest identity keys, so erase must delete them too --
    # and claims grounded in their spans are sole-evidence claims below.
    erased_event_strs = {str(event_id) for event_id in event_ids}
    evidence_documents = [
        document for document in (await session.execute(select(EvidenceDocument).where(
            EvidenceDocument.owner_user_id == owner_user_id))).scalars()
        if document.source_event_id in event_ids
        or (document.parser == "connector_flood_digest"
            and erased_event_strs & set(
                (document.structure or {}).get("member_event_ids") or []))
    ] if event_ids else []
    evidence_document_ids = {document.id for document in evidence_documents}
    evidence_span_ids = set((await session.execute(
        select(EvidenceSpan.id).where(
            col(EvidenceSpan.document_id).in_(list(evidence_document_ids)))
    )).scalars()) if evidence_document_ids else set()

    # Claims: sole-evidence claims die (tombstoned); multi-source claims
    # survive on remaining evidence with erased evidence rows removed.
    erased_evidence_ids = event_ids | record_ids
    claim_ids: set[uuid.UUID] = set()
    if erased_evidence_ids or evidence_span_ids:
        claim_ids = set((await session.execute(
            select(ClaimEvidence.claim_id).where(or_(
                col(ClaimEvidence.event_id).in_(list(erased_evidence_ids)),
                col(ClaimEvidence.source_record_id).in_(list(erased_evidence_ids)),
                col(ClaimEvidence.span_id).in_(list(evidence_span_ids)),
            ))
        )).scalars())
    candidate_entity_ids: set[uuid.UUID] = set()
    counts["claims_deleted"] = 0
    counts["claims_surviving_on_remaining_evidence"] = 0
    for claim_id in claim_ids:
        claim = await session.get(MemoryClaim, claim_id)
        if claim is None or claim.owner_user_id != owner_user_id:
            continue
        evidence_rows = list((await session.execute(
            select(ClaimEvidence).where(ClaimEvidence.claim_id == claim_id)
        )).scalars())
        remaining = [
            row for row in evidence_rows
            if row.event_id not in erased_evidence_ids
            and row.source_record_id not in erased_evidence_ids
            and row.span_id not in evidence_span_ids
        ]
        for entity_id in (claim.subject_entity_id, claim.object_entity_id):
            if entity_id is not None:
                candidate_entity_ids.add(entity_id)
        if remaining:
            for row in evidence_rows:
                if row not in remaining:
                    await session.delete(row)
            counts["claims_surviving_on_remaining_evidence"] += 1
            continue
        counts["tombstones_recorded"] += await record_tombstones(
            session, owner_user_id, "claim_derivation", [claim.derivation_key])
        await session.execute(delete(FactEvidence).where(
            FactEvidence.claim_id == claim_id))
        await session.execute(delete(ClaimEvidence).where(
            ClaimEvidence.claim_id == claim_id))
        await session.delete(claim)
        counts["claims_deleted"] += 1
    await session.flush()

    # Relations / measurements derived from erased events.
    if event_ids:
        for model in (Relation, Measurement):
            rows = list((await session.execute(
                select(model).where(col(model.source_event_id).in_(list(event_ids)))
            )).scalars())
            for row in rows:
                for attr in ("subject_id", "object_id", "entity_id"):
                    value = getattr(row, attr, None)
                    if isinstance(value, uuid.UUID):
                        candidate_entity_ids.add(value)
            result = await session.execute(delete(model).where(
                col(model.source_event_id).in_(list(event_ids))))
            counts[f"{model.__tablename__}_deleted"] = int(result.rowcount or 0)

    # Academic links/submissions pointing at erased records (FK order:
    # links and submission states before the records themselves).
    if record_ids:
        result = await session.execute(delete(AcademicSourceLink).where(
            col(AcademicSourceLink.source_record_id).in_(list(record_ids))))
        counts["academic_source_links_deleted"] = int(result.rowcount or 0)
        result = await session.execute(delete(AcademicSubmissionState).where(
            col(AcademicSubmissionState.source_record_id).in_(list(record_ids))))
        counts["academic_submission_states_deleted"] = int(result.rowcount or 0)
        for submission in (await session.execute(
            select(AcademicSubmission).where(
                col(AcademicSubmission.source_record_id).in_(list(record_ids)))
        )).scalars():
            submission.source_record_id = None
            session.add(submission)
        await session.flush()

    # Derived cascade: structures/memberships/open-loop quotes/entities.
    erased_ids = (record_ids | raw_ids | event_ids | capture_ids | claim_ids
                  | evidence_document_ids | evidence_span_ids)
    cascade_counts = await cascade_forget_derived(
        session, owner_user_id, erased_ids=erased_ids,
        candidate_entity_ids=candidate_entity_ids)
    counts.update({f"derived_{k}": v for k, v in cascade_counts.items()})

    # Search projections + context/policy/dependency edges.
    if erased_ids:
        doc_ids = list((await session.execute(
            select(SearchDocument.id).where(
                SearchDocument.owner_user_id == owner_user_id,
                col(SearchDocument.source_id).in_(list(erased_ids)),
            )
        )).scalars())
        if doc_ids:
            await session.execute(delete(EmbeddingRecord).where(
                col(EmbeddingRecord.search_document_id).in_(doc_ids)))
            await session.execute(delete(SearchDocument).where(
                col(SearchDocument.id).in_(doc_ids)))
        counts["search_documents_deleted"] = len(doc_ids)
        await session.execute(delete(ContextLink).where(
            col(ContextLink.target_id).in_(list(erased_ids))))
        await session.execute(delete(MemoryPolicy).where(
            MemoryPolicy.user_id == owner_user_id,
            col(MemoryPolicy.target_id).in_(list(erased_ids))))
        await session.execute(delete(MemoryDependency).where(
            MemoryDependency.owner_user_id == owner_user_id,
            or_(col(MemoryDependency.source_id).in_(list(erased_ids)),
                col(MemoryDependency.target_id).in_(list(erased_ids)))))
        needles = {str(value) for value in erased_ids}
        scope_ids = [
            row.id for row in (await session.execute(
                select(DirtyScope).where(
                    DirtyScope.owner_user_id == owner_user_id))).scalars()
            if any(n in json.dumps(row.source_refs) for n in needles)
        ]
        if scope_ids:
            await session.execute(delete(DirtyScope).where(
                col(DirtyScope.id).in_(scope_ids)))

    # Reader evidence documents/spans (incl. flood digests) before the
    # events they point at; readings/progress grounded only there go too.
    counts["evidence_documents_deleted"] = 0
    if evidence_span_ids:
        await session.execute(delete(ClaimEvidence).where(
            col(ClaimEvidence.span_id).in_(list(evidence_span_ids))))
        await session.execute(delete(CommitmentProgress).where(
            col(CommitmentProgress.evidence_span_id).in_(list(evidence_span_ids))))
        reading_ids = list((await session.execute(select(MemoryReading.id).where(or_(
            col(MemoryReading.evidence_span_id).in_(list(evidence_span_ids)),
            col(MemoryReading.evidence_document_id).in_(list(evidence_document_ids)),
        )))).scalars())
        if reading_ids:
            from sqlalchemy import update as sa_update

            await session.execute(sa_update(MemoryReading).where(
                col(MemoryReading.superseded_by).in_(reading_ids),
            ).values(superseded_by=None))
            result = await session.execute(delete(MemoryReading).where(
                col(MemoryReading.id).in_(reading_ids)))
            counts["memory_readings_deleted"] = int(result.rowcount or 0)
        result = await session.execute(delete(EvidenceSpan).where(
            col(EvidenceSpan.id).in_(list(evidence_span_ids))))
        counts["evidence_spans_deleted"] = int(result.rowcount or 0)
    if evidence_document_ids:
        result = await session.execute(delete(EvidenceDocument).where(
            col(EvidenceDocument.id).in_(list(evidence_document_ids))))
        counts["evidence_documents_deleted"] = int(result.rowcount or 0)
    await session.flush()

    # Events, then sessions left empty, then raw logs, then records.
    if event_ids:
        result = await session.execute(delete(Event).where(
            col(Event.id).in_(list(event_ids))))
        counts["events_deleted"] = int(result.rowcount or 0)
    counts["sessions_deleted"] = 0
    for life_session_id in session_ids:
        remaining_events = await _count(session, select(Event.id).where(
            Event.session_id == life_session_id))
        if remaining_events == 0:
            await session.execute(delete(TimelineEntry).where(
                TimelineEntry.session_id == life_session_id))
            result = await session.execute(delete(LifeSession).where(
                LifeSession.id == life_session_id))
            counts["sessions_deleted"] += int(result.rowcount or 0)
    if raw_ids:
        result = await session.execute(delete(RawLog).where(
            col(RawLog.id).in_(list(raw_ids))))
        counts["raw_logs_deleted"] = int(result.rowcount or 0)
    if record_ids:
        result = await session.execute(delete(SourceRecord).where(
            col(SourceRecord.id).in_(list(record_ids))))
        counts["source_records_deleted"] = int(result.rowcount or 0)
    await session.flush()

    # Verification: zero rows reachable from the connection, per class.
    remaining = {
        "secrets": await _count(session, select(SourceSecret.id).where(
            SourceSecret.connection_id == connection.id)),
        "checkpoints": await _count(session, select(SourceCheckpoint.id).where(
            SourceCheckpoint.connection_id == connection.id)),
        "source_records": await _count(session, select(SourceRecord.id).where(
            SourceRecord.connection_id == connection.id)),
        "raw_logs": await _count(session, select(RawLog.id).where(
            RawLog.source_connection_id == connection.id)),
        "captures": await _count(session, select(Capture.id).where(
            Capture.source_connection_id == connection.id)),
        "events": await _count(session, select(Event.id).where(
            col(Event.id).in_(list(event_ids)))) if event_ids else 0,
        "claims_by_evidence": await _count(
            session, select(ClaimEvidence.id).where(or_(
                col(ClaimEvidence.event_id).in_(list(erased_evidence_ids)),
                col(ClaimEvidence.source_record_id).in_(
                    list(erased_evidence_ids)),
            ))) if erased_evidence_ids else 0,
        "search_documents": await _count(
            session, select(SearchDocument.id).where(
                SearchDocument.owner_user_id == owner_user_id,
                col(SearchDocument.source_id).in_(list(erased_ids)),
            )) if erased_ids else 0,
        "evidence_documents": await _count(
            session, select(EvidenceDocument.id).where(
                col(EvidenceDocument.id).in_(list(evidence_document_ids)),
            )) if evidence_document_ids else 0,
    }
    verified = all(value == 0 for value in remaining.values())

    receipt: dict[str, Any] = {
        "connection_id": str(connection.id),
        "extension_id": connection.extension_id,
        "status": "disconnected",
        "erased": True,
        "verified": verified,
        "remaining": remaining,
        "counts": counts,
        "upstream_revocation": (
            "not_supported_by_adapter: revoke this connection's token "
            "provider-side; stored secrets here are deleted"),
        "backups_note": (
            "Exports/backups already taken are not changed by this erase"),
        "residue_disclosure": [
            "provider_side_copies: content already sent to an "
            "LLM/embedding provider, and the upstream source itself, "
            "are governed by those providers' retention",
            "paraphrases_without_lineage: a paraphrase with no lineage "
            "edge and no distinctive token cannot be proven absent",
            "content_hashes_retained: tombstone hashes are kept so "
            "erased records cannot silently resurrect on re-poll",
        ],
        "erased_at": _utcnow().isoformat(),
    }
    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="source_disconnected_erased",
        target_type="source_connection", target_id=connection.id,
        detail={"counts": counts, "verified": verified},
    )
    return receipt, stored_paths
