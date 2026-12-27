import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.claims import EntityMention, MemoryClaim
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import FileAttachment
from app.models.intelligence import DirtyScope, MemorySummary
from app.models.kernel import Entity
from app.models.retrieval import EmbeddingRecord
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.artifacts import ExtractedMemory
from app.services.consolidation import consolidate_dirty_scopes
from app.services.entity_resolution import resolve_mention
from app.services.retrieval import upsert_search_document
from app.services.workflows import (
    claim_outbox_messages,
    claim_processing_job,
    queue_processing_job,
    recover_interrupted_jobs,
    release_processing_job,
)


def _user() -> User:
    return User(username=f"durable-{uuid.uuid4().hex[:8]}", hashed_password="x")


@pytest.mark.integration
async def test_outbox_failure_preserves_retry_and_continues_batch(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.captures import WorkflowOutbox
    from app.workers.files import task_dispatch_workflow_outbox

    for _ in range(2):
        job = ProcessingJob(target_type="capture", target_id=uuid.uuid4(),
                            stage="note_reading", processor="test")
        session.add(job)
        await session.flush()
        await queue_processing_job(session, job)
    await session.commit()
    monkeypatch.setattr("app.workers.files.engine", session.bind)
    pool = AsyncMock()
    pool.enqueue_job.side_effect = [RuntimeError("queue unavailable"), object()]
    assert await task_dispatch_workflow_outbox({"redis": pool}) == 1
    events = (await session.execute(select(WorkflowOutbox))).scalars().all()
    assert sorted(event.status for event in events) == ["dispatched", "pending"]
    assert next(event for event in events if event.status == "pending").last_error == "queue unavailable"


@pytest.mark.integration
async def test_worker_failure_is_requeued_after_transaction_rollback(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.captures import WorkflowOutbox
    from app.workers.files import task_process_file

    job = ProcessingJob(target_type="capture", target_id=uuid.uuid4(),
                        stage="note_reading", processor="test")
    session.add(job)
    await session.commit()
    job_id = job.id
    monkeypatch.setattr("app.workers.files.engine", session.bind)
    monkeypatch.setattr("app.workers.files.run_artifact_workflow_job",
                        AsyncMock(side_effect=RuntimeError("temporary model outage")))
    await task_process_file(None, str(job_id))
    await session.refresh(job)
    assert job.status == "pending"
    assert job.attempts == 1
    assert job.error_message == "temporary model outage"
    assert (await session.execute(select(WorkflowOutbox).where(
        WorkflowOutbox.deduplication_key == f"processing-job:{job_id}:2",
    ))).scalars().one()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_processing_job_is_outboxed_leased_and_completed(session):
    job = ProcessingJob(
        target_type="file_attachment",
        target_id=uuid.uuid4(),
        stage="content_extraction",
        processor="test",
    )
    session.add(job)
    await session.flush()
    event = await queue_processing_job(session, job)
    await session.commit()

    events = await claim_outbox_messages(session)
    assert [item.id for item in events] == [event.id]
    claimed = await claim_processing_job(session, job.id)
    assert claimed is not None
    claimed_job, token = claimed
    assert claimed_job.status == "running"
    assert claimed_job.lease_expires_at is not None
    assert await release_processing_job(session, claimed_job, token, output_refs={"ok": True})
    assert claimed_job.status == "completed"
    assert claimed_job.output_refs == {"ok": True}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_expired_worker_and_outbox_leases_are_reclaimed_without_stale_completion(session):
    job = ProcessingJob(
        target_type="file_attachment",
        target_id=uuid.uuid4(),
        stage="content_extraction",
        processor="test",
    )
    session.add(job)
    await session.flush()
    event = await queue_processing_job(session, job)
    await session.commit()

    first_events = await claim_outbox_messages(session, lease_for=timedelta(seconds=1))
    assert first_events[0].id == event.id
    event.lease_expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
    session.add(event)
    await session.commit()
    reclaimed_events = await claim_outbox_messages(session)
    assert reclaimed_events[0].id == event.id
    assert reclaimed_events[0].attempts == 2

    first = await claim_processing_job(session, job.id, lease_for=timedelta(seconds=1))
    assert first is not None
    claimed_job, stale_token = first
    claimed_job.lease_expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
    session.add(claimed_job)
    await session.commit()
    second = await claim_processing_job(session, job.id)
    assert second is not None
    reclaimed_job, current_token = second
    assert current_token != stale_token
    assert reclaimed_job.attempts == 2
    assert await release_processing_job(session, reclaimed_job, stale_token) is False
    assert await release_processing_job(session, reclaimed_job, current_token) is True


@pytest.mark.integration
async def test_consumed_message_does_not_strand_interrupted_processing(session: AsyncSession) -> None:
    from app.models.captures import WorkflowOutbox
    from app.services.workflows import mark_outbox_dispatched

    job = ProcessingJob(target_type="capture", target_id=uuid.uuid4(), stage="quick_intake", processor="test")
    session.add(job)
    await session.flush()
    event = await queue_processing_job(session, job)
    await mark_outbox_dispatched(session, event)
    claimed = await claim_processing_job(session, job.id)
    assert claimed is not None
    job.lease_expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
    await session.commit()
    assert await recover_interrupted_jobs(session) == 1
    assert await recover_interrupted_jobs(session) == 0
    pending = (await session.execute(select(WorkflowOutbox).where(WorkflowOutbox.status == "pending"))).scalars().all()
    assert len(pending) == 1
    assert pending[0].id != event.id
    reclaimed = await claim_processing_job(session, job.id)
    assert reclaimed is not None
    assert reclaimed[1] != claimed[1]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_artifact_workflow_fans_out_each_span_and_finalizes(session, tmp_path, monkeypatch):
    from app.services import artifact_workflow

    monkeypatch.setattr(artifact_workflow, "UPLOAD_DIR", tmp_path)
    owner = _user()
    session.add(owner)
    await session.flush()
    path = tmp_path / "notes.txt"
    path.write_text("First section.\n\nSecond section.")
    capture = Capture(user_id=owner.id, kind="file", captured_at=datetime.now(UTC).replace(tzinfo=None))
    attachment = FileAttachment(
        owner_user_id=owner.id,
        filename="notes.txt",
        stored_path="notes.txt",
        mime_type="text/plain",
        content_hash=uuid.uuid4().hex,
    )
    session.add_all([capture, attachment])
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id))
    extraction = ProcessingJob(
        capture_id=capture.id,
        target_type="file_attachment",
        target_id=attachment.id,
        stage="content_extraction",
        processor="test",
    )
    classification = ProcessingJob(
        capture_id=capture.id,
        target_type="file_attachment",
        target_id=attachment.id,
        stage="classification",
        processor="test",
        dependency_job_ids=[str(extraction.id)],
    )
    enrichment = ProcessingJob(
        capture_id=capture.id,
        target_type="file_attachment",
        target_id=attachment.id,
        stage="memory_enrichment",
        processor="test",
        dependency_job_ids=[str(classification.id)],
    )
    session.add_all([extraction, classification, enrichment])
    await session.flush()

    await run_artifact_workflow_job(session, extraction)
    await run_artifact_workflow_job(session, classification)
    children = (
        await session.execute(
            select(ProcessingJob).where(ProcessingJob.stage == "span_enrichment")
        )
    ).scalars().all()
    assert len(children) == 1
    with patch(
        "app.services.artifact_workflow.extract_memory",
        AsyncMock(return_value=ExtractedMemory()),
    ):
        await run_artifact_workflow_job(session, children[0])
    await session.refresh(attachment)
    assert children[0].status == "completed"
    assert enrichment.status == "completed"
    assert attachment.processing_status == "ready"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dirty_scope_consolidates_to_versioned_memory_summary(session):
    owner = _user()
    session.add(owner)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=owner.id,
        kind="attribute",
        predicate="studies",
        value={"topic": "calculus"},
        quality_score=0.95,
        reconciliation_status="accepted",
        extractor="test",
        extraction_version=1,
        ontology_version="1",
        derivation_key=uuid.uuid4().hex,
    )
    scope = DirtyScope(
        owner_user_id=owner.id,
        reason="claim_reconciled",
        dependency_hash=uuid.uuid4().hex,
        source_refs=[{"type": "memory_claim", "id": str(claim.id)}],
        quiet_until=datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1),
    )
    session.add_all([claim, scope])
    await session.flush()

    assert await consolidate_dirty_scopes(session, allow_llm_synthesis=True)  # DQ: mechanics test; gating in test_dq_model_on == 1
    summary = (await session.execute(select(MemorySummary))).scalars().one()
    assert summary.coverage["claim_count"] == 1
    assert "studies" in summary.summary_text
    assert scope.status == "resolved"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_embedding_record_is_versioned_separately_from_search_document(session, mock_user):
    from app.models.captures import Capture

    capture = Capture(user_id=mock_user.id, kind="note", text_content="Calculus notes",
                      captured_at=datetime(2026, 10, 20))
    session.add(capture)
    await session.flush()
    with (
        patch("app.services.retrieval.embedding_with_fallback", AsyncMock(return_value=[0.1] * 768)),
        patch("app.services.retrieval._embedding_model_name", return_value="test:embedding:v1"),
    ):
        document = await upsert_search_document(
            session,
            source_type="capture",
            source_id=capture.id,
            content="Calculus notes",
            metadata={"owner_user_id": str(mock_user.id)},
            generate_embedding=True,
        )
    record = (await session.execute(select(EmbeddingRecord))).scalars().one()
    assert record.search_document_id == document.id
    assert record.is_current is True
    assert document.embedding_model == "test:embedding:v1"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_similar_entity_is_review_only_candidate(session):
    owner = _user()
    session.add(owner)
    await session.flush()
    entity = Entity(
        owner_user_id=owner.id,
        entity_type="person",
        name="Alexandra Johnson",
        canonical_key="alexandra johnson",
    )
    session.add(entity)
    await session.flush()
    await upsert_search_document(
        session,
        source_type="entity",
        source_id=entity.id,
        content="person: Alexandra Johnson",
        metadata={"owner_user_id": str(owner.id)},
    )
    document = EvidenceDocument(
        owner_user_id=owner.id,
        kind="note",
        full_text="Alexandra Jonson sent an update.",
        source_content_hash=uuid.uuid4().hex,
        parser="test",
        parser_version="1",
        derivation_key=uuid.uuid4().hex,
    )
    session.add(document)
    await session.flush()
    span = EvidenceSpan(
        document_id=document.id,
        sequence=0,
        text=document.full_text,
        char_start=0,
        char_end=len(document.full_text),
        content_hash=uuid.uuid4().hex,
    )
    session.add(span)
    await session.flush()
    mention = EntityMention(
        owner_user_id=owner.id,
        span_id=span.id,
        surface_text="Alexandra Jonson",
        normalized_text="alexandra jonson",
        entity_type="person",
        extractor="test",
        extraction_version=1,
        ontology_version="1",
        derivation_key=uuid.uuid4().hex,
    )
    session.add(mention)
    await session.flush()

    assert await resolve_mention(session, owner_user_id=owner.id, mention_id=mention.id) is None
    assert mention.resolution_status == "ambiguous"
