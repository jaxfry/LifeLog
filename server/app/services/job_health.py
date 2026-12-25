"""Truthful job health: stuck/failed counts that cannot read as zero.

The swarm simulation found 49 ``conversation_reading`` jobs stuck
``running`` and 22 ``memory_enrichment`` "Unsupported stage" errors, both
masked by ``processing_failures=0``: the counters only looked at capture
status and open dead-letters, never at the job ledger itself. This module
aggregates the ledger directly, owner-scoped, with injectable time.

Semantics:
- stuck = ``running`` beyond its lease, or lease-less ``running`` older
  than the threshold (see ``workflows.stuck_job_clause``);
- failed = terminal ``failed`` jobs, by stage, with unsupported-stage
  failures broken out (they are dispatch bugs, not data problems);
- ``processing_failure_count`` = distinct (stage, target) failures across
  failed jobs and open dead-letters, so a job that also wrote a
  dead-letter is counted once and neither source can mask the other.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.captures import Capture, ProcessingJob
from app.models.retrieval import ProcessingFailure
from app.services.workflows import default_stuck_threshold, stuck_job_clause


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _owned_job_ids(user_id: uuid.UUID):
    """Job ids belonging to one owner, across every target shape.

    ProcessingJob has no owner column; ownership is resolved through the
    capture link or the typed target. Unknown target shapes are excluded
    from a user's report rather than leaked into it.
    """
    from app.models.assistant_context import Conversation, ConversationTurn
    from app.models.files import ContentChunk, FileAttachment
    from app.models.ingest import RawLog
    from app.models.intelligence import DirtyScope, MemoryReading

    user_captures = select(Capture.id).where(Capture.user_id == user_id)
    user_files = select(FileAttachment.id).where(FileAttachment.owner_user_id == user_id)
    return union(
        select(ProcessingJob.id).where(col(ProcessingJob.capture_id).in_(user_captures)),
        select(ProcessingJob.id).where(
            ProcessingJob.target_type == "capture",
            col(ProcessingJob.target_id).in_(user_captures),
        ),
        select(ProcessingJob.id).where(
            ProcessingJob.target_type == "file_attachment",
            col(ProcessingJob.target_id).in_(user_files),
        ),
        select(ProcessingJob.id).where(
            ProcessingJob.target_type == "content_chunk",
            col(ProcessingJob.target_id).in_(
                select(ContentChunk.id).where(col(ContentChunk.file_id).in_(user_files))
            ),
        ),
        select(ProcessingJob.id).where(
            ProcessingJob.target_type == "conversation_turn",
            col(ProcessingJob.target_id).in_(
                select(ConversationTurn.id).join(
                    Conversation, Conversation.id == ConversationTurn.conversation_id,
                ).where(Conversation.owner_user_id == user_id)
            ),
        ),
        select(ProcessingJob.id).where(
            ProcessingJob.target_type == "dirty_scope",
            col(ProcessingJob.target_id).in_(
                select(DirtyScope.id).where(DirtyScope.owner_user_id == user_id)
            ),
        ),
        select(ProcessingJob.id).where(
            ProcessingJob.target_type == "memory_reading",
            col(ProcessingJob.target_id).in_(
                select(MemoryReading.id).where(MemoryReading.owner_user_id == user_id)
            ),
        ),
        select(ProcessingJob.id).where(
            ProcessingJob.target_type == "raw_log",
            col(ProcessingJob.target_id).in_(
                select(RawLog.id).where(RawLog.owner_user_id == user_id)
            ),
        ),
    )


def _unsupported_clause():
    return or_(
        ProcessingJob.error_type == "UnsupportedStageError",
        col(ProcessingJob.error_message).ilike("%unsupported%stage%"),
    )


async def job_health(
    session: AsyncSession,
    user_id: uuid.UUID | None,
    *,
    now: datetime | None = None,
    threshold: timedelta | None = None,
) -> dict:
    """Stuck/failed/pending job truth for one owner (or globally if None)."""
    moment = now or _now()
    threshold = default_stuck_threshold(threshold)
    owned = _owned_job_ids(user_id) if user_id is not None else None

    def scoped(statement):
        return statement.where(col(ProcessingJob.id).in_(owned)) if owned is not None else statement

    by_stage: dict[str, dict[str, int]] = {}

    def bucket(stage: str) -> dict[str, int]:
        return by_stage.setdefault(
            stage, {"pending": 0, "running": 0, "stuck": 0, "failed": 0},
        )

    rows = (await session.execute(scoped(
        select(ProcessingJob.stage, ProcessingJob.status, func.count())
        .where(col(ProcessingJob.status).in_(("pending", "running", "failed")))
        .group_by(ProcessingJob.stage, ProcessingJob.status)
    ))).all()
    for stage, status, count in rows:
        bucket(stage)[status] = int(count)

    stuck_rows = (await session.execute(scoped(
        select(
            ProcessingJob.stage,
            func.count(),
            func.min(func.coalesce(ProcessingJob.started_at, ProcessingJob.created_at)),
        )
        .where(stuck_job_clause(moment, threshold))
        .group_by(ProcessingJob.stage)
    ))).all()
    stuck_by_stage: dict[str, int] = {}
    oldest_stuck: datetime | None = None
    for stage, count, oldest in stuck_rows:
        stuck_by_stage[stage] = int(count)
        bucket(stage)["stuck"] = int(count)
        if oldest is not None and (oldest_stuck is None or oldest < oldest_stuck):
            oldest_stuck = oldest

    unsupported = int((await session.execute(scoped(
        select(func.count()).select_from(ProcessingJob).where(
            ProcessingJob.status == "failed", _unsupported_clause(),
        )
    ))).scalar_one())

    # Distinct failures across the job ledger and open dead-letters.
    failed_keys = {
        (stage, str(target_id))
        for stage, target_id in (await session.execute(scoped(
            select(ProcessingJob.stage, ProcessingJob.target_id)
            .where(ProcessingJob.status == "failed")
        ))).all()
    }
    dead_letter_statement = select(ProcessingFailure.stage, ProcessingFailure.source_id).where(
        ProcessingFailure.status == "open",
    )
    if user_id is not None:
        # Dead-letters carry no owner; only count ones whose source is
        # provably this owner's capture/file. Unresolvable rows stay in
        # the superuser admin view, never in another user's counts.
        from app.models.files import FileAttachment

        owned_sources = union(
            select(Capture.id).where(Capture.user_id == user_id),
            select(FileAttachment.id).where(FileAttachment.owner_user_id == user_id),
        )
        dead_letter_statement = dead_letter_statement.where(
            col(ProcessingFailure.source_id).in_(owned_sources),
        )
    dead_keys = {
        (stage, str(source_id))
        for stage, source_id in (await session.execute(dead_letter_statement)).all()
    }

    failed_by_stage = {
        stage: counts["failed"] for stage, counts in sorted(by_stage.items()) if counts["failed"]
    }
    return {
        "by_stage": dict(sorted(by_stage.items())),
        "pending_count": sum(c["pending"] for c in by_stage.values()),
        "running_count": sum(c["running"] for c in by_stage.values()),
        "stuck_count": sum(stuck_by_stage.values()),
        "stuck_by_stage": dict(sorted(stuck_by_stage.items())),
        "oldest_stuck_age_seconds": (
            max(int((moment - oldest_stuck).total_seconds()), 0) if oldest_stuck else None
        ),
        "oldest_stuck_started_at": oldest_stuck.isoformat() if oldest_stuck else None,
        "stuck_threshold_minutes": int(threshold.total_seconds() // 60),
        "failed_count": sum(failed_by_stage.values()),
        "failed_by_stage": failed_by_stage,
        "unsupported_stage_failed_count": unsupported,
        "open_dead_letter_count": len(dead_keys),
        "processing_failure_count": len(failed_keys | dead_keys),
    }
