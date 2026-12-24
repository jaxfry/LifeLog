import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import UserContext
from app.models.auth import Device, User
from app.models.captures import Capture
from app.models.files import Commitment, Notification
from app.models.ingest import Event, RawLog
from app.models.intelligence import MemoryReading
from app.models.processing import DailySummary, Session, TimelineEntry
from app.models.school import AcademicWork
from app.services.capture_privacy import erase_capture
from app.services.incremental import record_evidence_change
from app.services.processing import _mark_dirty_sessions
from app.services.retrieval import retrieve
from app.services.summarizer import generate_daily_summary
from app.services.timeline import generate_timeline_for_session
from app.services.workload import current_workload
from tests.reader_fixtures import observation, read_batch
from tests.test_assignment_loop import SchoolSource

pytestmark = pytest.mark.integration


async def test_erased_note_withdraws_generated_summary(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    day = now.strftime("%Y-%m-%d")
    secret = "orchid confidential personal conversation"
    capture = Capture(
        user_id=mock_user.id, kind="note", text_content=secret, captured_at=now, timezone="UTC", status="ready"
    )
    entry = TimelineEntry(
        owner_user_id=mock_user.id,
        start_time=now,
        end_time=now,
        activity="Reading",
        notes="Read a book",
        logical_date=day,
    )
    session.add_all([capture, entry])
    await session.commit()
    prompts = []

    async def fake_llm(**kwargs: Any) -> str:
        prompts.append(kwargs["user_prompt"])
        return json.dumps(
            {
                "summary": secret if secret in kwargs["user_prompt"] else "Read a book.",
                "key_activities": [],
                "open_loops": [],
                "productivity_score": None,
                "mood": None,
                "inferences": [],
            }
        )

    monkeypatch.setattr("app.services.summarizer.call_llm", fake_llm)
    summary = await generate_daily_summary(session, day, owner_user_id=mock_user.id)
    assert secret in prompts[0]
    await generate_daily_summary(session, day, owner_user_id=mock_user.id)
    assert len(prompts) == 1
    await erase_capture(session, capture=capture, owner_user_id=mock_user.id)
    await session.commit()
    assert await session.get(Capture, capture.id) is None
    hits = await retrieve(session, "orchid", user_id=mock_user.id)
    assert not any(secret in hit.content for hit in hits)
    remaining = await session.get(DailySummary, summary.id)
    assert remaining is None or secret not in remaining.summary_text
    rebuilt = await generate_daily_summary(session, day, owner_user_id=mock_user.id)
    assert rebuilt.id == summary.id
    assert "orchid" not in rebuilt.summary_text


async def test_finished_work_stays_actionable_until_submitted(
    session: AsyncSession,
    mock_user: User,
    async_client: AsyncClient,
) -> None:
    source = SchoolSource(session, mock_user, trusted=True)
    await source.initialize()
    await source.assignment()
    task = (await session.execute(select(Commitment))).scalars().one()
    work = (await session.execute(select(AcademicWork))).scalars().one()
    response = await async_client.post(f"/api/v1/school/work/{work.id}/outcome", json={"state": "finished"})
    assert response.status_code == 200, response.text
    await session.refresh(task)
    assert task.data["completion_verification"]["verified"] is False
    assert task.data["completion_verification"]["state"] == "finished"
    workload = await current_workload(session, owner_user_id=mock_user.id)
    assert str(task.id) in [item["id"] for item in workload["items"]]
    notices = (await session.execute(select(Notification).where(Notification.commitment_id == task.id))).scalars().all()
    assert any(item.status == "pending" for item in notices)


async def test_explicit_preference_correction_versions_current_context(session: AsyncSession, mock_user: User) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    for offset, text in enumerate(["I prefer working in the morning", "Actually, I now prefer working in the evening"]):
        capture = Capture(
            user_id=mock_user.id,
            kind="note",
            text_content=text,
            captured_at=now + timedelta(seconds=offset),
            timezone="UTC",
            status="ready",
        )
        session.add(capture)
        await session.flush()
        await record_evidence_change(session, immediate=True, owner=mock_user.id, kind="capture", identifier=capture.id,
                                     occurred_at=capture.captured_at)
        prior = await session.scalar(select(MemoryReading))
        reference = {"relation": "corrects", "related_reading_id": str(prior.id),
                     "related_observation_index": 0} if prior else {}
        await read_batch(session, observation(text, "preference", **reference))
    current = (
        (
            await session.execute(
                select(UserContext).where(UserContext.owner_user_id == mock_user.id, UserContext.is_current == True)
            )
        )
        .scalars()
        .all()
    )
    assert len(current) == 1
    assert "evening" in current[0].content


async def test_timeline_rebuild_updates_one_projection(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    raw = RawLog(owner_user_id=mock_user.id, device_id="audit", extension_id="audit", payload={}, payload_hash="audit")
    ses = Session(
        owner_user_id=mock_user.id,
        start_time=now,
        end_time=now,
        status="completed",
        processing_status="completed",
        logical_date=now.strftime("%Y-%m-%d"),
    )
    session.add_all([raw, ses])
    await session.flush()
    old = Event(
        owner_user_id=mock_user.id,
        source_log_id=raw.id,
        session_id=ses.id,
        event_type="note",
        start_time=now,
        data={"text": "old"},
        is_superseded=True,
    )
    new = Event(
        owner_user_id=mock_user.id,
        source_log_id=raw.id,
        session_id=ses.id,
        event_type="note",
        start_time=now,
        data={"text": "new"},
    )
    session.add_all(
        [
            old,
            new,
            TimelineEntry(owner_user_id=mock_user.id, session_id=ses.id, start_time=now, end_time=now, activity="old"),
        ]
    )
    await session.commit()
    assert await _mark_dirty_sessions(session) == 1
    await session.commit()

    async def fake_prompt(*args: Any) -> str:
        return "{events}"

    async def fake_llm(**kwargs: Any) -> str:
        return json.dumps({"title": "new", "summary": "new", "evidence_refs": ["E1"]})

    monkeypatch.setattr("app.services.timeline.get_prompt", fake_prompt)
    monkeypatch.setattr("app.services.timeline.call_llm", fake_llm)
    entry = await generate_timeline_for_session(session, ses)
    assert entry.activity == "new"
    assert len((await session.execute(select(TimelineEntry))).scalars().all()) == 1
    assert await _mark_dirty_sessions(session) == 0


async def test_deleting_duplicate_keeps_retained_original(
    session: AsyncSession,
    mock_user: User,
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from uuid import UUID

    from app.models.files import FileAttachment

    upload_root = tmp_path / "uploads"
    monkeypatch.setattr("app.core.files.UPLOAD_DIR", upload_root)
    monkeypatch.setattr("app.api.captures.UPLOAD_DIR", upload_root)
    responses = []
    for index in range(2):
        response = await async_client.post(
            "/api/v1/captures",
            data={
                "kind": "file",
                "captured_at": datetime.now(UTC).isoformat(),
                "idempotency_key": f"audit-upload-{index}",
                "privacy": '{"process": false}',
            },
            files={"files": ("original.txt", b"precious original bytes", "text/plain")},
        )
        assert response.status_code == 201, response.text
        responses.append(response.json())
    second_id = UUID(responses[1]["artifacts"][0]["id"])
    stored_path = upload_root / responses[1]["artifacts"][0]["stored_path"]
    assert stored_path.exists()
    response = await async_client.delete("/api/v1/captures/" + responses[0]["capture"]["id"])
    assert response.status_code == 204, response.text
    assert await session.get(FileAttachment, second_id) is not None
    assert stored_path.read_bytes() == b"precious original bytes"


async def test_selected_area_note_is_excluded_from_global_recall(
    session: AsyncSession,
    mock_user: User,
    async_client: AsyncClient,
) -> None:
    from app.models.context import LifeArea

    area = LifeArea(user_id=mock_user.id, name="Private project", slug="private-project")
    session.add(area)
    await session.commit()
    response = await async_client.post(
        "/api/v1/input",
        json={
            "text": "orchid secret research",
            "life_area_ids": [str(area.id)],
            "privacy": {"visibility": "selected_areas", "allowed_area_ids": [str(area.id)]},
        },
    )
    assert response.status_code == 201, response.text
    hits = await retrieve(session, "orchid", user_id=mock_user.id, area_id=None)
    assert not any("orchid secret research" in hit.content for hit in hits)
    scoped = await retrieve(session, "orchid", user_id=mock_user.id, area_id=area.id)
    assert any("orchid secret research" in hit.content for hit in scoped)


async def test_processing_opt_out_prevents_creation_claim_execution(
    session: AsyncSession,
    mock_user: User,
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from uuid import UUID

    from app.models.captures import ProcessingJob
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.workflows import claim_processing_job

    monkeypatch.setattr("app.core.files.UPLOAD_DIR", tmp_path / "uploads")
    response = await async_client.post(
        "/api/v1/captures",
        data={"kind": "file", "captured_at": datetime.now(UTC).isoformat(), "privacy": '{"process": false}'},
        files={"files": ("private.txt", b"must not be interpreted", "text/plain")},
    )
    assert response.status_code == 201, response.text
    capture_id = UUID(response.json()["capture"]["id"])
    jobs = (
        (
            await session.execute(
                select(ProcessingJob).where(
                    ProcessingJob.capture_id == capture_id, ProcessingJob.stage == "content_extraction"
                )
            )
        )
        .scalars()
        .all()
    )
    assert not jobs
    job = ProcessingJob(
        capture_id=capture_id,
        target_type="file_attachment",
        target_id=UUID(response.json()["artifacts"][0]["id"]),
        stage="content_extraction",
        processor="test",
    )
    session.add(job)
    await session.flush()
    assert await claim_processing_job(session, job.id) is None

    class ExtractorReached(Exception):
        pass

    async def spy(*args: Any, **kwargs: Any) -> None:
        raise ExtractorReached()

    monkeypatch.setattr("app.services.artifact_workflow.extract_content", spy)
    await run_artifact_workflow_job(session, job)
    await session.rollback()


async def test_provider_failure_on_second_chunk_preserves_original(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.intelligence import MemoryReading
    from app.services.note_reading import _chunk_text, read_note

    text = "I might change my plans. " * 700
    assert len(_chunk_text(text)) > 1
    capture = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content=text,
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        timezone="UTC",
        status="ready",
    )
    session.add(capture)
    await session.commit()
    capture_id = capture.id
    calls = []

    async def fake(**kwargs: Any) -> str:
        calls.append(kwargs)
        if len(calls) == 2:
            raise RuntimeError("audit provider outage halfway")
        return json.dumps({"summary": "tentative plans", "observations": []})

    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    with pytest.raises(RuntimeError, match="outage halfway"):
        await read_note(session, capture)
    await session.rollback()
    preserved = await session.get(Capture, capture_id)
    assert preserved.text_content == text
    assert not (await session.execute(select(MemoryReading))).scalars().all()


async def test_ingest_queue_outage_preserves_durable_dispatch(
    session: AsyncSession,
    mock_device_auth: Device,
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.main import app
    from app.models.captures import WorkflowOutbox

    monkeypatch.setattr(app.state, "arq_pool", None, raising=False)
    body = {"extension_id": "com.lifelog.ios", "payload": {"events": [], "audit": "queue-outage"}}
    response = await async_client.post("/api/v1/ingest", json=body)
    assert response.status_code == 201, response.text
    pool = SimpleNamespace(enqueue_job=AsyncMock())
    monkeypatch.setattr(app.state, "arq_pool", pool)
    retry = await async_client.post("/api/v1/ingest", json=body)
    assert retry.status_code == 200, retry.text
    pool.enqueue_job.assert_awaited_once_with("task_dispatch_workflow_outbox")
    raw = (await session.execute(select(RawLog))).scalars().one()
    assert raw.processing_status == "pending"
    assert (await session.execute(select(WorkflowOutbox))).scalars().all()
