"""Project shared interpretation jobs onto their captures without copying jobs.

Preservation and indexing can succeed while understanding fails. Read the
durable scope/job ledger rather than trusting a cached classification flag.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.captures import Capture, ProcessingJob
from app.models.context import ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.intelligence import DirtyScope, MemoryDependency


async def pending_obligations(session: AsyncSession, captures: list[Capture]) -> set[uuid.UUID]:
    """Show outstanding source decisions even after extraction and interpretation finish."""
    owners = {capture.id: capture.user_id for capture in captures}
    if not owners:
        return set()
    pending = await session.execute(select(ReviewItem.capture_id, ReviewItem.user_id).where(
        ReviewItem.capture_id.in_(owners), ReviewItem.kind == "source_obligation", ReviewItem.status == "pending",
    ))
    return {capture_id for capture_id, owner in pending if owner == owners.get(capture_id)}


async def interpretation_progress(
    session: AsyncSession, captures: list[Capture],
) -> dict[uuid.UUID, dict[str, str]]:
    if not captures:
        return {}
    owners = {capture.id: capture.user_id for capture in captures}
    sources = {("capture", capture.id): capture.id for capture in captures}
    documents = (await session.execute(select(EvidenceDocument).where(
        EvidenceDocument.capture_id.in_(owners), EvidenceDocument.is_superseded == False,
    ))).scalars().all()
    for document in documents:
        if document.owner_user_id == owners[document.capture_id]:
            sources["evidence_document", document.id] = document.capture_id
    spans = (await session.execute(select(EvidenceSpan).where(
        EvidenceSpan.document_id.in_([doc.id for doc in documents]),
    ))).scalars().all()
    for span in spans:
        capture_id = sources.get(("evidence_document", span.document_id))
        if capture_id:
            sources["evidence_span", span.id] = capture_id
    rows = (await session.execute(select(MemoryDependency, DirtyScope, ProcessingJob)
        .join(DirtyScope, DirtyScope.id == MemoryDependency.target_id)
        .outerjoin(ProcessingJob, (ProcessingJob.target_id == DirtyScope.id)
                   & (ProcessingJob.target_type == "dirty_scope")
                   & (ProcessingJob.stage == "incremental_interpretation"))
        .where(MemoryDependency.target_type == "dirty_scope",
               MemoryDependency.source_id.in_([key[1] for key in sources]),
               DirtyScope.reason.startswith("incremental:"), DirtyScope.status != "cancelled")
        .order_by(DirtyScope.created_at, ProcessingJob.created_at))).all()
    latest = {}
    for edge, scope, job in rows:
        key = (edge.source_type, edge.source_id)
        capture_id = sources.get(key)
        if capture_id is None or scope.owner_user_id != owners[capture_id]:
            continue
        if job is None:
            state = "pending"
        elif job.status == "failed":
            state = "failed"
        elif job.output_refs.get("coverage") == "deferred":
            state = "deferred"
        elif job.status == "completed":
            state = "completed" if job.output_refs.get("coverage") in {"processed", "mechanical_only"} else "incomplete"
        else:
            state = job.status
        billing = state == "failed" and job.output_refs.get("reason") == "provider_billing"
        latest[key] = (capture_id, state, billing)
    result = {}
    for capture in captures:
        states = {state for capture_id, state, _ in latest.values() if capture_id == capture.id}
        for state in ("failed", "running", "pending", "deferred", "incomplete", "cancelled", "completed"):
            if state in states:
                result[capture.id] = {"status": state}
                if state == "failed" and any(cid == capture.id and billing for cid, _, billing in latest.values()):
                    result[capture.id]["reason"] = "provider_billing"
                break
    return result
