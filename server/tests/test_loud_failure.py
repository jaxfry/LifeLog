"""Loud failure: a photo that cannot be read must never look saved-and-fine.

Silent limbo (pending forever, no Inbox item, no error) is the trust-breaker
these tests pin down: terminal processing failure, unreadable extraction,
stuck captures, and missing model/OCR configuration must all surface, with a
retry action and a manual-entry path attached to the source capture.
"""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlmodel import select

from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.context import ReviewItem
from app.models.files import Commitment, FileAttachment, Notification
from app.services.model_router import ModelConfigurationError

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _photo_capture(session, user, *, status="processing", created_at=None, privacy=None):
    capture = Capture(
        user_id=user.id, kind="photo", status=status, timezone="America/Vancouver",
        captured_at=created_at or _now(), privacy=privacy or {},
    )
    if created_at is not None:
        capture.created_at = created_at
        capture.updated_at = created_at
    attachment = FileAttachment(
        owner_user_id=user.id, filename="board.jpg", stored_path=f"loud/{uuid.uuid4()}.jpg",
        mime_type="image/jpeg", size_bytes=10, content_hash=uuid.uuid4().hex,
    )
    session.add(capture)
    session.add(attachment)
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id, sequence=0))
    await session.flush()
    return capture, attachment


async def _failure_items(session):
    return list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "capture_processing_failure",
    ))).scalars().all())


async def test_model_config_error_fails_loudly_without_retry_lag(session, mock_user):
    """No vision model + no tesseract: immediate failed state + Inbox item."""
    from app.services.artifact_workflow import queue_artifact_workflow
    from app.services.workflows import claim_processing_job, retry_processing_job

    capture, attachment = await _photo_capture(session, mock_user)
    job = await queue_artifact_workflow(session, attachment, capture.id)
    await session.commit()
    claimed = await claim_processing_job(session, job.id)
    assert claimed is not None
    job, lease = claimed
    error = ModelConfigurationError("No deployment is configured for the vision model role")
    assert await retry_processing_job(session, job, lease, error)
    await session.commit()

    await session.refresh(job)
    await session.refresh(capture)
    assert job.status == "failed"  # deterministic config error: no silent retry loop
    assert capture.status == "failed"
    assert capture.processing_error
    items = await _failure_items(session)
    assert len(items) == 1
    item = items[0]
    assert item.status == "pending"
    assert item.capture_id == capture.id
    assert item.priority == "high"
    assert "couldn't read this photo" in item.title.casefold()
    assert item.payload["reason"] == "model_not_configured"
    assert item.payload["file_id"] == str(attachment.id)
    assert {choice["id"] for choice in item.choices} == {"retry", "manual_entry", "dismiss"}


async def test_timeout_exhausting_attempts_creates_inbox_item(session, mock_user):
    from app.services.artifact_workflow import queue_artifact_workflow
    from app.services.workflows import claim_processing_job, retry_processing_job

    capture, attachment = await _photo_capture(session, mock_user)
    job = await queue_artifact_workflow(session, attachment, capture.id)
    job.attempts = job.max_attempts - 1
    session.add(job)
    await session.commit()
    job, lease = await claim_processing_job(session, job.id)
    assert await retry_processing_job(session, job, lease, TimeoutError("vision timed out"))
    await session.commit()
    await session.refresh(job)
    await session.refresh(capture)
    assert job.status == "failed"
    assert capture.status == "failed"
    items = await _failure_items(session)
    assert len(items) == 1
    assert items[0].payload["reason"] == "timeout"
    assert items[0].status == "pending"


async def test_transient_failure_still_retries_quietly(session, mock_user):
    """A retryable blip with budget left must not cry wolf in the Inbox."""
    from app.services.artifact_workflow import queue_artifact_workflow
    from app.services.workflows import claim_processing_job, retry_processing_job

    capture, attachment = await _photo_capture(session, mock_user)
    job = await queue_artifact_workflow(session, attachment, capture.id)
    await session.commit()
    job, lease = await claim_processing_job(session, job.id)
    assert await retry_processing_job(session, job, lease, ConnectionError("provider blip"))
    await session.commit()
    await session.refresh(job)
    assert job.status == "pending"
    assert await _failure_items(session) == []


async def test_unreadable_photo_is_needs_attention_with_actions(session, mock_user):
    from app.services.artifacts import record_extraction_quality

    capture, attachment = await _photo_capture(session, mock_user)
    quality = await record_extraction_quality(
        session, owner_user_id=mock_user.id, attachment=attachment, capture_id=capture.id,
        blocks=[("[No usable visual content extracted.]", "ocr_status",
                 {"page": 1, "parser": "vision_ocr", "quality_state": "unusable"})],
    )
    await session.commit()
    assert quality == "unusable"
    items = await _failure_items(session)
    assert len(items) == 1
    assert items[0].payload["reason"] == "unreadable"
    assert items[0].capture_id == capture.id
    assert {choice["id"] for choice in items[0].choices} == {"retry", "manual_entry", "dismiss"}


async def test_failure_item_reopens_only_for_a_new_failure(session, mock_user):
    from app.services.capture_failures import report_capture_failure

    capture, attachment = await _photo_capture(session, mock_user)
    item = await report_capture_failure(
        session, capture, stage="content_extraction",
        error=ModelConfigurationError("no vision"), file_id=attachment.id, input_version=1,
    )
    item.status = "dismissed"
    session.add(item)
    await session.flush()
    again = await report_capture_failure(
        session, capture, stage="content_extraction",
        error=ModelConfigurationError("no vision"), file_id=attachment.id, input_version=1,
    )
    assert again.id == item.id
    assert again.status == "dismissed"  # same failure: do not nag past a dismissal
    reopened = await report_capture_failure(
        session, capture, stage="content_extraction",
        error=ModelConfigurationError("no vision"), file_id=attachment.id, input_version=2,
    )
    assert reopened.id == item.id
    assert reopened.status == "pending"  # retry failed too: loud again
    assert len(await _failure_items(session)) == 1


async def test_manual_entry_from_inbox_item_creates_obligation_once(
    session, async_client, mock_user,
):
    from app.services.capture_failures import report_capture_failure

    capture, attachment = await _photo_capture(session, mock_user, status="failed")
    item = await report_capture_failure(
        session, capture, stage="content_extraction",
        error=ModelConfigurationError("no vision"), file_id=attachment.id, input_version=1,
    )
    await session.commit()
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision",
        json={"decision": "manual_entry", "value": {"obligations": [
            {"title": "Physics problem set 7", "due_date": "2027-01-08"},
        ]}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "accepted"
    commitments = list((await session.execute(select(Commitment))).scalars().all())
    assert len(commitments) == 1
    assert commitments[0].title == "Physics problem set 7"
    assert commitments[0].status == "planned"
    assert commitments[0].data["due_date"] == "2027-01-08"
    assert commitments[0].data["capture_id"] == str(capture.id)
    assert commitments[0].source_file_id == attachment.id
    reminders = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitments[0].id,
    ))).scalars().all())
    assert reminders, "manual obligation with a due date must get a reminder"

    # Typing the same obligation again (or a later retry proposing it) dedupes.
    again = await async_client.post(
        f"/api/v1/captures/{capture.id}/manual-obligations",
        json={"obligations": [{"title": "Physics problem set 7", "due_date": "2027-01-08"}]},
    )
    assert again.status_code == 200, again.text
    assert again.json()["obligations"][0]["created"] is False
    assert len(list((await session.execute(select(Commitment))).scalars().all())) == 1


async def test_retry_from_inbox_item_requeues_without_worker_pool(
    session, async_client, mock_user,
):
    from app.main import app
    from app.services.artifact_workflow import queue_artifact_workflow
    from app.services.jobs import fail_job

    assert getattr(app.state, "arq_pool", None) is None
    capture, attachment = await _photo_capture(session, mock_user)
    job = await queue_artifact_workflow(session, attachment, capture.id)
    job.status = "running"
    session.add(job)
    await session.flush()
    await fail_job(session, job, ModelConfigurationError("no vision"))
    await session.commit()
    items = await _failure_items(session)
    assert len(items) == 1

    response = await async_client.post(
        f"/api/v1/inbox/{items[0].id}/decision", json={"decision": "retry"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "accepted"
    await session.refresh(attachment)
    await session.refresh(capture)
    assert attachment.processing_status == "pending"
    assert attachment.processing_version == 2
    assert capture.status == "processing"
    jobs = list((await session.execute(select(ProcessingJob).where(
        ProcessingJob.capture_id == capture.id, ProcessingJob.input_version == 2,
        ProcessingJob.stage == "content_extraction",
    ))).scalars().all())
    assert len(jobs) == 1 and jobs[0].status == "pending"

    # The capture retry endpoint must also work off the durable outbox alone.
    direct = await async_client.post(f"/api/v1/captures/{capture.id}/retry")
    assert direct.status_code == 200, direct.text


async def test_successful_extraction_resolves_failure_item(session, mock_user, tmp_path, monkeypatch):
    from app.services import artifacts
    from app.services.artifacts import ExtractedMemory, process_artifact
    from app.services.capture_failures import report_capture_failure

    monkeypatch.setattr(artifacts, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(artifacts.settings, "INCREMENTAL_INTELLIGENCE_ENABLED", False)
    capture, attachment = await _photo_capture(session, mock_user, status="failed")
    (tmp_path / attachment.stored_path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / attachment.stored_path).write_bytes(b"placeholder")
    item = await report_capture_failure(
        session, capture, stage="content_extraction",
        error=ModelConfigurationError("no vision"), file_id=attachment.id, input_version=1,
    )
    await session.commit()
    with (
        patch("app.services.artifacts._process_image", return_value="encoded"),
        patch("app.services.artifacts._ocr_image",
              AsyncMock(return_value='{"transcript": "Physics problem set 7 due January 8", "description": ""}')),
        patch("app.services.artifacts.extract_memory", AsyncMock(return_value=ExtractedMemory())),
    ):
        await process_artifact(session, attachment.id)
        await session.commit()
    await session.refresh(item)
    assert item.status == "accepted"
    assert item.payload["resolved_by"] == "successful_processing"


async def test_processing_health_reports_config_and_stuck_without_secrets(
    session, async_client, mock_user, monkeypatch,
):
    from app.core import config as config_module

    monkeypatch.setattr(config_module.settings, "VISION_MODEL", None)
    monkeypatch.setattr(config_module.settings, "OPENROUTER_API_KEY", None)
    monkeypatch.setattr(config_module.settings, "OPENCODE_ZEN_API_KEY", None)
    monkeypatch.setattr(config_module.settings, "HACK_CLUB_AI_API_KEY", None)
    monkeypatch.setattr(config_module.settings, "GEMINI_API_KEY", "super-secret-value")
    monkeypatch.setattr("app.services.capture_failures.shutil.which", lambda name: None)
    old = _now() - timedelta(hours=3)
    capture, attachment = await _photo_capture(session, mock_user, created_at=old)
    job = ProcessingJob(
        capture_id=capture.id, target_type="file_attachment", target_id=attachment.id,
        stage="content_extraction", processor="core.artifact", status="pending",
    )
    job.created_at = old
    job.updated_at = old
    session.add(job)
    await session.commit()

    response = await async_client.get("/api/v1/health/processing")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["vision_model_configured"] is True  # Gemini deployment can serve vision
    assert data["vision_model_name_set"] is False
    assert data["tesseract_available"] is False
    assert data["llm_configured"] is True
    assert data["stuck_capture_count"] == 1
    assert data["stuck_capture_ids"] == [str(capture.id)]
    assert data["status"] == "attention"
    assert "super-secret-value" not in response.text

    monkeypatch.setattr(config_module.settings, "GEMINI_API_KEY", None)
    response = await async_client.get("/api/v1/health/processing")
    data = response.json()
    assert data["vision_model_configured"] is False
    assert data["llm_configured"] is False
    assert data["photo_reading_available"] is False


async def test_stuck_sweep_surfaces_once_and_respects_privacy(session, async_client, mock_user):
    old = _now() - timedelta(hours=3)
    stuck, attachment = await _photo_capture(session, mock_user, created_at=old)
    stuck_job = ProcessingJob(
        capture_id=stuck.id, target_type="file_attachment", target_id=attachment.id,
        stage="content_extraction", processor="core.artifact", status="pending",
    )
    stuck_job.created_at = old
    stuck_job.updated_at = old
    session.add(stuck_job)
    fresh, fresh_attachment = await _photo_capture(session, mock_user)
    session.add(ProcessingJob(
        capture_id=fresh.id, target_type="file_attachment", target_id=fresh_attachment.id,
        stage="content_extraction", processor="core.artifact", status="pending",
    ))
    private, private_attachment = await _photo_capture(
        session, mock_user, created_at=old, privacy={"process": False},
    )
    private_job = ProcessingJob(
        capture_id=private.id, target_type="file_attachment", target_id=private_attachment.id,
        stage="content_extraction", processor="core.artifact", status="pending",
    )
    private_job.created_at = old
    private_job.updated_at = old
    session.add(private_job)
    await session.commit()

    response = await async_client.post("/api/v1/health/processing/sweep", json={})
    assert response.status_code == 200, response.text
    assert response.json()["surfaced_capture_ids"] == [str(stuck.id)]
    items = await _failure_items(session)
    assert len(items) == 1
    assert items[0].payload["reason"] == "stuck"
    assert items[0].capture_id == stuck.id

    again = await async_client.post("/api/v1/health/processing/sweep", json={})
    assert again.json()["surfaced_capture_ids"] == []
    assert len(await _failure_items(session)) == 1


async def test_duplicate_photo_returns_existing_capture(session, async_client, mock_user):
    payload = {
        "kind": "photo", "captured_at": "2026-12-24T10:00:00-08:00", "intent": "assignment",
    }
    files = [("files", ("board.jpg", b"same-board-bytes", "image/jpeg"))]
    first = await async_client.post("/api/v1/captures", data=payload, files=files)
    assert first.status_code == 201, first.text
    assert first.json()["duplicate"] is False
    second = await async_client.post("/api/v1/captures", data=payload, files=files)
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["duplicate"] is True
    assert body["duplicate_of_capture_id"] == first.json()["capture"]["id"]
    assert body["capture"]["id"] == first.json()["capture"]["id"]
    assert "already" in body["processing"]["duplicate_message"].casefold()
    captures = list((await session.execute(select(Capture))).scalars().all())
    assert len(captures) == 1
    # Cleanup the stored original.
    deleted = await async_client.delete(f"/api/v1/captures/{captures[0].id}")
    assert deleted.status_code == 204


async def test_capture_detail_flags_needs_attention(session, async_client, mock_user):
    from app.services.capture_failures import report_capture_failure

    capture, attachment = await _photo_capture(session, mock_user, status="failed")
    await report_capture_failure(
        session, capture, stage="content_extraction",
        error=ModelConfigurationError("no vision"), file_id=attachment.id, input_version=1,
    )
    await session.commit()
    detail = await async_client.get(f"/api/v1/captures/{capture.id}")
    assert detail.status_code == 200
    processing = detail.json()["processing"]
    assert processing["needs_attention"] is True
    assert processing["attention_reason"] == "model_not_configured"
    listing = await async_client.get("/api/v1/captures")
    assert listing.json()[0]["processing"]["needs_attention"] is True


async def test_note_reading_unconfigured_is_loud(session, mock_user):
    from app.services.note_reading import mark_reading_unavailable

    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        text_content="Physics problem set 7 due January 8", captured_at=_now(),
    )
    session.add(capture)
    await session.flush()
    await mark_reading_unavailable(session, capture, "No extraction model is configured")
    await session.commit()
    items = await _failure_items(session)
    assert len(items) == 1
    assert items[0].payload["reason"] == "model_not_configured"
    assert items[0].capture_id == capture.id


async def test_retry_success_does_not_repropose_manually_entered_obligation(
    session, mock_user, tmp_path, monkeypatch,
):
    """Manual entry first, photo retry succeeds later: still one obligation."""
    from app.models.files import MemoryProposal
    from app.services import artifacts
    from app.services.artifacts import ExtractedCommitment, ExtractedMemory, process_artifact
    from app.services.capture_failures import add_manual_obligations

    monkeypatch.setattr(artifacts, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(artifacts.settings, "INCREMENTAL_INTELLIGENCE_ENABLED", False)
    capture, attachment = await _photo_capture(session, mock_user, status="failed")
    (tmp_path / attachment.stored_path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / attachment.stored_path).write_bytes(b"placeholder")
    await add_manual_obligations(session, capture, [
        {"title": "Physics problem set 7", "due_date": "2027-01-08"},
    ])
    await session.commit()
    memory = ExtractedMemory(commitments=[ExtractedCommitment(
        title="Physics problem set 7", due_at="2027-01-08T23:59:00",
        confidence=0.5, evidence_quote="Physics problem set 7 due January 8",
    )])
    with (
        patch("app.services.artifacts._process_image", return_value="encoded"),
        patch("app.services.artifacts._ocr_image",
              AsyncMock(return_value='{"transcript": "Physics problem set 7 due January 8", "description": ""}')),
        patch("app.services.artifacts.extract_memory", AsyncMock(return_value=memory)),
    ):
        await process_artifact(session, attachment.id)
        await session.commit()
    commitments = list((await session.execute(select(Commitment))).scalars().all())
    assert len(commitments) == 1
    proposals = list((await session.execute(select(MemoryProposal).where(
        MemoryProposal.kind == "commitment",
    ))).scalars().all())
    assert proposals and all(p.status == "accepted" for p in proposals)
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.status == "pending",
    ))).scalars().all())
    assert pending == []
