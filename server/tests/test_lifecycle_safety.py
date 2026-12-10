"""Cross-service regression tests for preservation, disclosure, and fulfillment."""

import asyncio
import io
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import UploadFile
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.captures import Capture, ProcessingJob, WorkflowOutbox
from app.models.processing import DailySummary
from app.models.retrieval import SearchDocument
from app.models.school import AcademicWork  # noqa: F401 (register tables before standalone fixture setup)
from app.services.assistant_context import begin_turn, finish_turn
from app.services.capture_privacy import erase_capture
from app.services.context import copy_policy, set_policy
from app.services.memory_dependencies import depend
from app.services.retrieval import retrieve, upsert_search_document

pytestmark = pytest.mark.integration


async def test_area_only_privacy_update_preserves_selected_visibility(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    from app.models.context import LifeArea, MemoryPolicy

    area = LifeArea(user_id=mock_user.id, slug="private-project", name="Private project")
    capture = Capture(user_id=mock_user.id, kind="note", text_content="scope test", status="ready",
                      captured_at=datetime.now(UTC).replace(tzinfo=None), privacy={"visibility": "selected_areas"})
    session.add_all([area, capture])
    await session.commit()
    response = await async_client.patch(f"/api/v1/captures/{capture.id}/privacy", json={
        "allowed_area_ids": [str(area.id)],
    })
    assert response.status_code == 200, response.text
    policy = await session.scalar(select(MemoryPolicy).where(MemoryPolicy.target_id == capture.id))
    assert policy.visibility == "selected_areas" and policy.allowed_area_ids == [str(area.id)]
    response = await async_client.patch(f"/api/v1/captures/{capture.id}/privacy", json={
        "allowed_area_ids": [str(uuid.uuid4())],
    })
    assert response.status_code == 400


async def test_prolonged_dispatch_outage_keeps_durable_intent_retryable(
    session: AsyncSession,
) -> None:
    from app.services.workflows import mark_outbox_failed

    for topic in ("processing_job", "file_cleanup"):
        event = WorkflowOutbox(topic=topic, payload={}, deduplication_key=uuid.uuid4().hex, attempts=99)
        session.add(event)
        await session.flush()
        await mark_outbox_failed(session, event, RuntimeError("transport unavailable"))
        assert event.status == "pending"
        assert event.available_at is not None


async def test_provider_is_never_called_for_a_processing_opt_out(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from app.services.ai import call_llm

    monkeypatch.setattr("app.core.files.UPLOAD_DIR", tmp_path / "uploads")
    response = await async_client.post("/api/v1/captures", data={
        "kind": "file", "captured_at": datetime.now(UTC).isoformat(), "privacy": '{"process":false}',
    }, files={"files": ("private.txt", b"private original", "text/plain")})
    provider = AsyncMock()
    monkeypatch.setattr("app.services.ai.litellm.acompletion", provider)
    with pytest.raises(RuntimeError, match="does not permit"):
        await call_llm(session, "read", "private original", session_context={
            "owner_user_id": str(mock_user.id), "source_file_id": response.json()["artifacts"][0]["id"],
        })
    provider.assert_not_awaited()


async def test_erasure_withdraws_later_readings_influenced_by_prior_context(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.intelligence import MemoryReading
    from app.services.note_reading import read_note
    from tests.test_note_reading import _capture, _fake_llm, _observation

    original = await _capture(session, mock_user, "I like bridges.")
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    fake = _fake_llm({"summary": "Likes bridges", "observations": [
        _observation("preference", "Likes bridges", "I like bridges.")],
    }, {"summary": "Model project", "observations": [
        _observation("interest", "Model project", "I want to build a model.")],
    })
    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    await read_note(session, original)
    await session.commit()
    later = await _capture(session, mock_user, "I want to build a model.")
    reading = await read_note(session, later)
    await session.commit()
    assert "Likes bridges" in fake.calls[-1]["user_prompt"]
    await erase_capture(session, capture=original, owner_user_id=mock_user.id)
    await session.commit()
    withdrawn = await session.get(MemoryReading, reading.id)
    assert withdrawn.is_superseded and withdrawn.observations == [] and withdrawn.summary is None
    assert (await session.get(Capture, later.id)).text_content == "I want to build a model."
    rebuilt = await read_note(session, later)
    await session.commit()
    assert rebuilt.id != reading.id and not rebuilt.is_superseded
    assert "Likes bridges" not in fake.calls[-1]["user_prompt"]


async def test_normalization_failure_preserves_lease_for_durable_retry(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.ingest import RawLog
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.ingestion import ensure_normalization_intent
    from app.services.workflows import claim_processing_job, retry_processing_job

    raw = RawLog(owner_user_id=mock_user.id, device_id="fixture", extension_id="fixture",
                 payload={}, payload_hash=uuid.uuid4().hex)
    session.add(raw)
    await session.flush()
    await ensure_normalization_intent(session, raw)
    await session.commit()
    job = (await session.execute(select(ProcessingJob).where(ProcessingJob.target_id == raw.id))).scalars().one()
    claimed, token = await claim_processing_job(session, job.id)
    identifier = job.id
    await session.commit()
    def unavailable(*args: object) -> None:
        raise RuntimeError("normalizer unavailable")
    monkeypatch.setattr("app.workers.process.run_normalization", unavailable)
    with pytest.raises(RuntimeError, match="normalizer unavailable"):
        await run_artifact_workflow_job(session, claimed)
    await session.rollback()
    claimed = await session.get(ProcessingJob, identifier)
    assert await retry_processing_job(session, claimed, token, RuntimeError("normalizer unavailable"))
    await session.commit()
    assert claimed.status == "pending"
    messages = list((await session.execute(select(WorkflowOutbox))).scalars())
    assert len(messages) == 2
    monkeypatch.setattr("app.workers.process.run_normalization", lambda *args: [])
    claimed.available_at = None
    session.add(claimed)
    await session.commit()
    claimed, _ = await claim_processing_job(session, identifier)
    await session.commit()
    await run_artifact_workflow_job(session, claimed)
    await session.commit()
    assert claimed.status == "completed"


async def test_restricted_evidence_cannot_be_inspected_through_assistant_tools(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.intake import ensure_capture_text_evidence
    from app.services.tools import execute_tool

    capture = Capture(user_id=mock_user.id, kind="note", text_content="orchid secret", status="ready",
                      captured_at=datetime.now(UTC).replace(tzinfo=None))
    session.add(capture)
    await session.flush()
    span = await ensure_capture_text_evidence(session, capture, capture.text_content)
    await session.commit()
    await set_policy(session, mock_user.id, "capture", capture.id, visibility="private")
    await session.commit()
    result = await execute_tool(session, user_id=mock_user.id, area_id=None, name="inspect_evidence",
                                arguments={"source_id": str(span.id)})
    assert "error" in result


@pytest.mark.parametrize("action", ["erase", "restrict"])
async def test_erasure_withdraws_transitive_summary_and_saved_reply(
    session: AsyncSession,
    mock_user: User,
    async_client: AsyncClient,
    action: str,
) -> None:
    capture = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="orchid secret",
        status="ready",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
    )
    summary = DailySummary(
        owner_user_id=mock_user.id, logical_date="2026-10-20", summary_text="orchid secret", status="completed"
    )
    session.add_all([capture, summary])
    await session.flush()
    await depend(session, mock_user.id, "capture", capture.id, "daily_summary", summary.id)
    conversation, turn, _ = await begin_turn(
        session,
        owner_user_id=mock_user.id,
        area_id=None,
        conversation_id=None,
        request_id="erasure",
        message="What happened?",
        memory_mode="private",
    )
    await finish_turn(
        session,
        conversation,
        turn,
        {
            "response": "orchid secret [S1]",
            "citations": [
                {"source_type": "daily_summary", "source_id": str(summary.id), "content": "orchid secret"},
            ],
        },
    )
    await session.commit()
    if action == "erase":
        await erase_capture(session, capture=capture, owner_user_id=mock_user.id)
        await session.commit()
    else:
        response = await async_client.put("/api/v1/memory-policies", json={
            "target_type": "capture", "target_id": str(capture.id), "visibility": "private",
        })
        assert response.status_code == 200, response.text
    replies = list(
        (
            await session.execute(
                select(ConversationTurn).where(ConversationTurn.role == "assistant"),
            )
        ).scalars()
    )
    assert len(replies) == 1
    assert "orchid" not in replies[0].content
    assert replies[0].result == {}
    assert replies[0].retracted_at is not None
    assert (await session.get(Conversation, conversation.id)) is not None
    assert turn.content == "What happened?"


async def test_restricted_source_remains_restricted_after_derivation_and_policy_change(
    session: AsyncSession,
    mock_user: User,
) -> None:
    capture = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="orchid secret",
        status="ready",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
    )
    session.add(capture)
    await session.flush()
    derived_id = uuid.uuid4()
    await copy_policy(
        session,
        user_id=mock_user.id,
        from_type="capture",
        from_id=capture.id,
        to_type="memory_reading",
        to_id=derived_id,
    )
    await upsert_search_document(
        session,
        source_type="memory_reading",
        source_id=derived_id,
        content="orchid secret",
        metadata={"owner_user_id": str(mock_user.id)},
    )
    await session.commit()
    assert await retrieve(session, "orchid", user_id=mock_user.id)
    await set_policy(session, mock_user.id, "capture", capture.id, visibility="private")
    await session.commit()
    assert not await retrieve(session, "orchid", user_id=mock_user.id)


async def test_payment_preparation_does_not_resolve_delivery(
    async_client: AsyncClient,
    mock_user: User,
) -> None:
    created = await async_client.post(
        "/api/v1/commitments",
        json={
            "title": "Pay renewal",
            "due_at": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
            "fulfillment_action": "pay",
        },
    )
    identifier = created.json()["id"]
    finished = await async_client.post(f"/api/v1/commitments/{identifier}/outcome", json={"state": "finished"})
    assert finished.status_code == 200
    assert finished.json()["status"] == "in_progress"
    workload = (await async_client.get("/api/v1/workload")).json()
    assert workload["next_action"]["step"]["title"] == "Pay renewal"
    paid = await async_client.post(f"/api/v1/commitments/{identifier}/outcome", json={"state": "paid"})
    assert paid.json()["status"] == "completed"
    assert paid.json()["data"]["completion_verification"]["verified"] is False


async def test_cleanup_failure_is_retryable_and_shared_original_is_preserved(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from app.services.workflows import cleanup_file, queue_file_cleanup

    root = tmp_path / "uploads"
    root.mkdir()
    path = root / "orphan"
    path.write_bytes(b"original")
    event = await queue_file_cleanup(session, Path("orphan"), root, tmp_path)
    await session.commit()
    identifier = event.id
    real_unlink = Path.unlink

    def fail_unlink(self: Path, **kwargs: object) -> None:
        if self == path:
            raise OSError("storage unavailable")
        real_unlink(self, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_unlink)
        with pytest.raises(OSError):
            await cleanup_file(session, event)
    await session.rollback()
    event = await session.get(WorkflowOutbox, identifier)
    assert event.status == "pending" and path.read_bytes() == b"original"
    await cleanup_file(session, event)
    await session.commit()
    assert not path.exists() and event.status == "dispatched"


async def test_concurrent_upload_commits_before_blob_cleanup(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if session.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL transaction lock verification")
    from app.core.files import create_attachment
    from app.services.workflows import cleanup_file, queue_file_cleanup
    from tests.conftest import TestAsyncSessionLocal

    root = tmp_path / "uploads"
    monkeypatch.setattr("app.core.files.UPLOAD_DIR", root)
    async with TestAsyncSessionLocal() as uploader:
        attachment = await create_attachment(
            uploader, UploadFile(file=io.BytesIO(b"concurrent original")), owner_user_id=mock_user.id
        )
        relative = attachment.stored_path
        event = await queue_file_cleanup(session, Path(relative), root, tmp_path)
        await session.commit()
        event_id = event.id

        async def clean() -> None:
            async with TestAsyncSessionLocal() as cleaner:
                item = await cleaner.get(WorkflowOutbox, event_id)
                await cleanup_file(cleaner, item)
                await cleaner.commit()

        task = asyncio.create_task(clean())
        try:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.1)
            await uploader.commit()
            await asyncio.wait_for(task, timeout=5)
        finally:
            if not task.done():
                task.cancel()
        assert (root / relative).read_bytes() == b"concurrent original"


async def test_active_reading_and_privacy_change_are_serialized(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if session.bind.dialect.name != "postgresql":
        pytest.skip("PostgreSQL transaction lock verification")
    from app.services.note_reading import read_note
    from tests.conftest import TestAsyncSessionLocal

    capture = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="orchid secret",
        status="ready",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
    )
    session.add(capture)
    await session.commit()
    identifier = capture.id
    entered, release = asyncio.Event(), asyncio.Event()

    async def provider(**kwargs: object) -> str:
        entered.set()
        await release.wait()
        return '{"summary":"orchid secret","observations":[]}'

    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.note_reading.call_llm", provider)

    async def interpret() -> None:
        async with TestAsyncSessionLocal() as worker:
            original = await worker.get(Capture, identifier)
            await read_note(worker, original)
            await worker.commit()

    async def erase() -> None:
        async with TestAsyncSessionLocal() as writer:
            original = await writer.get(Capture, identifier)
            await erase_capture(writer, capture=original, owner_user_id=mock_user.id)
            await writer.commit()

    reader = asyncio.create_task(interpret())
    await asyncio.wait_for(entered.wait(), timeout=5)
    eraser = asyncio.create_task(erase())
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(eraser), timeout=0.1)
        release.set()
        await asyncio.wait_for(asyncio.gather(reader, eraser), timeout=10)
    finally:
        release.set()
        for task in (reader, eraser):
            if not task.done():
                task.cancel()
    assert not await retrieve(session, "orchid", user_id=mock_user.id)
    assert not (await session.execute(select(SearchDocument))).scalars().all()
