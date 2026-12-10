import uuid
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import Response
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, ProcessingJob
from app.models.intelligence import DirtyScope
from app.services.incremental import queue_mature_scopes, record_evidence_change
from app.services.jobs import refresh_capture_status

pytestmark = pytest.mark.integration


async def test_failed_interpretation_is_visible_and_retry_creates_fresh_work(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(settings, "INTELLIGENCE_QUIET_SECONDS", 0)
    monkeypatch.setattr(app.state, "arq_pool", AsyncMock(), raising=False)
    session.add(mock_user)
    capture = Capture(user_id=mock_user.id, kind="note", text_content="I need to write the report.",
                      captured_at=datetime(2026, 10, 25), status="ready",
                      classification={"reading": {"status": "pending"}})
    session.add(capture)
    await session.flush()
    await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=capture.id,
                                 occurred_at=capture.captured_at)
    await queue_mature_scopes(session)
    job = (await session.execute(select(ProcessingJob))).scalars().one()
    job.status, job.attempts, job.error_type = "failed", 5, "UsageLimitExceeded"
    session.add(job)
    await session.commit()
    detail = await async_client.get(f"/api/v1/captures/{capture.id}")
    assert detail.json()["processing"]["understanding"] == "failed"
    listing = await async_client.get("/api/v1/captures")
    assert listing.json()[0]["processing"]["understanding"] == "failed"
    retry = await async_client.post(f"/api/v1/captures/{capture.id}/retry")
    assert retry.status_code == 200, retry.text
    assert retry.json()["processing"]["understanding"] == "pending"
    assert len((await session.execute(select(DirtyScope))).scalars().all()) == 2
    await async_client.post(f"/api/v1/captures/{capture.id}/retry")
    assert len((await session.execute(select(DirtyScope))).scalars().all()) == 2
    assert (await session.execute(select(ProcessingJob).where(ProcessingJob.id == job.id))).scalar_one().attempts == 5


async def test_capture_waits_for_all_fanout_units(session: AsyncSession, mock_user: User) -> None:
    session.add(mock_user)
    capture = Capture(user_id=mock_user.id, kind="file", captured_at=datetime(2026, 10, 25))
    session.add(capture)
    await session.flush()
    target = uuid.uuid4()
    for work_key, status in (("page:1", "completed"), ("page:2", "pending")):
        session.add(ProcessingJob(capture_id=capture.id, target_type="file_attachment", target_id=target,
                                  stage="content_extraction", work_key=work_key, status=status, processor="test"))
    await session.flush()
    await refresh_capture_status(session, capture.id)
    assert capture.status == "processing"


@pytest.mark.parametrize("db_ok,redis_ok", [(False, True), (True, False), (True, True)])
async def test_readiness_http_status_matches_dependencies(
    monkeypatch: pytest.MonkeyPatch, db_ok: bool, redis_ok: bool,
) -> None:
    from app.api.health import readiness

    session = AsyncMock()
    if not db_ok:
        session.execute.side_effect = RuntimeError("database unavailable")
    redis = AsyncMock()
    if not redis_ok:
        redis.ping.side_effect = ConnectionError("redis unavailable")
    monkeypatch.setattr("redis.asyncio.from_url", lambda *args, **kwargs: redis)
    monkeypatch.setattr("app.api.health.storage_readiness", lambda: {"status": "ok"})
    response = Response()
    result = await readiness(response, session)
    assert response.status_code == (200 if db_ok and redis_ok else 503)
    assert result["status"] == ("ready" if db_ok and redis_ok else "degraded")
    redis.aclose.assert_awaited_once()
