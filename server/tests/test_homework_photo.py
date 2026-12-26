"""One phone upload, two proposed deadlines, separate owner decisions."""

import hashlib
import io
import json
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import ProcessingJob
from app.services.ai import ModelProvidersUnavailable
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.context_assembly import starting_evidence
from app.services.tools import execute_tool
from tests.reader_fixtures import obligation, read_batch
from tests.test_incremental_intelligence import process_pending


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(("resumable", "local"), [(False, False), (True, False), (True, True)])
async def test_one_photo_two_deadlines(
    resumable: bool,
    local: bool,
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
    board = Image.new("RGB", (1300, 350), "white")
    if local:
        vision.side_effect = ModelProvidersUnavailable("Unavailable for this test")
        if not shutil.which("tesseract"):
            monkeypatch.setattr("app.services.local_ocr.recognize_text", AsyncMock(return_value=f"{first}\n{second}"))
        ImageDraw.Draw(board).multiline_text(
            (65, 85), f"{first}\n{second}", fill="black", font=ImageFont.load_default(size=48), spacing=40,
        )
    board.save(image, "PNG")
    base = "/api/v1/captures"
    fields = {"kind": "photo", "captured_at": captured.isoformat(), "timezone": zone}
    if resumable:
        policy = await async_client.put("/api/v1/commitments/reminder-default", json={
            "preset": "previous_evening", "timezone": zone,
        })
        assert policy.status_code == 200
        draft = await async_client.post(base + "/drafts", json={
            **fields, "intent": "user_import", "context_hints": {}, "privacy": {}, "idempotency_key": str(uuid.uuid4()),
        })
        assert draft.status_code == 201, draft.text
        capture_id = draft.json()["capture"]["id"]
        data = image.getvalue()
        uploads = f"{base}/{capture_id}/uploads"
        created = await async_client.post(uploads, json={
            "filename": "board.png", "mime_type": "image/png", "total_bytes": len(data),
            "role": "original", "occurred_at": captured.isoformat(), "metadata": {},
        })
        assert created.status_code == 201, created.text
        upload = f"{uploads}/{created.json()['id']}"
        for chunk in (data[:32], data[32:]):
            offset = (await async_client.get(upload)).json()["received_bytes"]
            part = await async_client.put(upload, content=chunk, headers={
                "Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream",
            })
            assert part.status_code == 200, part.text
        saved = await async_client.post(upload + "/complete")
        assert saved.status_code == 200, saved.text
        assert saved.json()["artifacts"][0]["content_hash"] == hashlib.sha256(data).hexdigest()
    else:
        saved = await async_client.post(
            base, data=fields, files={"files": ("board.png", image.getvalue(), "image/png")},
        )
        assert saved.status_code == 201, saved.text
        capture_id = saved.json()["capture"]["id"]
    job = await session.scalar(select(ProcessingJob).where(ProcessingJob.stage == "content_extraction"))
    await run_artifact_workflow_job(session, job)
    await session.commit()
    vision.assert_awaited_once()
    if local:
        jobs = await process_pending(session)
        assert jobs and all(job.output_refs.get("reason") == "local_ocr" for job in jobs)
    else:
        await read_batch(
            session, obligation(first, "Chemistry lab report", due), obligation(second, "History essay", later)
        )
    question = "What does the board say about Chemistry?"
    evidence = await starting_evidence(session, owner=mock_user.id, area=None, question=question)
    assert any(item.get("capture_id") == capture_id and first in item["content"] for item in evidence)
    await session.commit()  # Release the retrieval lock before a separate Inbox request.
    detail = (await async_client.get(f"{base}/{capture_id}")).json()
    if local:
        assert detail["processing"]["understanding"] == "incomplete"
    assert detail["processing"]["actions"] == "needs_review"
    assert (await async_client.get(base)).json()[0]["processing"]["actions"] == "needs_review"
    assert (await async_client.get(f"/api/v1/inbox?capture_id={uuid.uuid4()}")).json() == []
    inbox = (await async_client.get(f"/api/v1/inbox?capture_id={capture_id}")).json()
    proposals = {
        item["summary"].splitlines()[0]: item
        for item in inbox if item["kind"] == "source_obligation"
    }
    assert set(proposals) == {first, second}
    # The parsed date is visible in the Inbox summary before accept.
    assert f"Due {due}" in proposals[first]["summary"]
    assert proposals[first]["payload"]["due_date"] == due
    assert proposals[first]["payload"]["date_status"] == "resolved"
    assert all(item["capture_id"] == capture_id for item in proposals.values())
    assert (await async_client.get("/api/v1/workload")).json()["items"] == []
    for quote, decision in [(first, "accept"), (second, "reject")]:
        result = await async_client.post(
            f"/api/v1/inbox/{proposals[quote]['id']}/decision", json={"decision": decision}
        )
        assert result.status_code == 200, result.text
        detail = (await async_client.get(f"{base}/{capture_id}")).json()
        assert (detail["processing"]["actions"] == "needs_review") == (quote == first)
    (task,) = (await async_client.get("/api/v1/workload")).json()["items"]
    assert task["title"] == "Chemistry lab report" and task["user_confirmed"]
    assert task["due_date"] == due and task["due_at"] is None and task["deadline_timezone"] == zone
    assert task["source_capture_ids"] == [capture_id]
    result = await execute_tool(session, user_id=mock_user.id, area_id=None, name="list_deadlines", arguments={})
    (deadline,) = result["deadlines"]
    assert deadline["id"] == task["id"] and deadline["due_date"] == due
    await session.commit()
    # An inbox-escalation digest may also be pending (unaccepted sibling
    # due soon); the commitment's own reminder is what this pins.
    notices = [
        notice for notice in (await async_client.get("/api/v1/notifications")).json()
        if notice["commitment_id"] == task["id"]
    ]
    if resumable:
        assert len(notices) == 1
    else:
        # AJ: accepted source deadline gets lead+main pair.
        assert {n["kind"] for n in notices} == {
            "commitment_lead", "commitment_due"}, notices
    if resumable:
        assert task["reminder_default"] == "previous_evening"
        local = datetime.fromisoformat(task["reminder_at"]).astimezone(ZoneInfo(zone))
        assert local.date() == day + timedelta(days=1) and local.hour == 19
        await async_client.post("/api/v1/notifications/clients/register",
            json={"client_id": "ios-test", "client_kind": "phone"})
        assert (await async_client.post(f"/api/v1/notifications/{notices[0]['id']}/delivered",
            json={"client_id": "ios-test", "client_kind": "phone"})).status_code == 200
        assert len((await async_client.get("/api/v1/notifications/schedule")).json()) == 1
    # Delete reports what happened to sourced work; never bare 204.
    deleted = await async_client.delete(f"/api/v1/captures/{capture_id}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted_capture_id"] == str(capture_id)
    # Deleting the photo must not silently delete accepted work: the
    # accepted commitment and its reminder survive, detached from source.
    assert deleted.json()["commitments_preserved"] == 1, deleted.text
    assert deleted.json()["commitments_deleted"] == 0
    remaining = (await async_client.get("/api/v1/workload")).json()["items"]
    assert [item["title"] for item in remaining] == ["Chemistry lab report"]
    # Reminder survives too (pending, or delivered-acked in resumable runs).
    assert len([
        notice for notice in (await async_client.get("/api/v1/notifications/schedule")).json()
        if notice["commitment_id"] == task["id"]
    ]) == (1 if resumable else 2)  # AJ lead+main pair under standard
    assert not await starting_evidence(session, owner=mock_user.id, area=None, question=question)


@pytest.mark.unit
def test_local_text_requires_unambiguous_dated_lines() -> None:
    from app.services.local_ocr import dated_lines

    examples = [
        "Return camera due Friday at 3 PM",
        "Rent not due Friday",
        "If approved due Friday",
        "Flowers due tomorrow or Friday",
        "Prints due 2027-02-31",
        "Bill due Friday unless cancelled",
        "Movie night Friday",
        "A book due Friday at 25:30",
    ]
    items = dated_lines("\n".join(examples), datetime(2026, 12, 23), "America/Vancouver")
    assert items == [(examples[0], "Return camera", "due Friday at 3 PM")]
