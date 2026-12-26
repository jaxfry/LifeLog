"""Day-bounded accounting and evidence coverage; never infer semantic completeness."""

import uuid
from collections import Counter
from datetime import datetime
from typing import Any

from sqlalchemy import or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.captures import Capture, ProcessingJob
from app.models.evidence import EvidenceDocument
from app.models.ingest import Event, RawLog
from app.models.intelligence import DirtyScope
from app.services.context import lineage_permits_many, target_visible, visible_targets


async def day_report(session: AsyncSession, owner: uuid.UUID, start: datetime, end: datetime) -> dict[str, Any]:
    """Costs use request time; coverage uses evidence occurrence time, including late delivery."""
    usage = list(
        (
            await session.execute(
                select(AIUsage)
                .where(
                    AIUsage.owner_user_id == owner,
                    AIUsage.created_at >= start,
                    AIUsage.created_at < end,
                )
                .order_by(AIUsage.created_at)
            )
        ).scalars()
    )
    sources: dict[tuple[str, str], str] = {}
    for kind, model, owner_column, time_column in (
        ("event", Event, Event.owner_user_id, Event.start_time),
        ("capture", Capture, Capture.user_id, Capture.captured_at),
    ):
        rows = (
            (await session.execute(select(model).where(owner_column == owner, time_column >= start, time_column < end)))
            .scalars()
            .all()
        )
        # Bulk verdicts: per-row lineage walks are O(history) each.
        visible = await visible_targets(
            session, user_id=owner,
            targets=[(kind, row.id) for row in rows], area_ids=None,
        )
        processing_ok = await lineage_permits_many(
            session, owner, [(kind, row.id) for row in rows],
            areas=[None], processing=True,
        )
        for row in rows:
            if getattr(row, "is_superseded", False) or (kind, row.id) not in visible:
                continue
            if kind == "capture" and row.context_hints.get("source_event_id"):
                continue  # Note capture is the same evidence as its source event.
            state = (
                "unprocessed"
                if processing_ok.get((kind, row.id), False)
                else "processing_excluded"
            )
            if kind == "capture" and state == "unprocessed":
                state = {"failed": "failed", "partially_ready": "incomplete", "processing": "processing"}.get(
                    row.status, state
                )
            sources[kind, str(row.id)] = state
    documents = (
        (
            await session.execute(
                select(EvidenceDocument).where(
                    EvidenceDocument.owner_user_id == owner,
                    EvidenceDocument.is_superseded == False,
                )
            )
        )
        .scalars()
        .all()
    )
    aliases = {
        ("evidence_document", str(doc.id)): ("capture", str(doc.capture_id))
        if doc.capture_id
        else ("event", str(doc.source_event_id))
        for doc in documents
        if doc.capture_id or doc.source_event_id
    }
    for doc in documents:
        if doc.capture_id or doc.source_event_id:
            continue
        occurred = datetime.fromisoformat(doc.structure.get("observed_at") or doc.created_at.isoformat())
        if start <= occurred < end and await target_visible(
            session,
            user_id=owner,
            target_type="evidence_document",
            target_id=doc.id,
            area_id=None,
        ):
            sources["evidence_document", str(doc.id)] = "unprocessed"
    scopes = (
        (
            await session.execute(
                select(DirtyScope)
                .where(
                    DirtyScope.owner_user_id == owner,
                    DirtyScope.reason.startswith("incremental:"),
                    DirtyScope.status != "cancelled",
                    or_(DirtyScope.occurred_from.is_(None), DirtyScope.occurred_from < end),
                    or_(DirtyScope.occurred_until.is_(None), DirtyScope.occurred_until >= start),
                )
                .order_by(DirtyScope.created_at)
            )
        )
        .scalars()
        .all()
    )
    jobs = (
        (
            await session.execute(
                select(ProcessingJob)
                .join(DirtyScope, DirtyScope.id == ProcessingJob.target_id)
                .where(
                    DirtyScope.id.in_([scope.id for scope in scopes]),
                    ProcessingJob.stage == "incremental_interpretation",
                )
                .order_by(ProcessingJob.created_at)
            )
        )
        .scalars()
        .all()
    )
    by_scope = {job.target_id: job for job in jobs}
    for scope in scopes:
        job = by_scope.get(scope.id)
        if job is None:
            state = "pending"
        elif job.status == "failed":
            state = "failed"
        elif job.output_refs.get("coverage") == "deferred":
            state = "deferred"
        elif job.status == "completed":
            coverage = job.output_refs.get("coverage")
            state = (
                "successful" if coverage == "processed" else "reused" if coverage == "mechanical_only" else "incomplete"
            )
        else:
            state = "processing" if job.status == "running" else "pending"
        for ref in scope.source_refs:
            key = (ref["type"], ref["id"])
            key = aliases.get(key, key)
            if key in sources and sources[key] != "processing_excluded":
                sources[key] = state
    unknown = sum(not row.data.get("cost_known", False) for row in usage)
    usd = sum(row.cost for row in usage)
    raw_pending = await session.execute(
        select(RawLog).where(
            RawLog.owner_user_id == owner,
            RawLog.received_at >= start,
            RawLog.received_at < end,
            RawLog.processing_status != "done",
        )
    )
    pending_count = 0
    for row in raw_pending.scalars():
        if await target_visible(session, user_id=owner, target_type="raw_log", target_id=row.id, area_id=None):
            pending_count += 1
    return {
        "start_at": start,
        "end_at": end,
        "cost_time_basis": "provider_request",
        "coverage_time_basis": "occurrence",
        "usage": {
            "requests": sum(row.data.get("request_count", 1) for row in usage),
            "input_tokens": sum(row.input_tokens for row in usage),
            "output_tokens": sum(row.output_tokens for row in usage),
            "cached_tokens": sum(row.data.get("cached_tokens", 0) or 0 for row in usage),
            "known_or_estimated_usd": usd,
            "known_or_estimated_cad": usd * settings.AI_USD_TO_CAD,
            "usd_to_cad": settings.AI_USD_TO_CAD,
            "unknown_cost_requests": unknown,
            "cost_complete": unknown == 0,
            "operations": dict(Counter(row.operation for row in usage)),
        },
        "coverage": dict(Counter(sources.values())),
        "evidence_units": len(sources),
        "raw_batches_awaiting_normalization": pending_count,
        "semantic_completeness": "unverified",
    }
