"""One phone upload, two proposed deadlines, separate owner decisions."""

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import ProcessingJob
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.tools import execute_tool
from tests.reader_fixtures import obligation, read_batch


@pytest.mark.asyncio
@pytest.mark.integration
async def test_one_photo_two_deadlines(
    session: AsyncSession,
    async_client: AsyncClient,
    mock_user: User,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in ("app.core.files", "app.api.captures", "app.services.artifact_workflow"):
        monkeypatch.setattr(f"{module}.UPLOAD_DIR", tmp_path)
    # Exercise image decoding and the document pipeline. Only vision and interpretation are scripted.
    zone = "America/Vancouver"
    captured = datetime.now(UTC)
    day = captured.astimezone(ZoneInfo(zone)).date()
    due = (day + timedelta(days=2)).isoformat()
    later = (day + timedelta(days=3)).isoformat()
    first = f"Chemistry lab report due {due}."
    second = f"History essay due {later}."
    vision = AsyncMock(return_value=json.dumps({"transcript": f"{first}\n{second}"}))
    monkeypatch.setattr("app.services.artifacts.call_llm", vision)
    image = io.BytesIO()
    Image.new("RGB", (32, 32), "white").save(image, "PNG")
    saved = await async_client.post(
        "/api/v1/captures",
        data={
            "kind": "photo",
            "captured_at": captured.isoformat(),
            "timezone": zone,
        },
        files={"files": ("board.png", image.getvalue(), "image/png")},
    )
    assert saved.status_code == 201, saved.text
    capture_id = saved.json()["capture"]["id"]
    job = await session.scalar(select(ProcessingJob).where(ProcessingJob.stage == "content_extraction"))
    await run_artifact_workflow_job(session, job)
    await session.commit()
    vision.assert_awaited_once()
    await read_batch(
        session, obligation(first, "Chemistry lab report", due), obligation(second, "History essay", later)
    )
    inbox = (await async_client.get("/api/v1/inbox")).json()
    proposals = {item["summary"]: item for item in inbox if item["kind"] == "source_obligation"}
    assert set(proposals) == {first, second}
    assert all(item["capture_id"] == capture_id for item in proposals.values())
    assert (await async_client.get("/api/v1/workload")).json()["items"] == []
    for quote, decision in [(first, "accept"), (second, "reject")]:
        result = await async_client.post(
            f"/api/v1/inbox/{proposals[quote]['id']}/decision", json={"decision": decision}
        )
        assert result.status_code == 200, result.text
    (task,) = (await async_client.get("/api/v1/workload")).json()["items"]
    assert task["title"] == "Chemistry lab report" and task["user_confirmed"]
    assert task["due_date"] == due and task["due_at"] is None and task["deadline_timezone"] == zone
    assert task["source_capture_ids"] == [capture_id]
    result = await execute_tool(session, user_id=mock_user.id, area_id=None, name="list_deadlines", arguments={})
    (deadline,) = result["deadlines"]
    assert deadline["id"] == task["id"] and deadline["due_date"] == due
    await session.commit()
    notices = (await async_client.get("/api/v1/notifications")).json()
    assert len(notices) == 1 and notices[0]["commitment_id"] == task["id"]
    assert (await async_client.delete(f"/api/v1/captures/{capture_id}")).status_code == 204
    assert (await async_client.get("/api/v1/workload")).json()["items"] == []
    assert (await async_client.get("/api/v1/notifications")).json() == []
