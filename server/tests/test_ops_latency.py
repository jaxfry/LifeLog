"""B12 ops/latency: job-health truth, stuck reclaim, search/chat bounds,
reader-abstention surface. Synthetic data only."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.captures import Capture, ProcessingJob, WorkflowOutbox
from app.models.context import ReviewItem
from app.models.files import ContentChunk, FileAttachment
from app.models.processing import TimelineEntry
from tests.conftest import test_engine

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

NOW = datetime(2027, 1, 10, 12, 0, 0)


async def _conversation_job(session, owner, *, status="running", attempts=1,
                            started_hours_ago=2, lease_expires_at=None, stage="conversation_reading",
                            error_type=None, error_message=None):
    conversation = Conversation(owner_user_id=owner.id)
    session.add(conversation)
    await session.flush()
    turn = ConversationTurn(conversation_id=conversation.id, request_id=uuid.uuid4().hex,
                            role="user", content="hello", status="completed")
    session.add(turn)
    await session.flush()
    job = ProcessingJob(
        target_type="conversation_turn", target_id=turn.id, stage=stage,
        processor="core.note_reader", status=status, attempts=attempts,
        started_at=NOW - timedelta(hours=started_hours_ago),
        updated_at=NOW - timedelta(hours=started_hours_ago),
        created_at=NOW - timedelta(hours=started_hours_ago),
        lease_expires_at=lease_expires_at,
        error_type=error_type, error_message=error_message,
        completed_at=NOW if status == "failed" else None,
    )
    session.add(job)
    await session.flush()
    return job


async def test_job_health_reports_stuck_and_failed_truthfully(session: AsyncSession, mock_user: User):
    from app.services.capture_failures import processing_health

    await _conversation_job(session, mock_user)  # running, no lease, 2h old = stuck
    await _conversation_job(session, mock_user, started_hours_ago=0)  # fresh running, not stuck
    await _conversation_job(
        session, mock_user, status="failed", stage="memory_enrichment",
        error_type="ValueError",
        error_message="Unsupported artifact workflow stage memory_enrichment/file_attachment",
    )
    other = User(username="other", hashed_password="x")
    session.add(other)
    await session.flush()
    await _conversation_job(session, other)  # another owner's stuck job must not leak in
    await session.commit()

    health = await processing_health(session, mock_user.id, now=NOW)
    jobs = health["jobs"]
    assert jobs["stuck_count"] == 1
    assert jobs["stuck_by_stage"] == {"conversation_reading": 1}
    assert jobs["oldest_stuck_age_seconds"] >= 2 * 3600
    assert jobs["failed_count"] == 1
    assert jobs["failed_by_stage"] == {"memory_enrichment": 1}
    assert jobs["unsupported_stage_failed_count"] == 1
    # The masked-counter bug: failures must not read as zero.
    assert health["processing_failure_count"] >= 1
    assert health["status"] == "attention"


async def test_stuck_conversation_reading_reclaimed_not_running_forever(
    session: AsyncSession, mock_user: User,
):
    from app.services.workflows import recover_interrupted_jobs

    job = await _conversation_job(session, mock_user)
    exhausted = await _conversation_job(session, mock_user, attempts=5)
    fresh = await _conversation_job(session, mock_user, started_hours_ago=0)
    await session.commit()

    recovered = await recover_interrupted_jobs(session, now=NOW)
    await session.commit()
    assert recovered == 1
    await session.refresh(job)
    await session.refresh(exhausted)
    await session.refresh(fresh)
    assert job.status == "pending" and job.available_at == NOW
    assert job.error_type == "StuckJobReclaimed"
    outbox = (await session.execute(select(WorkflowOutbox).where(
        WorkflowOutbox.topic == "processing_job",
    ))).scalars().all()
    assert any(str(job.id) in str(event.payload) for event in outbox)
    # No retry budget left: fail loudly instead of pending forever.
    assert exhausted.status == "failed"
    assert fresh.status == "running"


async def test_memory_enrichment_dispatch_defers_then_finalizes(session: AsyncSession, mock_user: User):
    from app.services.artifact_workflow import run_artifact_workflow_job

    attachment = FileAttachment(owner_user_id=mock_user.id, filename="board.png",
                                stored_path="board.png", mime_type="image/png",
                                content_hash=uuid.uuid4().hex)
    session.add(attachment)
    await session.flush()
    chunk = ContentChunk(file_id=attachment.id, content="homework due Friday", sequence=0, content_type="text")
    session.add(chunk)
    await session.flush()
    child = ProcessingJob(target_type="content_chunk", target_id=chunk.id,
                          stage="span_enrichment", processor="core.artifact_memory",
                          status="running", attempts=1)
    root = ProcessingJob(target_type="file_attachment", target_id=attachment.id,
                         stage="memory_enrichment", processor="core.artifact_memory",
                         status="running", attempts=1)
    session.add_all([child, root])
    await session.commit()

    # Children still running: defer, never "Unsupported stage".
    await run_artifact_workflow_job(session, root)
    await session.commit()
    await session.refresh(root)
    assert root.status == "pending"
    assert root.error_type is None

    child.status = "completed"
    root.status = "running"
    session.add_all([child, root])
    await session.commit()
    await run_artifact_workflow_job(session, root)
    await session.commit()
    await session.refresh(root)
    assert root.status == "completed"


async def test_unsupported_stage_fails_immediately_not_retried(session: AsyncSession, mock_user: User):
    from app.services.artifact_workflow import UnsupportedStageError
    from app.services.workflows import claim_processing_job, retry_processing_job

    job = await _conversation_job(session, mock_user, status="pending", attempts=0,
                                  started_hours_ago=0, stage="no_such_stage")
    await session.commit()
    claimed = await claim_processing_job(session, job.id)
    assert claimed is not None
    job, token = claimed
    await retry_processing_job(session, job, token, UnsupportedStageError("Unsupported stage x/y"))
    await session.commit()
    await session.refresh(job)
    assert job.status == "failed"
    assert job.error_type == "UnsupportedStageError"


async def test_search_compat_projections_use_bulk_visibility(session: AsyncSession, mock_user: User, async_client):
    now = datetime.now(UTC).replace(tzinfo=None)
    for i in range(10):
        session.add(TimelineEntry(owner_user_id=mock_user.id, start_time=now, end_time=now,
                                  activity=f"zebraquark session {i}", notes="zebraquark"))
        attachment = FileAttachment(owner_user_id=mock_user.id, filename=f"zebraquark-{i}.txt",
                                    stored_path=f"z{i}.txt", mime_type="text/plain",
                                    content_hash=uuid.uuid4().hex, description="zebraquark")
        session.add(attachment)
        await session.flush()
        session.add(ContentChunk(file_id=attachment.id, content="zebraquark chunk", sequence=0, content_type="text"))
    await session.commit()

    counter = {"n": 0}

    def count(conn, cursor, statement, params, context, executemany):
        counter["n"] += 1

    event.listen(test_engine.sync_engine, "before_cursor_execute", count)
    try:
        response = await async_client.get("/api/v1/search", params={"q": "zebraquark", "limit": 10})
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", count)
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["timeline"]) == 10 and len(body["files"]) == 10
    assert len(body["content_chunks"]) == 10
    # Per-item target_visible was ~3 queries x 30 items on top of retrieval.
    print(f"search queries={counter['n']}")
    assert counter["n"] <= 25, counter
    assert "retrieval_truncated" in body


async def test_retrieve_reports_truncation_and_keeps_exact(session: AsyncSession, mock_user: User):
    from app.services.retrieval import retrieve, upsert_search_document

    for i in range(40):
        capture = Capture(user_id=mock_user.id, kind="note", captured_at=NOW, status="ready",
                          text_content=f"homework filler {i}")
        session.add(capture)
        await session.flush()
        await upsert_search_document(
            session, source_type="capture", source_id=capture.id, title=f"Note {i}",
            content=f"homework filler {i}", occurred_at=NOW,
            metadata={"owner_user_id": str(mock_user.id)},
        )
    exact = Capture(user_id=mock_user.id, kind="note", captured_at=NOW, status="ready",
                    text_content="homework zebraquark deadline Friday")
    session.add(exact)
    await session.flush()
    await upsert_search_document(
        session, source_type="capture", source_id=exact.id, title="Zebraquark",
        content="homework zebraquark deadline Friday", occurred_at=NOW,
        metadata={"owner_user_id": str(mock_user.id)},
    )
    await session.commit()

    stats: dict = {}
    hits = await retrieve(session, "homework zebraquark", limit=2, user_id=mock_user.id,
                          require_owner_metadata=True, allow_semantic=False, stats=stats)
    assert hits and hits[0].source_id == exact.id
    # Truncation accounting, dialect-independent: Postgres websearch tsquery
    # ANDs terms (only the exact doc matches above, nothing truncated),
    # while SQLite any-term retrieval considers all 41. A single-term query
    # matches all 41 on both, so the candidate cap must signal truncation.
    stats = {}
    await retrieve(session, "homework", limit=2, user_id=mock_user.id,
                   require_owner_metadata=True, allow_semantic=False, stats=stats)
    assert stats["candidates_considered"] >= stats["candidate_cap"]
    assert stats["candidates_truncated"] is True  # 41 docs, candidate cap hit: signal, not silence


async def test_abstention_hint_only_for_obligation_like(session: AsyncSession, mock_user: User):
    from app.services.abstention import maybe_surface_abstention, obligation_like

    assert obligation_like("Chemistry titration lab due Fri Jan 8, submit on Canvas")
    assert obligation_like("Reminder: physics assignment deadline tomorrow")
    assert not obligation_like("Went to the library, it was quiet and nice")
    assert not obligation_like("Due to the rain we stayed in and watched a film")
    assert not obligation_like("I like chemistry and physics a lot")

    capture = Capture(user_id=mock_user.id, kind="note", captured_at=NOW, status="ready",
                      text_content="Chemistry titration lab due Fri Jan 8, submit on Canvas")
    session.add(capture)
    await session.commit()
    item = await maybe_surface_abstention(session, capture, tracked_count=0)
    await session.commit()
    assert item is not None and item.status == "pending"
    assert "nothing tracked" in item.title
    # Idempotent; tracked work resolves it.
    again = await maybe_surface_abstention(session, capture, tracked_count=0)
    assert again.id == item.id
    await maybe_surface_abstention(session, capture, tracked_count=1)
    await session.commit()
    await session.refresh(item)
    assert item.status == "accepted"

    ordinary = Capture(user_id=mock_user.id, kind="note", captured_at=NOW, status="ready",
                       text_content="Went to the library, it was quiet")
    session.add(ordinary)
    await session.commit()
    assert await maybe_surface_abstention(session, ordinary, tracked_count=0) is None
    items = (await session.execute(select(ReviewItem).where(
        ReviewItem.capture_id == ordinary.id,
    ))).scalars().all()
    assert items == []
