"""Lease-based, transactional orchestration primitives for derived work.

The database is the source of truth for each unit of work. Redis/ARQ only
transports committed outbox messages, so a process crash between a commit and a
queue call cannot silently lose a capture, evidence span, or consolidation.
"""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.lifecycle_lock import lock_key
from app.models.captures import ProcessingJob, WorkflowOutbox


async def queue_file_cleanup(
    session: AsyncSession, path: Path, uploads: Path, staging: Path,
) -> WorkflowOutbox:
    root = uploads if not path.is_absolute() else staging
    absolute = (root / path).resolve()
    if not absolute.is_relative_to(root.resolve()):
        raise ValueError("Invalid cleanup path")
    event = WorkflowOutbox(topic="file_cleanup", payload={"path": str(absolute), "uploads": str(uploads.resolve())},
                           deduplication_key=f"file-cleanup:{uuid.uuid4()}")
    session.add(event)
    await session.flush()
    return event


async def cleanup_file(session: AsyncSession, event: WorkflowOutbox) -> None:
    from app.models.files import FileAttachment

    path = Path(event.payload["path"])
    root = Path(event.payload["uploads"])
    if path.is_relative_to(root):
        await lock_key(session, f"blob:{path.name}")
        relative = str(path.relative_to(root))
        referenced = (await session.execute(select(FileAttachment.id).where(
            FileAttachment.stored_path == relative,
        ).limit(1))).scalar_one_or_none()
        if referenced is not None:
            await mark_outbox_dispatched(session, event)
            return
    path.unlink(missing_ok=True)
    await mark_outbox_dispatched(session, event)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def queue_processing_job(
    session: AsyncSession, job: ProcessingJob, *, reason_key: str | None = None,
) -> WorkflowOutbox:
    """Record a dispatch request in the same transaction as the job state."""
    generation = job.attempts + 1
    key = f"processing-job:{job.id}:{generation}"
    if reason_key:
        key += f":{reason_key}"
    event = (
        await session.execute(select(WorkflowOutbox).where(WorkflowOutbox.deduplication_key == key))
    ).scalar_one_or_none()
    if event is None:
        event = WorkflowOutbox(
            topic="processing_job",
            payload={"job_id": str(job.id)},
            deduplication_key=key,
        )
        session.add(event)
        await session.flush()
    return event


def stuck_job_clause(now: datetime, threshold: timedelta):
    """A running job nobody is actually working on.

    Two shapes: a claimed job whose lease expired, and a job that was
    marked ``running`` at queue time (``start_job``) but never claimed, so
    it has no lease at all. The second shape is invisible to a plain
    ``lease_expires_at <= now`` check (NULL never compares true) — that is
    how 49 ``conversation_reading`` jobs sat ``running`` for 14 sim-days.
    Lease-less jobs only count once they are older than ``threshold``, so
    a just-queued job awaiting its first claim is not "stuck".
    """
    from sqlalchemy import and_, func, or_

    return and_(
        ProcessingJob.status == "running",
        or_(
            and_(
                ProcessingJob.lease_expires_at.is_not(None),
                ProcessingJob.lease_expires_at <= now,
            ),
            and_(
                ProcessingJob.lease_expires_at.is_(None),
                func.coalesce(ProcessingJob.started_at, ProcessingJob.updated_at)
                <= now - threshold,
            ),
        ),
    )


def default_stuck_threshold(threshold: timedelta | None = None) -> timedelta:
    if threshold is not None:
        return threshold
    from app.core.config import settings

    return timedelta(minutes=settings.CAPTURE_STUCK_THRESHOLD_MINUTES)


async def recover_interrupted_jobs(
    session: AsyncSession,
    *,
    limit: int = 50,
    now: datetime | None = None,
    threshold: timedelta | None = None,
    user_id: uuid.UUID | None = None,
) -> int:
    """Re-dispatch stuck workers even when their original queue message was consumed.

    Covers expired leases and lease-less ``running`` jobs older than the
    threshold (see ``stuck_job_clause``). Jobs with retry budget go back
    to ``pending`` with a fresh outbox dispatch; exhausted jobs fail
    loudly (capture Inbox item / conversation unavailable marker) instead
    of running forever. ``now``/``threshold`` are injectable for tests.
    """
    now = now or _now()
    threshold = default_stuck_threshold(threshold)
    from app.models.ingest import RawLog
    from app.services.ingestion import ensure_normalization_intent

    missing = (await session.execute(select(RawLog).where(
        RawLog.processing_status == "pending", ~select(ProcessingJob.id).where(
            ProcessingJob.target_type == "raw_log", ProcessingJob.target_id == RawLog.id,
            ProcessingJob.stage == "normalization",
        ).exists(),
    ).limit(limit))).scalars().all()
    for raw in missing:
        await ensure_normalization_intent(session, raw)
    statement = select(ProcessingJob).where(stuck_job_clause(now, threshold))
    if user_id is not None:
        from app.services.job_health import _owned_job_ids

        statement = statement.where(col(ProcessingJob.id).in_(_owned_job_ids(user_id)))
    jobs = (await session.execute(
        statement.order_by(ProcessingJob.started_at).limit(limit).with_for_update(skip_locked=True)
    )).scalars().all()
    recovered = 0
    for job in jobs:
        if job.stage == "incremental_interpretation":
            from app.services.derivations import fail_target_derivations

            await fail_target_derivations(session, target_type=job.target_type, target_id=job.target_id,
                                          error=RuntimeError("Worker lease expired during interpretation"))
        lease_less = job.lease_expires_at is None
        job.lease_token = None
        job.lease_expires_at = None
        job.updated_at = now
        if job.attempts >= job.max_attempts:
            job.status = "failed"
            job.completed_at = now
            job.error_type = "StuckJobExpired"
            job.error_message = (
                "Job was stuck running with no live worker and no retry budget remains"
            )
        else:
            job.status = "pending"
            job.available_at = now
            job.error_type = "StuckJobReclaimed"
            job.error_message = (
                "Job was marked running but never claimed; requeued for a worker"
                if lease_less else
                "Worker lease expired; preserved input can retry"
            )
            # Unique per reclaim: a fixed key would dedupe against the
            # already-dispatched outbox row and strand the job again.
            await queue_processing_job(
                session, job, reason_key=f"recover:{now.isoformat()}:{job.attempts}",
            )
            recovered += 1
        session.add(job)
        if job.capture_id:
            from app.services.jobs import refresh_capture_status

            await refresh_capture_status(session, job.capture_id)
        if job.status == "failed":
            from app.services.capture_failures import report_job_failure

            await report_job_failure(session, job, RuntimeError(job.error_message))
            if job.stage == "conversation_reading" and job.target_type == "conversation_turn":
                from app.models.assistant_context import ConversationTurn
                from app.services.conversation_memory import mark_conversation_reading_unavailable

                turn = await session.get(ConversationTurn, job.target_id)
                if turn is not None:
                    await mark_conversation_reading_unavailable(session, turn, job.error_message)
    await session.flush()
    return recovered


async def claim_processing_job(
    session: AsyncSession,
    job_id: uuid.UUID,
    *,
    lease_for: timedelta = timedelta(minutes=5),
) -> tuple[ProcessingJob, uuid.UUID] | None:
    """Claim one ready job or reclaim a job whose worker stopped heartbeating."""
    now = _now()
    job = await session.get(ProcessingJob, job_id)
    if job is not None and job.capture_id:
        from app.core.lifecycle_lock import lock_memory
        from app.models.captures import Capture

        capture = await session.get(Capture, job.capture_id)
        if capture is not None:
            await lock_memory(session, capture.user_id)
    job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == job_id)
        .with_for_update(skip_locked=True).execution_options(populate_existing=True))).scalar_one_or_none()
    if job is None or job.status in ("completed", "skipped", "cancelled"):
        return None
    if job.capture_id:
        from app.core.lifecycle_lock import lock_memory
        from app.models.captures import Capture
        from app.services.context import capture_processable

        capture = await session.get(Capture, job.capture_id)
        if capture is None:
            return None
        await lock_memory(session, capture.user_id)
        await session.refresh(capture)
        if not capture_processable(capture):
            job.status = "cancelled"
            session.add(job)
            await session.flush()
            return None
    if job.available_at is not None and job.available_at > now:
        return None
    lease_expired = job.lease_expires_at is None or job.lease_expires_at <= now
    if job.status == "running" and not lease_expired:
        return None
    if job.attempts >= job.max_attempts:
        job.status = "failed"
        job.error_type = "MaxAttemptsExceeded"
        job.error_message = "No retry budget remains for this processing unit"
        job.completed_at = now
        job.updated_at = now
        session.add(job)
        if job.capture_id:
            from app.services.jobs import refresh_capture_status

            await refresh_capture_status(session, job.capture_id)
        from app.services.capture_failures import report_job_failure

        await report_job_failure(
            session, job, RuntimeError("No retry budget remains for this processing unit"),
        )
        await session.flush()
        return None
    if not await _dependencies_complete(session, job):
        return None
    token = uuid.uuid4()
    job.status = "running"
    job.attempts += 1
    job.lease_token = token
    job.lease_expires_at = now + lease_for
    job.heartbeat_at = now
    job.started_at = now
    job.completed_at = None
    job.error_type = None
    job.error_message = None
    job.updated_at = now
    session.add(job)
    await session.flush()
    return job, token


async def heartbeat_processing_job(
    session: AsyncSession,
    job: ProcessingJob,
    lease_token: uuid.UUID,
    *,
    lease_for: timedelta = timedelta(minutes=5),
) -> bool:
    if job.status != "running" or job.lease_token != lease_token:
        return False
    now = _now()
    job.heartbeat_at = now
    job.lease_expires_at = now + lease_for
    job.updated_at = now
    session.add(job)
    await session.flush()
    return True


async def release_processing_job(
    session: AsyncSession,
    job: ProcessingJob,
    lease_token: uuid.UUID,
    *,
    output_refs: dict | None = None,
) -> bool:
    """Complete a job only when the worker still owns its lease."""
    if job.status != "running" or job.lease_token != lease_token:
        return False
    now = _now()
    job.status = "completed"
    job.output_refs = {**job.output_refs, **(output_refs or {})}
    job.lease_token = None
    job.lease_expires_at = None
    job.heartbeat_at = now
    job.completed_at = now
    job.updated_at = now
    session.add(job)
    await session.flush()
    return True


async def retry_processing_job(
    session: AsyncSession,
    job: ProcessingJob,
    lease_token: uuid.UUID,
    error: Exception,
    *,
    retry_after: timedelta | None = None,
) -> bool:
    """Release a failed unit for independent retry with bounded exponential delay."""
    if job.status != "running" or job.lease_token != lease_token:
        return False
    now = _now()
    job.error_type = type(error).__name__
    job.error_message = str(error)[:2_000]
    job.lease_token = None
    job.lease_expires_at = None
    job.heartbeat_at = now
    job.updated_at = now
    from app.services.capture_failures import is_non_retryable

    if job.attempts >= job.max_attempts or is_non_retryable(error):
        # Deterministic config/budget failures fail loudly at once instead
        # of silently burning the retry budget while looking "pending".
        from app.services.jobs import fail_job

        await fail_job(session, job, error)
    else:
        delay = retry_after or timedelta(seconds=min(300, 2 ** min(job.attempts, 8)))
        job.status = "pending"
        job.available_at = now + delay
        await queue_processing_job(session, job)
        # Provider-down must be visible while retrying, not only after
        # the retry budget exhausts (silent "processing…" otherwise).
        from app.services.capture_failures import report_job_retrying

        await report_job_retrying(session, job, error, next_retry_at=job.available_at)
    session.add(job)
    await session.flush()
    return True


async def claim_outbox_messages(
    session: AsyncSession,
    *,
    limit: int = 50,
    lease_for: timedelta = timedelta(minutes=2),
) -> list[WorkflowOutbox]:
    """Lease committed messages for dispatch; crashed dispatchers are recoverable."""
    now = _now()
    events = (
        (
            await session.execute(
                select(WorkflowOutbox)
                .where(
                    WorkflowOutbox.available_at <= now,
                    (WorkflowOutbox.status == "pending")
                    | (
                        (WorkflowOutbox.status == "dispatching")
                        & (WorkflowOutbox.lease_expires_at.is_not(None))
                        & (WorkflowOutbox.lease_expires_at <= now)
                    ),
                )
                .order_by(col(WorkflowOutbox.created_at))
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    for event in events:
        event.status = "dispatching"
        event.attempts += 1
        event.lease_expires_at = now + lease_for
        event.updated_at = now
        session.add(event)
    await session.flush()
    return list(events)


async def mark_outbox_dispatched(session: AsyncSession, event: WorkflowOutbox) -> None:
    now = _now()
    event.status = "dispatched"
    event.lease_expires_at = None
    event.dispatched_at = now
    event.updated_at = now
    session.add(event)
    await session.flush()


async def mark_outbox_failed(session: AsyncSession, event: WorkflowOutbox, error: Exception) -> None:
    now = _now()
    # Transport/filesystem outages are not failed processing attempts. Keep
    # durable intent retryable even after a long outage; backoff remains bounded.
    event.status = "pending"
    event.lease_expires_at = None
    event.available_at = now + timedelta(seconds=min(300, 2 ** min(event.attempts, 8)))
    event.last_error = str(error)[:2_000]
    event.updated_at = now
    session.add(event)
    await session.flush()


async def _dependencies_complete(session: AsyncSession, job: ProcessingJob) -> bool:
    if not job.dependency_job_ids:
        return True
    dependency_ids = [uuid.UUID(value) for value in job.dependency_job_ids]
    dependencies = (
        (await session.execute(select(ProcessingJob).where(ProcessingJob.id.in_(dependency_ids)))).scalars().all()
    )
    return len(dependencies) == len(dependency_ids) and all(
        dependency.status in ("completed", "skipped") for dependency in dependencies
    )
