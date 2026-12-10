"""Contracts used by the native shared-memory experience."""
import uuid
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import Device, User
from app.models.captures import Capture
from app.models.context import ContextLink, LifeArea, MemoryPolicy
from app.models.processing import TimelineEntry

pytestmark = pytest.mark.integration


async def test_mobile_timeline_respects_area_and_private_evidence(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    area = LifeArea(user_id=mock_user.id, slug="projects", name="Projects")
    session.add(area)
    await session.flush()
    now = datetime(2026, 10, 25, 12)
    entries = [TimelineEntry(owner_user_id=mock_user.id, start_time=now, end_time=now, activity=title)
               for title in ("Global activity", "Project activity", "Private activity")]
    session.add_all(entries)
    await session.flush()
    session.add(ContextLink(life_area_id=area.id, target_type="timeline", target_id=entries[1].id))
    session.add(MemoryPolicy(user_id=mock_user.id, target_type="timeline", target_id=entries[1].id,
                             visibility="selected_areas", allowed_area_ids=[str(area.id)]))
    session.add(MemoryPolicy(user_id=mock_user.id, target_type="timeline", target_id=entries[2].id,
                             visibility="private"))
    await session.commit()
    whole = await async_client.get("/api/v1/timeline")
    assert whole.status_code == 200
    assert [x["activity"] for x in whole.json()] == ["Global activity"]
    scoped = await async_client.get("/api/v1/timeline", params={"area_id": str(area.id)})
    assert scoped.status_code == 200
    assert [x["activity"] for x in scoped.json()] == ["Project activity"]
    hidden = await async_client.get(f"/api/v1/timeline/{entries[2].id}")
    assert hidden.status_code == 404
    unavailable = await async_client.get("/api/v1/timeline", params={"area_id": str(uuid.uuid4())})
    assert unavailable.status_code == 404


@pytest.mark.parametrize("matches", [True, False])
async def test_mobile_pairing_checks_both_account_and_device(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, mock_device_auth: Device, matches: bool,
) -> None:
    if matches:
        mock_device_auth.user_id = mock_user.id
        await session.commit()
    response = await async_client.get("/api/v1/client/identity")
    assert response.status_code == (200 if matches else 403)
    if matches:
        assert response.json()["owner_user_id"] == str(mock_user.id)
    else:
        assert "owner_user_id" not in response.json()


async def test_mobile_capture_exposes_incremental_progress_without_legacy_jobs(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    capture = Capture(user_id=mock_user.id, kind="note", captured_at=datetime(2026, 10, 25),
                      text_content="A project idea", status="ready", classification={
                          "reading": {"status": "completed", "reader": "core.incremental"},
                          "actions": {"status": "completed", "commitment_ids": []},
                      })
    session.add(capture)
    await session.commit()
    response = await async_client.get("/api/v1/captures")
    assert response.status_code == 200
    processing = response.json()[0]["processing"]
    assert processing["preservation"] == "saved"
    assert processing["understanding"] == "completed"
    assert processing["actions"] == "completed"
