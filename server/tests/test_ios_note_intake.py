import uuid
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import Device, User
from app.models.captures import Capture
from app.models.files import Commitment
from app.models.ingest import RawLog
from app.models.retrieval import SearchDocument
from app.workers.process import process_log


@pytest.fixture(autouse=True)
def freeze_intake_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.intake._utcnow", lambda: datetime(2026, 10, 11))


@pytest.mark.integration
async def test_ios_quick_note_reaches_searchable_capture_and_workload(
    session: AsyncSession, mock_user: User,
) -> None:
    device = Device(
        id=f"ios-{uuid.uuid4()}", user_id=mock_user.id, name="Phone", device_type="ios", api_key_hash="test",
    )
    session.add(device)
    await session.flush()
    log = RawLog(
        owner_user_id=mock_user.id, device_id=device.id, extension_id="com.lifelog.ios",
        client_timezone="America/Vancouver", payload_hash=uuid.uuid4().hex,
        payload={"format": "lifelog.ios.signal-batch.v1", "events": [{
            "id": "quick-note-one", "type": "note", "start_time": "2026-09-03T15:30:00Z",
            "data": {"text": "Math worksheet due Friday", "source": "ios_quick_note"},
        }]},
    )
    session.add(log)
    await session.commit()
    events = await process_log(session, log.id)
    assert len(events) == 1
    assert events[0].event_type == "note"
    capture = (await session.execute(select(Capture))).scalars().one()
    assert capture.text_content == "Math worksheet due Friday"
    assert capture.captured_at == datetime(2026, 9, 3, 15, 30)
    from tests.reader_fixtures import obligation, read_batch

    await read_batch(session, obligation(capture.text_content, "Math worksheet", "Friday"))
    commitment = (await session.execute(select(Commitment))).scalars().one()
    assert commitment.due_at is None
    assert commitment.data["due_date"] == "2026-09-04"
    documents = (await session.execute(select(SearchDocument))).scalars().all()
    assert any(document.source_type == "capture" and document.source_id == capture.id for document in documents)
    await process_log(session, log.id)
    assert len((await session.execute(select(Capture))).scalars().all()) == 1
    assert len((await session.execute(select(Commitment))).scalars().all()) == 1


@pytest.mark.integration
async def test_erasing_compatibility_note_removes_task_and_cannot_resurrect_on_replay(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    session.add(Device(id="old-phone", user_id=mock_user.id, name="Phone", device_type="ios", api_key_hash="test"))
    await session.flush()
    log = RawLog(owner_user_id=mock_user.id, device_id="old-phone", extension_id="com.lifelog.ios",
                 payload_hash=uuid.uuid4().hex, payload={"events": [{
                     "id": "erase-me", "type": "note", "start_time": "2026-09-03T15:30:00Z",
                     "data": {"text": "Sensitive assignment due Friday"},
                 }]})
    session.add(log)
    await session.commit()
    await process_log(session, log.id)
    capture = (await session.execute(select(Capture))).scalars().one()
    excluded = await async_client.patch(f"/api/v1/captures/{capture.id}/privacy", json={"excluded": True})
    assert excluded.status_code == 200, excluded.text
    erased = await async_client.delete(f"/api/v1/captures/{capture.id}")
    assert erased.status_code == 204, erased.text
    await process_log(session, log.id)
    await session.refresh(log)
    assert "Sensitive" not in str(log.payload)
    assert not (await session.execute(select(Capture))).scalars().all()
    assert not (await session.execute(select(Commitment))).scalars().all()
    visible = (await session.execute(
        select(SearchDocument).where(SearchDocument.is_superseded == False)
    )).scalars().all()
    assert not visible


@pytest.mark.integration
async def test_old_done_logs_backfill_previously_dropped_notes_once(session: AsyncSession, mock_user: User) -> None:
    session.add(Device(id="legacy-phone", user_id=mock_user.id, name="Phone", device_type="ios", api_key_hash="test"))
    await session.flush()
    log = RawLog(owner_user_id=mock_user.id, device_id="legacy-phone", extension_id="com.lifelog.ios",
                 processing_status="done", payload_hash=uuid.uuid4().hex, payload={"events": [{
                     "id": "previously-dropped", "type": "note", "start_time": "2026-09-03T15:30:00Z",
                     "data": {"text": "My old preserved note"},
                 }]})
    session.add(log)
    await session.commit()
    for _ in range(2):
        events = await process_log(session, log.id)
        assert len(events) == 1
    capture = (await session.execute(select(Capture))).scalars().one()
    assert capture.text_content == "My old preserved note"
    assert capture.captured_at == datetime(2026, 9, 3, 15, 30)


@pytest.mark.integration
async def test_removed_photo_library_source_does_not_create_events_or_ai_work(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.models.ingest import Event
    from app.models.intelligence import DirtyScope

    session.add(Device(id="legacy-photo-phone", user_id=mock_user.id, name="Phone", device_type="ios",
                       api_key_hash="test"))
    await session.flush()
    log = RawLog(owner_user_id=mock_user.id, device_id="legacy-photo-phone", extension_id="com.lifelog.ios",
                 payload_hash=uuid.uuid4().hex, payload={"events": [{
                     "id": "legacy-photo", "type": "photo_library", "start_time": "2026-09-03T15:30:00Z",
                     "data": {"local_identifier": "old-photo", "source": "photo_library"},
                 }]})
    session.add(log)
    await session.commit()
    assert await process_log(session, log.id) == []
    assert not (await session.execute(select(Event))).scalars().all()
    assert not (await session.execute(select(DirtyScope))).scalars().all()
    assert not (await session.execute(select(SearchDocument))).scalars().all()
    await session.refresh(log)
    assert log.processing_status == "done"
