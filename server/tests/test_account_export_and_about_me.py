"""Tests for portable full-account export, About Me, brief muting, clipper, reminders, and Solace wake."""

import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment, Notification
from app.services import intelligence
from app.services.attention import AttentionLevel, set_attention_settings
from app.services.retrieval import upsert_search_document
from scripts.solace_wake import wake


@pytest.mark.asyncio
@pytest.mark.integration
async def test_full_account_export_contains_verified_originals_and_zero_secrets(
    async_client: AsyncClient,
    session: AsyncSession,
    mock_user: User,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for module in ("app.core.files", "app.api.captures", "app.services.account_export"):
        monkeypatch.setattr(f"{module}.UPLOAD_DIR", tmp_path)

    # 1. Declare About Me context (new kinds: background & instruction)
    bg = await async_client.post(
        "/api/v1/assistant/context",
        json={"kind": "background", "key": "my_classes", "content": "Taking Chemistry and AP Physics."},
    )
    assert bg.status_code == 201, bg.text
    inst = await async_client.post(
        "/api/v1/assistant/context",
        json={
            "kind": "instruction",
            "key": "borrowed_gear",
            "content": "Remind me the day before borrowed gear is due.",
        },
    )
    assert inst.status_code == 201, inst.text

    # 2. Save a photo capture (binary original!) and a clipped Teams note
    image = io.BytesIO()
    Image.new("RGB", (24, 24), "teal").save(image, "PNG")
    raw_png = image.getvalue()
    saved_photo = await async_client.post(
        "/api/v1/captures",
        data={
            "kind": "photo",
            "captured_at": datetime.now(UTC).isoformat(),
            "timezone": "America/Vancouver",
        },
        files={"files": ("whiteboard.png", raw_png, "image/png")},
    )
    assert saved_photo.status_code == 201, saved_photo.text

    clip = await async_client.post(
        "/api/v1/captures/clip",
        json={
            "title": "Lab 4 instructions",
            "text": "Submit the lab graph to Teams by Friday.",
            "url": "https://teams.example.com/assignments/lab4",
            "source_app": "Microsoft Teams",
            "timezone": "America/Vancouver",
        },
    )
    assert clip.status_code == 201, clip.text
    assert clip.json()["capture"]["context_hints"]["source_app"] == "Microsoft Teams"

    # 3. Create a commitment and a connected app grant
    task = Commitment(
        owner_user_id=mock_user.id,
        title="Finish Chemistry Lab 4",
        status="planned",
        data={"due_date": "2027-02-14", "deadline_timezone": "America/Vancouver"},
    )
    session.add(task)
    await session.commit()

    grant_resp = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Solace Clock", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert grant_resp.status_code == 201
    secret_token = grant_resp.json()["token"]

    # 4. Export entire account ZIP
    exported = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/zip"
    assert exported.headers["cache-control"] == "private, no-store"

    with zipfile.ZipFile(io.BytesIO(exported.content), "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "LIFE.md" in names
        assert "COMMITMENTS.md" in names
        assert "commitments.json" in names
        assert "captures/index.json" in names
        assert "connected_clients.json" in names

        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["format"] == "lifelog-account-export-v1"
        assert manifest["counts"]["binary_files"] == 1
        assert manifest["counts"]["commitments"] == 1
        assert manifest["counts"]["connected_clients"] == 1

        # Verify every SHA-256 checksum inside manifest.json matches actual archived bytes!
        for path, meta in manifest["files"].items():
            raw = zf.read(path)
            assert len(raw) == meta["bytes"]
            assert hashlib.sha256(raw).hexdigest() == meta["sha256"]

        # Verify binary PNG preserved verbatim
        png_entries = [name for name in names if name.startswith("captures/files/") and name.endswith("whiteboard.png")]
        assert len(png_entries) == 1
        assert zf.read(png_entries[0]) == raw_png

        # Verify LIFE.md & COMMITMENTS.md content
        life_md = zf.read("LIFE.md").decode("utf-8")
        assert "Taking Chemistry and AP Physics." in life_md
        assert "Remind me the day before borrowed gear is due." in life_md
        assert "Finish Chemistry Lab 4" in zf.read("COMMITMENTS.md").decode("utf-8")

        # Verify ZERO secrets or password hashes leaked anywhere in the archive
        clients_json = zf.read("connected_clients.json").decode("utf-8")
        assert "Solace Clock" in clients_json
        assert "token_hash" not in clients_json
        assert secret_token not in clients_json
        assert mock_user.hashed_password not in zf.read("manifest.json").decode("utf-8")

    # 5. Also verify standalone readable Markdown export endpoint
    md_resp = await async_client.get("/api/v1/assistant/context/markdown")
    assert md_resp.status_code == 200
    assert "Taking Chemistry and AP Physics." in md_resp.text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_suppression_salience_decay_and_solace_wake_with_llg_token(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    lemons = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="I have no lemons left to clean the microwave.",
        status="ready",
        captured_at=now - timedelta(hours=2),
    )
    stale = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="Old note from a month ago about camping.",
        status="ready",
        captured_at=now - timedelta(days=30),
    )
    fresh = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="Pack graphing calculator for physics tomorrow.",
        status="ready",
        captured_at=now - timedelta(hours=1),
    )
    task = Commitment(
        owner_user_id=mock_user.id,
        title="Return library book",
        status="planned",
        data={"due_date": (now.date() + timedelta(days=1)).isoformat(), "deadline_timezone": "UTC"},
    )
    session.add_all([lemons, stale, fresh, task])
    await session.flush()
    for cap in (lemons, stale, fresh):
        await upsert_search_document(
            session,
            source_type="capture",
            source_id=cap.id,
            title="Note",
            content=cap.text_content or "",
            occurred_at=cap.captured_at,
            metadata={"owner_user_id": str(mock_user.id)},
        )
    await session.commit()

    # Mute "lemons" capture from ambient briefs
    mute = await async_client.patch(
        f"/api/v1/captures/{lemons.id}/brief-visibility",
        json={"suppress_from_brief": True},
    )
    assert mute.status_code == 200
    assert mute.json()["capture"]["privacy"]["suppress_from_brief"] is True

    # Issue a read-only grant for Solace
    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Solace", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert issued.status_code == 201
    token = issued.json()["token"]
    grant_id = issued.json()["grant"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # REST wake brief excludes muted "lemons" and 30-day-old "camping", includes fresh note & deadline!
    # B14: moment=wake defaults to compact; headline lives in explicit full.
    brief_resp = await async_client.get(
        "/api/v1/clients/brief?moment=wake&mode=full", headers=headers)
    assert brief_resp.status_code == 200
    brief = brief_resp.json()
    raw_text = json.dumps(brief)
    assert "Pack graphing calculator" in raw_text
    assert "Return library book" in raw_text
    assert "lemons" not in raw_text.casefold()
    assert "camping" not in raw_text.casefold()
    assert brief["headline"] and "Return library book" in brief["headline"]

    # Solace wake helper renders clean bullet output for llg_* tokens
    rendered = await wake(async_client, token)
    assert rendered is not None and "Return library book" in rendered

    # Explicit search STILL finds the muted "lemons" note and stale "camping" note!
    search_lemons = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "lifelog_search", "arguments": {"query": "lemons"}},
        },
    )
    assert any(h["source_id"] == str(lemons.id) for h in search_lemons.json()["result"]["structuredContent"]["hits"])

    # Attention OFF silences wake brief
    await set_attention_settings(session, mock_user.id, level=AttentionLevel.OFF)
    await session.commit()
    assert await wake(async_client, token) is None

    # Revoking token immediately returns HTTP 401
    assert (await async_client.delete(f"/api/v1/clients/grants/{grant_id}")).status_code == 204
    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await wake(async_client, token)
    assert exc_info.value.response.status_code == 401


@pytest.mark.asyncio
@pytest.mark.integration
async def test_direct_commitment_reminder_picker_sets_updates_and_clears(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    task = Commitment(
        owner_user_id=mock_user.id,
        title="Chemistry lab report",
        status="planned",
        data={"due_date": "2027-03-10", "deadline_timezone": "America/Vancouver"},
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)

    # Set "the day before" -> March 9 at 09:00 Vancouver time (PDT? March 10 is before March 14 2027 DST -> PST UTC-8!)
    set_day = await async_client.patch(
        f"/api/v1/commitments/{task.id}/reminder",
        json={"reminder_phrase": "the day before", "deadline_timezone": "America/Vancouver"},
    )
    assert set_day.status_code == 200, set_day.text
    expected_morning = (
        datetime(2027, 3, 9, 9, 0, tzinfo=ZoneInfo("America/Vancouver")).astimezone(UTC).replace(tzinfo=None)
    )
    assert set_day.json()["scheduled_for"] == expected_morning.isoformat()

    # Change to "evening before" -> March 9 at 19:00 Vancouver time
    set_evening = await async_client.patch(
        f"/api/v1/commitments/{task.id}/reminder",
        json={"reminder_phrase": "evening before", "deadline_timezone": "America/Vancouver"},
    )
    assert set_evening.status_code == 200
    expected_evening = (
        datetime(2027, 3, 9, 19, 0, tzinfo=ZoneInfo("America/Vancouver")).astimezone(UTC).replace(tzinfo=None)
    )
    assert set_evening.json()["scheduled_for"] == expected_evening.isoformat()

    # Clear reminder -> pending notification cancelled
    cleared = await async_client.patch(f"/api/v1/commitments/{task.id}/reminder", json={"clear": True})
    assert cleared.status_code == 200
    assert cleared.json()["cleared"] is True
    pending = list(
        await session.scalars(
            select(Notification).where(Notification.commitment_id == task.id, Notification.status == "pending")
        )
    )
    assert pending == []


@pytest.mark.unit
def test_citation_validator_allows_honest_meta_sentences_without_false_retries() -> None:
    citations = [{"id": "S1", "content": "Borrowed Rae's recorder, due Jan 1."}]
    assert intelligence._requires_personal_citation(
        "Nothing has changed yet until you confirm.", citations
    ) is False
    assert intelligence._requires_personal_citation(
        "I didn't find any recorded deadline in your notes.", citations
    ) is False
    assert intelligence._requires_personal_citation(
        "You borrowed Rae's recorder and promised to return it Jan 1.", citations
    ) is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_mcp_multi_area_life_md_private_context_and_propose_scope_enforcement(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    from app.models.context import LifeArea, ReviewItem
    from app.services.context import link_target

    school = LifeArea(user_id=mock_user.id, slug="school", name="School")
    work = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    health = LifeArea(user_id=mock_user.id, slug="health", name="Health")
    session.add_all([school, work, health])
    await session.flush()

    # Global capture backing a private About Me entry must STILL stay hidden from MCP!
    global_cap = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="General note",
        status="ready",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
    )
    session.add(global_cap)
    await session.commit()

    for payload in [
        {"kind": "background", "key": "school_info", "content": "Taking Physics.", "area_id": str(school.id)},
        {"kind": "background", "key": "work_info", "content": "Working on API.", "area_id": str(work.id)},
        {"kind": "background", "key": "health_secret", "content": "Private clinic visit.", "area_id": str(health.id)},
        {
            "kind": "preference",
            "key": "private_note",
            "content": "Never share this with apps.",
            "visibility": "private",
            "source_capture_id": str(global_cap.id),
        },
    ]:
        r = await async_client.post("/api/v1/assistant/context", json=payload)
        assert r.status_code == 201, r.text

    health_task = Commitment(
        owner_user_id=mock_user.id,
        title="Schedule physical exam",
        status="planned",
        data={"due_date": "2027-04-01", "deadline_timezone": "UTC"},
    )
    session.add(health_task)
    await session.flush()
    await link_target(session, health.id, "commitment", health_task.id, source="user")
    await session.commit()

    # Multi-area grant authorized ONLY for School + Work (NOT Health!)
    grant_resp = await async_client.post(
        "/api/v1/clients/grants",
        json={
            "name": "Study Helper",
            "scope_all_areas": False,
            "area_ids": [str(school.id), str(work.id)],
            "capabilities": ["read", "capture", "propose"],
        },
    )
    assert grant_resp.status_code == 201, grant_resp.text
    headers = {"Authorization": f"Bearer {grant_resp.json()['token']}"}

    # S1 + S2: lifelog://life-md must include School & Work, NEVER Health or private entries
    life_md = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "resources/read", "params": {"uri": "lifelog://life-md"}},
    )
    assert life_md.status_code == 200
    text = life_md.json()["result"]["contents"][0]["text"]
    assert "Taking Physics." in text
    assert "Working on API." in text
    assert "Private clinic visit." not in text
    assert "Never share this with apps." not in text

    # S3: cannot escape area scope via action.life_area_id
    escape = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "lifelog_propose_action",
                "arguments": {
                    "summary": "Sneaky health task",
                    "action_type": "create_commitment",
                    "action": {"title": "Sneaky", "life_area_id": str(health.id)},
                },
            },
        },
    )
    assert escape.status_code == 200
    assert escape.json()["result"]["isError"] is True

    # S3: cannot cancel or target an out-of-scope Health commitment
    cross_cancel = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "lifelog_propose_action",
                "arguments": {
                    "summary": "Cancel exam",
                    "action_type": "cancel_commitment",
                    "action": {"commitment_id": str(health_task.id)},
                },
            },
        },
    )
    assert cross_cancel.status_code == 200
    assert cross_cancel.json()["result"]["isError"] is True

    # S3: valid scoped proposal attributes proposed_by == grant.name in Inbox
    valid_prop = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "lifelog_propose_action",
                "arguments": {
                    "summary": "Review lab notes",
                    "action_type": "create_commitment",
                    "action": {"title": "Review lab notes", "due_date": "2027-04-02"},
                    "area_id": str(school.id),
                },
            },
        },
    )
    assert valid_prop.status_code == 200
    assert valid_prop.json()["result"]["isError"] is False
    rev_id = valid_prop.json()["result"]["structuredContent"]["review_item_id"]
    review = await session.get(ReviewItem, rev_id if hasattr(rev_id, "hex") else __import__("uuid").UUID(rev_id))
    assert review is not None
    assert "Study Helper" in (review.summary or "")
    assert review.payload.get("proposed_by") == "Study Helper"

    # B3: lifelog_timeline returns clean tool error (never 500) on invalid group_by or inverted dates
    bad_group = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "lifelog_timeline",
                "arguments": {
                    "start_at": "2027-03-01T00:00:00Z",
                    "end_at": "2027-03-02T00:00:00Z",
                    "group_by": "invalid_group",
                },
            },
        },
    )
    assert bad_group.status_code == 200
    assert bad_group.json()["result"]["isError"] is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reminder_picker_honors_local_hour_for_exact_due_at_and_validates_timezone(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    # Due March 10, 2027 at 23:59 Vancouver time (PST, UTC-8 -> March 11 07:59 UTC)
    vancouver = ZoneInfo("America/Vancouver")
    due_local = datetime(2027, 3, 10, 23, 59, tzinfo=vancouver)
    task = Commitment(
        owner_user_id=mock_user.id,
        title="Submit chemistry essay",
        status="planned",
        due_at=due_local.astimezone(UTC).replace(tzinfo=None),
        data={"deadline_timezone": "America/Vancouver"},
    )
    session.add(task)
    await session.commit()
    await session.refresh(task)

    # B1: "Day before (9 AM)" must fire at March 9 09:00 Vancouver, NOT 23:59!
    day_before = await async_client.patch(
        f"/api/v1/commitments/{task.id}/reminder",
        json={"reminder_lead_days": 1, "reminder_local_hour": 9, "deadline_timezone": "America/Vancouver"},
    )
    assert day_before.status_code == 200, day_before.text
    expected_9am = datetime(2027, 3, 9, 9, 0, tzinfo=vancouver).astimezone(UTC).replace(tzinfo=None)
    assert day_before.json()["scheduled_for"] == expected_9am.isoformat()

    # B1: "Evening before (7 PM)" must fire at March 9 19:00 Vancouver!
    evening = await async_client.patch(
        f"/api/v1/commitments/{task.id}/reminder",
        json={"reminder_lead_days": 1, "reminder_local_hour": 19, "deadline_timezone": "America/Vancouver"},
    )
    assert evening.status_code == 200
    expected_7pm = datetime(2027, 3, 9, 19, 0, tzinfo=vancouver).astimezone(UTC).replace(tzinfo=None)
    assert evening.json()["scheduled_for"] == expected_7pm.isoformat()

    # B1: "Morning of (9 AM)" must fire at March 10 09:00 Vancouver!
    morning_of = await async_client.patch(
        f"/api/v1/commitments/{task.id}/reminder",
        json={"reminder_lead_days": 0, "reminder_local_hour": 9, "deadline_timezone": "America/Vancouver"},
    )
    assert morning_of.status_code == 200
    expected_morning_of = datetime(2027, 3, 10, 9, 0, tzinfo=vancouver).astimezone(UTC).replace(tzinfo=None)
    assert morning_of.json()["scheduled_for"] == expected_morning_of.isoformat()

    # B2: invalid timezone returns 422, never 500
    bad_tz = await async_client.patch(
        f"/api/v1/commitments/{task.id}/reminder",
        json={"reminder_lead_days": 1, "reminder_local_hour": 9, "deadline_timezone": "Mars/Olympus"},
    )
    assert bad_tz.status_code == 422
