import uuid
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from app.models.auth import User
from app.models.config import Extension
from app.models.ingest import Event, RawLog


@pytest.mark.asyncio
@pytest.mark.integration
async def test_artifact_source_extension_can_device_upload(
    mock_device_auth,
    async_client: AsyncClient,
    session,
    tmp_path,
    monkeypatch,
):
    from app.core import files as file_storage

    monkeypatch.setattr(file_storage, "UPLOAD_DIR", tmp_path)
    extension_id = f"com.lifelog.capture{uuid.uuid4().hex[:8]}"
    session.add(
        Extension(
            id=extension_id,
            version="1.0.0",
            config={"capabilities": ["artifact_source"]},
        )
    )
    await session.commit()

    response = await async_client.post(
        "/api/v1/files/device-upload",
        data={"source_extension_id": extension_id, "category": "notes"},
        files={"file": ("note.txt", b"Remember this", "text/plain")},
    )

    assert response.status_code == 201
    assert response.json()["source_extension_id"] == extension_id
    assert response.json()["processing_status"] == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_device_upload_rejects_non_artifact_extension(
    mock_device_auth,
    async_client: AsyncClient,
    session,
):
    extension_id = f"com.lifelog.normalizer{uuid.uuid4().hex[:8]}"
    session.add(Extension(id=extension_id, version="1.0.0", config={"capabilities": ["normalizer"]}))
    await session.commit()

    response = await async_client.post(
        "/api/v1/files/device-upload",
        data={"source_extension_id": extension_id},
        files={"file": ("note.txt", b"No", "text/plain")},
    )
    assert response.status_code == 400


@pytest.mark.asyncio
@pytest.mark.integration
async def test_upload_rejects_cross_owner_event_link(async_client: AsyncClient, session, mock_user):
    other_user = User(username="another-owner", hashed_password="x")
    session.add(other_user)
    await session.flush()
    log = RawLog(
        owner_user_id=other_user.id,
        device_id="other-device",
        extension_id="com.test.source",
        payload={},
        payload_hash="other-owner-log",
    )
    session.add(log)
    await session.flush()
    event = Event(
        owner_user_id=other_user.id,
        source_log_id=log.id,
        event_type="note",
        start_time=log.received_at,
        data={},
    )
    session.add(event)
    await session.commit()

    response = await async_client.post(
        "/api/v1/files/upload",
        data={"event_id": str(event.id)},
        files={"file": ("note.txt", b"private link", "text/plain")},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Event not found"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_owned_media_download_supports_range_requests(
    mock_user,
    async_client: AsyncClient,
    tmp_path,
    monkeypatch,
):
    from app.api import files as files_api
    from app.core import files as file_storage

    monkeypatch.setattr(file_storage, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(files_api, "UPLOAD_DIR", tmp_path)
    uploaded = await async_client.post(
        "/api/v1/files/upload",
        files={"file": ("lesson.m4a", b"0123456789", "audio/mp4")},
    )
    assert uploaded.status_code == 201, uploaded.text
    response = await async_client.get(
        f"/api/v1/files/{uploaded.json()['id']}/download",
        headers={"Range": "bytes=3-6"},
    )
    assert response.status_code == 206
    assert response.content == b"3456"
    assert response.headers["content-range"] == "bytes 3-6/10"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_storage_outage_never_reports_file_as_preserved(
    mock_user,
    async_client: AsyncClient,
    monkeypatch,
):
    from app.api import files as files_api

    monkeypatch.setattr(files_api, "create_attachment", AsyncMock(side_effect=OSError("read-only")))
    response = await async_client.post(
        "/api/v1/files/upload",
        files={"file": ("lesson.txt", b"important", "text/plain")},
    )
    assert response.status_code == 503
    assert "not marked preserved" in response.json()["detail"]
