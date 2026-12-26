"""Regression tests for Real Calm completeness, calendar awareness, and deadline privacy."""

import json
import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment
from app.models.ingest import Event, RawLog
from app.models.planning import PlanningProfile
from app.services.attention import AttentionLevel, set_attention_settings
from app.services.context import link_target, set_policy
from app.services.mcp_server import compile_context_brief
from app.services.tools import execute_tool
from app.services.workload import current_workload
from scripts.solace_wake import wake
from tests.reader_fixtures import read_batch
from tests.test_return_experience import note


def _pick_daytime_zone(now_utc: datetime) -> str:
    """Pick an IANA timezone where local time is currently morning/midday so today has room."""
    for name in ("UTC", "America/Vancouver", "America/New_York", "Europe/London", "Asia/Tokyo", "Pacific/Auckland"):
        local = now_utc.replace(tzinfo=UTC).astimezone(ZoneInfo(name))
        if 4 <= local.hour <= 16:
            return name
    return "UTC"


async def _make_calendar_event(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    title: str,
    start_utc: datetime,
    end_utc: datetime | None = None,
    all_day: bool = False,
    location: str | None = None,
    cancelled: bool = False,
    status: str | None = None,
    is_superseded: bool = False,
    event_type: str = "calendar",
) -> Event:
    log = RawLog(
        owner_user_id=owner_user_id,
        device_id="test",
        extension_id="calendar",
        payload_hash=uuid.uuid4().hex,
    )
    session.add(log)
    await session.flush()
    data: dict = {"title": title}
    if all_day:
        data["all_day"] = True
    if location:
        data["location"] = location
    if cancelled:
        data["cancelled"] = True
    if status:
        data["status"] = status
    ev = Event(
        owner_user_id=owner_user_id,
        source_log_id=log.id,
        event_type=event_type,
        start_time=start_utc,
        end_time=end_utc,
        data=data,
        is_superseded=is_superseded,
    )
    session.add(ev)
    await session.flush()
    return ev


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_deadlines_blocks_private_and_out_of_area_commitments(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    session.add(mock_user)
    family = LifeArea(user_id=mock_user.id, slug="family", name="Family")
    work = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add_all([family, work])
    await session.flush()

    global_task = Commitment(
        owner_user_id=mock_user.id,
        title="Buy groceries",
        status="planned",
        data={"due_date": "2027-02-01", "deadline_timezone": "UTC"},
    )
    private_task = Commitment(
        owner_user_id=mock_user.id,
        title="Private medical appointment",
        status="planned",
        data={"due_date": "2027-02-01", "deadline_timezone": "UTC"},
    )
    work_only_task = Commitment(
        owner_user_id=mock_user.id,
        title="Confidential salary review",
        status="planned",
        data={"due_date": "2027-02-01", "deadline_timezone": "UTC"},
    )
    family_task = Commitment(
        owner_user_id=mock_user.id,
        title="Book family dinner",
        status="planned",
        data={"due_date": "2027-02-02", "deadline_timezone": "UTC"},
    )
    session.add_all([global_task, private_task, work_only_task, family_task])
    await session.flush()

    await set_policy(session, mock_user.id, "commitment", private_task.id, visibility="private")
    await link_target(session, work.id, "commitment", work_only_task.id)
    await set_policy(
        session,
        mock_user.id,
        "commitment",
        work_only_task.id,
        visibility="selected_areas",
        allowed_area_ids=[work.id],
    )
    await link_target(session, family.id, "commitment", family_task.id)
    await set_policy(
        session,
        mock_user.id,
        "commitment",
        family_task.id,
        visibility="selected_areas",
        allowed_area_ids=[family.id],
    )
    # Also attach a link for private_task into family to verify private beats link
    await link_target(session, family.id, "commitment", private_task.id)
    await session.commit()

    # Whole-life query sees ONLY global_task (not private, not selected_areas)
    whole = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="list_deadlines", arguments={"limit": 10}
    )
    assert [row["title"] for row in whole["deadlines"]] == ["Buy groceries"]
    assert whole["total_matching"] == 1
    assert whole["truncated"] is False

    # Family-scoped query sees ONLY family_task (never private_task or work_only_task)
    fam_res = await execute_tool(
        session, user_id=mock_user.id, area_id=family.id, name="list_deadlines", arguments={"limit": 10}
    )
    assert [row["title"] for row in fam_res["deadlines"]] == ["Book family dinner"]
    assert fam_res["total_matching"] == 1
    assert fam_res["truncated"] is False

    # Release the test session's transaction (execute_tool holds a Postgres
    # advisory xact lock) before driving the same tools via the API client.
    await session.commit()

    # c2: whole-life MCP token sees global + selected_areas commitments
    # (all areas), but never private ones, via lifelog_commitments/brief.
    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Audit Client", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert issued.status_code == 201
    headers = {"Authorization": f"Bearer {issued.json()['token']}"}

    mcp_res = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "lifelog_commitments", "arguments": {"limit": 20}},
        },
    )
    titles = [d["title"] for d in mcp_res.json()["result"]["structuredContent"]["deadlines"]]
    assert set(titles) == {"Buy groceries", "Confidential salary review", "Book family dinner"}

    brief_res = await async_client.get("/api/v1/clients/brief?moment=wake", headers=headers)
    brief_text = json.dumps(brief_res.json())
    assert "Buy groceries" in brief_text
    assert "Private medical" not in brief_text
    assert "Confidential salary" in brief_text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_compile_context_brief_shows_all_today_items_calendar_overflow_privacy_and_off(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    tz_name = _pick_daytime_zone(now)
    zone = ZoneInfo(tz_name)
    local_now = now.replace(tzinfo=UTC).astimezone(zone)
    local_today = local_now.date()

    session.add(PlanningProfile(owner_user_id=mock_user.id, timezone=tz_name))
    work = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add(work)
    await session.flush()

    # 2 overdue + 3 due-today commitments (= 5 urgent commitments) + 2 upcoming commitments
    for idx in range(2):
        session.add(
            Commitment(
                owner_user_id=mock_user.id,
                title=f"Overdue task {idx + 1}",
                status="planned",
                data={"due_date": (local_today - timedelta(days=idx + 1)).isoformat(), "deadline_timezone": tz_name},
            )
        )
    for idx in range(3):
        session.add(
            Commitment(
                owner_user_id=mock_user.id,
                title=f"Due today task {idx + 1}",
                status="planned",
                data={"due_date": local_today.isoformat(), "deadline_timezone": tz_name},
            )
        )
    for idx in range(2):
        session.add(
            Commitment(
                owner_user_id=mock_user.id,
                title=f"Future task {idx + 1}",
                status="planned",
                data={"due_date": (local_today + timedelta(days=5 + idx)).isoformat(), "deadline_timezone": tz_name},
            )
        )

    # 4 remaining calendar events today (5 urgent + 4 calendar = 9 today lines -> overflow cue!)
    for idx in range(4):
        start_local = datetime.combine(local_today, time(min(22, local_now.hour + 1 + idx), 30), tzinfo=zone)
        end_local = start_local + timedelta(minutes=45)
        await _make_calendar_event(
            session,
            owner_user_id=mock_user.id,
            title=f"Meeting {idx + 1}",
            start_utc=start_local.astimezone(UTC).replace(tzinfo=None),
            end_utc=end_local.astimezone(UTC).replace(tzinfo=None),
            location=f"Room {idx + 1}",
        )

    # Cancelled, superseded, and private events must NEVER appear in the
    # whole-life brief; work-only (selected_areas) events DO (c2: whole
    # life = all areas).
    ev_start = (local_now + timedelta(hours=2)).astimezone(UTC).replace(tzinfo=None)
    ev_end = (local_now + timedelta(hours=3)).astimezone(UTC).replace(tzinfo=None)
    await _make_calendar_event(
        session, owner_user_id=mock_user.id, title="Cancelled standup",
        start_utc=ev_start, end_utc=ev_end, cancelled=True,
    )
    await _make_calendar_event(
        session, owner_user_id=mock_user.id, title="Superseded call",
        start_utc=ev_start, end_utc=ev_end, is_superseded=True,
    )
    private_ev = await _make_calendar_event(
        session, owner_user_id=mock_user.id, title="Secret therapy session",
        start_utc=ev_start, end_utc=ev_end,
    )
    await set_policy(session, mock_user.id, "event", private_ev.id, visibility="private")

    work_ev = await _make_calendar_event(
        session, owner_user_id=mock_user.id, title="Restricted board meeting",
        start_utc=ev_start, end_utc=ev_end,
    )
    await link_target(session, work.id, "event", work_ev.id)
    await set_policy(
        session, mock_user.id, "event", work_ev.id, visibility="selected_areas", allowed_area_ids=[work.id]
    )

    # 2 pending global Inbox review items + 1 private-capture Inbox item + 1 area-scoped Inbox item
    # (c2 whole-life counts global + area-scoped = 3; private stays out)
    from app.models.captures import Capture

    private_cap = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="Private diary",
        status="ready",
        captured_at=now,
    )
    session.add(private_cap)
    await session.flush()
    await set_policy(session, mock_user.id, "capture", private_cap.id, visibility="private")

    for idx in range(2):
        session.add(
            ReviewItem(
                user_id=mock_user.id,
                kind="proposed_action",
                source_type="proposed_action",
                source_id=uuid.uuid4(),
                title=f"Confirm item {idx + 1}",
                status="pending",
            )
        )
    session.add(
        ReviewItem(
            user_id=mock_user.id,
            kind="proposed_action",
            source_type="proposed_action",
            source_id=uuid.uuid4(),
            title="Private capture review",
            capture_id=private_cap.id,
            status="pending",
        )
    )
    session.add(
        ReviewItem(
            user_id=mock_user.id,
            kind="proposed_action",
            source_type="proposed_action",
            source_id=uuid.uuid4(),
            title="Work-only review",
            life_area_id=work.id,
            status="pending",
        )
    )
    await session.commit()

    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={"name": "Solace Morning", "scope_all_areas": True, "capabilities": ["read"]},
    )
    assert issued.status_code == 201
    token = issued.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Request brief with explicit timezone (also works when invalid tz falls back to PlanningProfile.timezone!)
    resp = await async_client.get(
        f"/api/v1/clients/brief?moment=wake&timezone={tz_name}&max_chars=8000",
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    brief = resp.json()

    assert brief["timezone"] == tz_name
    assert brief["summary"] == {
        "overdue_count": 2,
        "due_today_count": 3,
        "calendar_today_count": 5,
        "upcoming_count": 2,
        "total_open_commitments": 7,
        "answered_questions_count": 0,
        "pending_inbox_count": 3,
    }
    assert len(brief["calendar_today"]) == 5
    brief_text = json.dumps(brief)
    for title in ("Overdue task 1", "Overdue task 2", "Due today task 1", "Due today task 2", "Due today task 3"):
        assert any(title in line for line in brief["highlights"]), f"Missing {title} in {brief['highlights']}"
    assert "+ 2 more scheduled or due today" in brief["highlights"]
    # AB: pending count is exact metadata, not a loud highlight.
    assert brief["pending_inbox_count"] == 3
    assert not any("waiting for confirmation" in line
                   for line in brief["highlights"])
    assert "+ 2 more upcoming" in brief["highlights"]
    # Privacy & cancellation checks
    for forbidden in ("Cancelled standup", "Superseded call", "Secret therapy session"):
        assert forbidden not in brief_text

    # Solace wake renders all returned highlights cleanly
    rendered = await wake(async_client, token, timezone=tz_name)
    assert rendered is not None
    assert "Overdue task 1" in rendered
    assert "Due today task 3" in rendered
    assert "+ 2 more scheduled or due today" in rendered
    assert "3 items waiting for confirmation in Inbox" in rendered

    # Tight max_chars budget marks truncated=True if commitments/calendar must be trimmed
    from app.models.client_grants import ClientAccessGrant

    grant = await session.get(ClientAccessGrant, uuid.UUID(issued.json()["grant"]["id"]))
    tight = await compile_context_brief(session, grant, moment="wake", max_chars=900, timezone="Invalid/Zone")
    assert tight["timezone"] == tz_name  # safely fell back to PlanningProfile.timezone
    assert tight["truncated"] is True

    # AttentionLevel.OFF returns silent=True with consistent zeroed summary & empty calendar_today
    await set_attention_settings(session, mock_user.id, level=AttentionLevel.OFF)
    await session.commit()
    off_resp = await async_client.get("/api/v1/clients/brief?moment=wake", headers=headers)
    off = off_resp.json()
    assert off["silent"] is True
    assert off["highlights"] == []
    assert off["calendar_today"] == []
    assert off["summary"] == {
        "overdue_count": 0,
        "due_today_count": 0,
        "calendar_today_count": 0,
        "upcoming_count": 0,
        "total_open_commitments": 0,
        "answered_questions_count": 0,
        "pending_inbox_count": 0,
    }


@pytest.mark.asyncio
@pytest.mark.integration
async def test_current_workload_reports_due_today_counts_and_scoped_calendar_today(
    session: AsyncSession, mock_user: User
) -> None:
    session.add(mock_user)
    tz_name = "America/Vancouver"
    zone = ZoneInfo(tz_name)
    # Fixed deterministic reference time: 2026-12-24 10:00 AM Pacific (= 18:00 UTC)
    now_utc = datetime(2026, 12, 24, 18, 0, 0)
    session.add(PlanningProfile(owner_user_id=mock_user.id, timezone=tz_name))
    work = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add(work)
    await session.flush()

    overdue_task = Commitment(
        owner_user_id=mock_user.id,
        title="Submit overdue form",
        status="planned",
        data={"due_date": "2026-12-23", "deadline_timezone": tz_name},
    )
    due_today_date_only = Commitment(
        owner_user_id=mock_user.id,
        title="Return borrowed tripod",
        status="planned",
        data={"due_date": "2026-12-24"},  # inherits PlanningProfile.timezone!
    )
    due_today_timed = Commitment(
        owner_user_id=mock_user.id,
        title="Send holiday invoice",
        status="planned",
        due_at=datetime(2026, 12, 25, 2, 0, 0),  # 2026-12-24 18:00 Pacific!
        data={},
    )
    future_task = Commitment(
        owner_user_id=mock_user.id,
        title="Plan January sprint",
        status="planned",
        data={"due_date": "2026-12-28", "deadline_timezone": tz_name},
    )
    session.add_all([overdue_task, due_today_date_only, due_today_timed, future_task])

    # Calendar events on 2026-12-24 Pacific
    public_start = datetime(2026, 12, 24, 15, 0, tzinfo=zone).astimezone(UTC).replace(tzinfo=None)
    public_end = datetime(2026, 12, 24, 16, 0, tzinfo=zone).astimezone(UTC).replace(tzinfo=None)
    await _make_calendar_event(
        session,
        owner_user_id=mock_user.id,
        title="Dentist checkup",
        start_utc=public_start,
        end_utc=public_end,
        location="Main St Dental",
        event_type="calendar_event",
    )
    # Yesterday's all-day event ending exactly at today's midnight must NOT bleed into today
    y_start = datetime(2026, 12, 23, 0, 0, tzinfo=zone).astimezone(UTC).replace(tzinfo=None)
    y_end = datetime(2026, 12, 24, 0, 0, tzinfo=zone).astimezone(UTC).replace(tzinfo=None)
    await _make_calendar_event(
        session,
        owner_user_id=mock_user.id,
        title="Yesterday festival",
        start_utc=y_start,
        end_utc=y_end,
        all_day=True,
    )
    # Tomorrow's UTC-midnight all-day holiday (Dec 25 00:00Z..Dec 26 00:00Z) must NOT bleed into Dec 24 Pacific!
    await _make_calendar_event(
        session,
        owner_user_id=mock_user.id,
        title="Tomorrow UTC holiday",
        start_utc=datetime(2026, 12, 25, 0, 0, 0),
        end_utc=datetime(2026, 12, 26, 0, 0, 0),
        all_day=True,
    )
    # Cancelled, private, and work-only events
    await _make_calendar_event(
        session,
        owner_user_id=mock_user.id,
        title="Cancelled lunch",
        start_utc=public_start,
        end_utc=public_end,
        status="cancelled",
    )
    private_ev = await _make_calendar_event(
        session,
        owner_user_id=mock_user.id,
        title="Private counseling",
        start_utc=public_start,
        end_utc=public_end,
    )
    await set_policy(session, mock_user.id, "event", private_ev.id, visibility="private")

    work_ev = await _make_calendar_event(
        session,
        owner_user_id=mock_user.id,
        title="Work quarterly review",
        start_utc=public_start,
        end_utc=public_end,
    )
    await link_target(session, work.id, "event", work_ev.id)
    await set_policy(
        session, mock_user.id, "event", work_ev.id, visibility="selected_areas", allowed_area_ids=[work.id]
    )
    await session.commit()

    whole = await current_workload(session, owner_user_id=mock_user.id, now=now_utc)
    by_title = {item["title"]: item for item in whole["items"]}
    assert by_title["Submit overdue form"]["is_overdue"] is True
    assert by_title["Submit overdue form"]["is_due_today"] is False
    assert by_title["Return borrowed tripod"]["is_overdue"] is False
    assert by_title["Return borrowed tripod"]["is_due_today"] is True
    assert by_title["Send holiday invoice"]["is_overdue"] is False
    assert by_title["Send holiday invoice"]["is_due_today"] is True
    assert by_title["Plan January sprint"]["is_overdue"] is False
    assert by_title["Plan January sprint"]["is_due_today"] is False

    assert whole["overdue_count"] == 1
    assert whole["due_today_count"] == 2
    assert whole["total_items"] == 4
    # c2 whole-life calendar includes the selected-area work event.
    assert {ev["title"] for ev in whole["calendar_today"]} == {
        "Dentist checkup", "Work quarterly review"}
    dentist = next(ev for ev in whole["calendar_today"] if ev["title"] == "Dentist checkup")
    assert dentist["location"] == "Main St Dental"

    # Scoped workload sees ONLY work's calendar event (never Dentist checkup or Private counseling)
    scoped = await current_workload(session, owner_user_id=mock_user.id, area_id=work.id, now=now_utc)
    assert [ev["title"] for ev in scoped["calendar_today"]] == ["Work quarterly review"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_question_links_reports_more_questions_count_when_multiple_questions_have_answers(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    q1 = "Where did I put the spare mailbox key?"
    a1 = "The spare mailbox key is in the blue tin."
    q2 = "Who has the cabin keys?"
    a2 = "Nina has the cabin keys."

    await note(async_client, q1)
    await note(async_client, q2)
    await read_batch(session, questions=(q1, q2))
    await note(async_client, a1)
    await note(async_client, a2)
    await read_batch(session, pairs=((q1, a1), (q2, a2)))

    resp = await async_client.get("/api/v1/experience/question-links")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["items"]) == 1
    assert body["more_questions_count"] == 1

    # Keeping the first question immediately reveals the second with more_questions_count == 0
    first = body["items"][0]
    decided = await async_client.post(
        f"/api/v1/experience/question-links/{first['question_id']}",
        json={
            "source_id": first["source_id"],
            "kind": first["kind"],
            "token": first["token"],
            "choice": "keep",
        },
    )
    assert decided.status_code == 200

    next_resp = await async_client.get("/api/v1/experience/question-links")
    next_body = next_resp.json()
    assert len(next_body["items"]) == 1
    assert next_body["items"][0]["question_id"] != first["question_id"]
    assert next_body["more_questions_count"] == 0
