import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlmodel import select

from app.core.database import engine
from app.core.logger import get_logger
from app.models.captures import CaptureArtifact, ProcessingJob, WorkflowOutbox
from app.models.files import FileAttachment
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.artifacts import process_artifact
from app.services.failures import record_processing_failure
from app.services.jobs import refresh_capture_status
from app.services.usage_accounting import capture_usage, restore_usage
from app.services.workflows import (
    claim_outbox_messages,
    claim_processing_job,
    mark_outbox_dispatched,
    mark_outbox_failed,
    recover_interrupted_jobs,
    retry_processing_job,
)

logger = get_logger(__name__)

BATCH_SIZE = 5


async def task_dispatch_workflow_outbox(ctx: dict | None) -> int:
    """Dispatch only committed workflow messages to ARQ, with retryable leases."""
    pool = (ctx or {}).get("redis")
    if pool is None:
        return 0
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as session:
        from app.services.incremental import queue_mature_scopes

        await queue_mature_scopes(session)
        await recover_interrupted_jobs(session)
        # Stuck captures (pending beyond threshold, no live/scheduled job)
        # surface as loud Inbox items on the dispatch cadence, so a dead
        # worker or missing model setup cannot leave photos in silent limbo.
        try:
            async with session.begin_nested():
                from app.services.capture_failures import sweep_stuck_captures

                await sweep_stuck_captures(session, limit=50)
        except Exception:
            logger.exception("Stuck-capture sweep failed; dispatch continues")
        # Ignored-Inbox escalation on the same cadence: an unaccepted
        # deadline due within 48h/overdue rises in priority and surfaces
        # one capped digest per owner-day, even if the Inbox is never opened.
        try:
            async with session.begin_nested():
                from app.services.escalation import sweep_all_inbox_escalations

                await sweep_all_inbox_escalations(session)
        except Exception:
            logger.exception("Inbox escalation sweep failed; dispatch continues")
        events = await claim_outbox_messages(session)
        await session.commit()
        dispatched = 0
        event_ids = [event.id for event in events]
        for event_id in event_ids:
            event = await session.get(WorkflowOutbox, event_id)
            if event is None:
                continue
            try:
                if event.topic == "file_cleanup":
                    from app.services.workflows import cleanup_file

                    await cleanup_file(session, event)
                elif event.topic == "processing_job":
                    job = await session.get(ProcessingJob, uuid.UUID(event.payload["job_id"]))
                    if job is not None and job.status not in {"completed", "cancelled", "skipped", "failed"}:
                        ready_at = job.available_at
                        if job.status == "running" and job.lease_expires_at:
                            ready_at = max(ready_at or job.lease_expires_at, job.lease_expires_at)
                        delay = ready_at.replace(tzinfo=UTC) if ready_at else None
                        if delay and delay <= datetime.now(UTC):
                            delay = None
                        await pool.enqueue_job("task_process_file", event.payload["job_id"], _defer_until=delay)
                else:
                    raise ValueError(f"Unsupported workflow outbox topic: {event.topic}")
                await mark_outbox_dispatched(session, event)
                await session.commit()
                dispatched += 1
            except Exception as exc:
                await session.rollback()
                event = await session.get(WorkflowOutbox, event_id)
                if event is None:
                    continue
                await mark_outbox_failed(session, event, exc)
                await session.commit()
                logger.exception("Workflow outbox dispatch failed for %s", event_id)
        return dispatched


async def task_process_file(ctx: dict | None, file_id_str: str) -> None:
    """Durable ARQ entry point for a file or a leased root processing job."""
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as session:
        identifier = uuid.UUID(file_id_str)
        workflow_job = await session.get(ProcessingJob, identifier)
        file_id = identifier
        if workflow_job is not None:
            claimed = await claim_processing_job(session, workflow_job.id)
            if claimed is None:
                await session.commit()
                return
            workflow_job, lease_token = claimed
            await session.commit()
            with capture_usage() as charged:
                try:
                    await run_artifact_workflow_job(session, workflow_job)
                    await session.commit()
                except Exception as exc:
                    await session.rollback()
                    await restore_usage(session, charged)
                    # Use the input identifier; rollback expires ORM attributes.
                    workflow_job = await session.get(ProcessingJob, identifier)
                    if workflow_job is not None:
                        if workflow_job.stage == "incremental_interpretation":
                            from app.services.derivations import fail_target_derivations

                            await fail_target_derivations(session, target_type=workflow_job.target_type,
                                target_id=workflow_job.target_id, error=exc)
                        await retry_processing_job(session, workflow_job, lease_token, exc)
                        if workflow_job.status == "failed":
                            await record_processing_failure(
                                session,
                                source_type=workflow_job.target_type,
                                source_id=workflow_job.target_id,
                                stage=workflow_job.stage,
                                error=exc,
                            )
                        # A failed required stage must leave the capture's
                        # visible state too, instead of sitting in "processing".
                        if workflow_job.capture_id is not None:
                            await refresh_capture_status(session, workflow_job.capture_id)
                    await session.commit()
                    logger.exception("Artifact workflow job failed for %s", identifier)
            return
        try:
            await process_artifact(session, file_id)
            await session.commit()
        except Exception as exc:
            await session.rollback()
            attachment = await session.get(FileAttachment, file_id)
            if attachment is not None and attachment.processing_status != "failed":
                attachment.processing_status = "failed"
                attachment.processing_error = str(exc)[:2000]
                session.add(attachment)
            await record_processing_failure(
                session,
                source_type="file_attachment",
                source_id=file_id,
                stage="artifact_processing",
                error=exc,
            )
            capture_link = (
                await session.execute(
                    select(CaptureArtifact).where(CaptureArtifact.file_id == file_id)
                )
            ).scalars().first()
            if capture_link is not None:
                await refresh_capture_status(session, capture_link.capture_id)
            await session.commit()
            logger.exception("Artifact processing failed for %s", file_id_str)


async def task_process_file_batch(ctx: dict | None) -> None:
    """Retry a bounded batch of pending or failed artifacts."""
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as session:
        files = (
            (
                await session.execute(
                    select(FileAttachment)
                    .where(FileAttachment.processing_status.in_(["pending", "failed"]))
                    .limit(BATCH_SIZE)
                )
            )
            .scalars()
            .all()
        )
        attachment_ids = [attachment.id for attachment in files]
        for attachment_id in attachment_ids:
            try:
                await process_artifact(session, attachment_id)
                await session.commit()
            except Exception as exc:
                await session.rollback()
                failed_attachment = await session.get(FileAttachment, attachment_id)
                if failed_attachment is not None and failed_attachment.processing_status != "failed":
                    failed_attachment.processing_status = "failed"
                    failed_attachment.processing_error = str(exc)[:2000]
                    session.add(failed_attachment)
                await record_processing_failure(
                    session,
                    source_type="file_attachment",
                    source_id=attachment_id,
                    stage="artifact_processing",
                    error=exc,
                )
                await session.commit()
                logger.exception("Artifact processing failed for %s", attachment_id)
