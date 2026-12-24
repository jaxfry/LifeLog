"""End-to-end tests for deadline accuracy, reminder timing, chat agency, and the scoped MCP server."""

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import UserContext
from app.models.auth import User
from app.models.captures import Capture
from app.models.context import LifeArea
from app.models.files import Commitment, Notification
from app.services import intelligence
from app.services.assistant_context import declare_user_context
from app.services.commitments import parse_reminder_spec, reminder_time
from app.services.context import link_target, set_policy
from app.services.retrieval import upsert_search_document
from app.services.tools import execute_tool
from tests.reader_fixtures import obligation, read_batch
from tests.test_return_experience import note


@pytest.mark.unit
def test_parse_reminder_spec_handles_common_phrases() -> None:
    assert parse_reminder_spec("Remind me the day before") == {"lead_days": 1, "local_hour": 9}
    assert parse_reminder_spec("Ping me the evening before") == {"lead_days": 1, "local_hour": 19}
    assert parse_reminder_spec("Remind me 3 days before it's due") == {"lead_days": 3, "local_hour": 9}
    assert parse_reminder_spec("Notify me two hours before") == {"lead_minutes": 120}
    assert parse_reminder_spec("Remind me a week before") == {"lead_days": 7, "local_hour": 9}
    assert parse_reminder_spec("Remind me 30 minutes before") == {"lead_minutes": 30}
    assert parse_reminder_spec("Just remind me") == {}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_list_deadlines_never_truncates_date_only_commitments(
    session: AsyncSession, mock_user: User
) -> None:
    session.add(mock_user)
    start = datetime(2027, 2, 1)
    session.add(
        Commitment(
            owner_user_id=mock_user.id,
            title="Return borrowed recorder",
            status="planned",
            data={"due_date": "2027-02-02", "deadline_timezone": "UTC"},
        )
    )
    for i in range(35):
        session.add(
            Commitment(
                owner_user_id=mock_user.id,
                title=f"Later timed task {i}",
                status="planned",
                due_at=start + timedelta(days=10 + i),
                data={},
            )
        )
    await session.commit()

    result = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="list_deadlines",
        arguments={"due_from": start, "due_until": start + timedelta(days=3), "limit": 20},
    )
    assert [row["title"] for row in result["deadlines"]] == ["Return borrowed recorder"]
    assert result["truncated"] is False
    assert result["total_matching"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_day_before_reminder_schedules_prior_local_day_and_background_sees_user_context(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    preference = "Whenever I borrow equipment, remind me one day before it is due back."
    await declare_user_context(
        session, owner_user_id=mock_user.id, kind="preference", key="equipment", content=preference
    )
    await session.commit()

    due_date = "2027-01-01"
    text = f"I borrowed Rae's audio recorder. I promised to return it by {due_date}. Remind me the day before."
    await note(async_client, text)
    calls = await read_batch(session, obligation(text, "Return recorder to Rae", due_date, remind=True))

    # Background reader now receives active owner-declared user_context!
    assert any(preference in json.dumps(call.get("user_context", [])) for call in calls)

    tasks = list(await session.scalars(select(Commitment)))
    assert len(tasks) == 1
    alerts = list(await session.scalars(select(Notification).where(Notification.commitment_id == tasks[0].id)))
    assert len(alerts) == 1
    # Due 2027-01-01 in America/Vancouver (PST, UTC-8) -> day before is 2026-12-31 09:00 local = 2026-12-31 17:00 UTC
    expected_utc = (
        datetime(2026, 12, 31, 9, 0, tzinfo=ZoneInfo("America/Vancouver"))
        .astimezone(UTC)
        .replace(tzinfo=None)
    )
    assert alerts[0].scheduled_for == expected_utc
    assert reminder_time(tasks[0]) == expected_utc


@pytest.mark.asyncio
@pytest.mark.integration
async def test_chat_propose_action_stages_and_executes_on_confirmation(
    async_client: AsyncClient,
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commitment = Commitment(
        owner_user_id=mock_user.id,
        title="Return recorder to Rae",
        status="planned",
        data={"due_date": "2027-01-01", "deadline_timezone": "America/Vancouver"},
    )
    session.add(commitment)
    await session.commit()
    await session.refresh(commitment)

    step = 0

    async def scripted(_messages: list, _info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "propose_lifelog_action",
                        {
                            "summary": "Remind me the day before Rae's recorder is due",
                            "action_type": "set_reminder",
                            "action": {
                                "commitment_id": str(commitment.id),
                                "reminder_phrase": "the day before",
                            },
                            "consequential": False,
                        },
                    )
                ]
            )
        return ModelResponse(
            parts=[
                TextPart(
                    "I staged a reminder for the day before Rae's recorder is due [T1]. "
                    "Confirm it below when you're ready."
                )
            ]
        )

    monkeypatch.setattr(intelligence, "_configured_model", lambda *args: (FunctionModel(scripted), "test", "fixture"))
    chat = await async_client.post(
        "/api/v1/ai/chat",
        json={"message": "Remind me the day before Rae's recorder is due.", "timezone": "America/Vancouver"},
    )
    assert chat.status_code == 200, chat.text
    body = chat.json()
    assert len(body["proposed_actions"]) == 1
    proposal = body["proposed_actions"][0]
    assert proposal["action_type"] == "set_reminder"
    assert proposal["status"] == "pending"

    # Nothing mutated yet!
    assert (await session.scalars(select(Notification))).all() == []

    # Owner confirms the staged proposal
    decided = await async_client.post(
        f"/api/v1/inbox/{proposal['review_item_id']}/decision",
        json={"decision": "accept"},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "accepted"

    notices = list(await session.scalars(select(Notification).where(Notification.commitment_id == commitment.id)))
    assert len(notices) == 1
    expected_utc = (
        datetime(2026, 12, 31, 9, 0, tzinfo=ZoneInfo("America/Vancouver"))
        .astimezone(UTC)
        .replace(tzinfo=None)
    )
    assert notices[0].scheduled_for == expected_utc


@pytest.mark.asyncio
@pytest.mark.integration
async def test_fallback_prefers_newest_evidence_over_stale_records() -> None:
    ledger = intelligence.EvidenceLedger()
    ledger.add_source({
        "source_type": "capture",
        "source_id": "old",
        "content": "Projector fan still rattles.",
        "occurred_at": "2026-10-01T10:00:00",
    })
    ledger.add_source({
        "source_type": "capture",
        "source_id": "new",
        "content": "Projector fan is quiet now; felt mask leaks light.",
        "occurred_at": "2026-10-15T10:00:00",
    })
    fallback = intelligence._budget_limited_response(ledger, "usage_limit")
    assert fallback.index("felt mask leaks light") < fallback.index("fan still rattles")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scoped_mcp_server_enforces_privacy_capabilities_and_revocation(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    # Create two Life Areas: Family and Work
    family = LifeArea(user_id=mock_user.id, slug="family", name="Family")
    work = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add_all([family, work])
    await session.flush()

    await declare_user_context(
        session,
        owner_user_id=mock_user.id,
        kind="preference",
        key="tone",
        content="Prefer concise bullet summaries.",
        area_id=family.id,
    )

    fam_cap = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="Junebug said we should print more family photos for the album.",
        status="ready",
        captured_at=datetime(2026, 12, 20, 12, 0),
    )
    work_cap = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="Secret Q4 payroll spreadsheet review is strictly confidential.",
        status="ready",
        captured_at=datetime(2026, 12, 21, 12, 0),
    )
    private_cap = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="Private diary entry never meant for external agents.",
        status="ready",
        captured_at=datetime(2026, 12, 22, 12, 0),
    )
    session.add_all([fam_cap, work_cap, private_cap])
    await session.flush()

    await link_target(session, family.id, "capture", fam_cap.id, source="user")
    await set_policy(
        session, mock_user.id, "capture", fam_cap.id, visibility="selected_areas", allowed_area_ids=[family.id]
    )
    await link_target(session, work.id, "capture", work_cap.id, source="user")
    await set_policy(
        session, mock_user.id, "capture", work_cap.id, visibility="selected_areas", allowed_area_ids=[work.id]
    )
    await set_policy(session, mock_user.id, "capture", private_cap.id, visibility="private")

    for cap in (fam_cap, work_cap, private_cap):
        await upsert_search_document(
            session,
            source_type="capture",
            source_id=cap.id,
            title="Note",
            content=cap.text_content or "",
            occurred_at=cap.captured_at,
            metadata={"owner_user_id": str(mock_user.id)},
        )

    fam_task = Commitment(
        owner_user_id=mock_user.id,
        title="Order photo prints",
        status="planned",
        data={"due_date": "2027-01-10", "deadline_timezone": "UTC"},
    )
    work_task = Commitment(
        owner_user_id=mock_user.id,
        title="Approve payroll",
        status="planned",
        data={"due_date": "2027-01-05", "deadline_timezone": "UTC"},
    )
    session.add_all([fam_task, work_task])
    await session.flush()
    await link_target(session, family.id, "commitment", fam_task.id, source="user")
    await link_target(session, work.id, "commitment", work_task.id, source="user")
    await session.commit()

    # Issue a Family-only read-only MCP grant
    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={
            "name": "Claude Family",
            "client_type": "mcp",
            "scope_all_areas": False,
            "area_ids": [str(family.id)],
            "capabilities": ["read"],
            "expires_in_days": 7,
        },
    )
    assert issued.status_code == 201, issued.text
    grant_id = issued.json()["grant"]["id"]
    token = issued.json()["token"]
    assert token.startswith("llg_")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. MCP initialize & tools/list only advertises read tools
    init = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    assert init.status_code == 200
    assert init.headers["cache-control"] == "private, no-store"
    assert init.json()["result"]["serverInfo"]["name"] == "lifelog"

    listed = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    tool_names = {tool["name"] for tool in listed.json()["result"]["tools"]}
    assert "lifelog_context_brief" in tool_names
    assert "lifelog_search" in tool_names
    assert "lifelog_remember" not in tool_names
    assert "lifelog_propose_action" not in tool_names

    # 2. Ambient brief sees ONLY Family context & commitments, never Work or private!
    brief_resp = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "lifelog_context_brief", "arguments": {"moment": "wake", "max_chars": 3000}},
        },
    )
    brief = brief_resp.json()["result"]["structuredContent"]
    serialized_brief = json.dumps(brief)
    assert "Order photo prints" in serialized_brief
    assert "Junebug" in serialized_brief
    assert "Prefer concise bullet summaries" in serialized_brief
    assert "payroll" not in serialized_brief.casefold()
    assert "private diary" not in serialized_brief.casefold()
    assert brief["budget"]["bytes"] <= 3500

    # 3. Search & inspect_evidence strictly refuse Work & Private records
    search_work = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "lifelog_search", "arguments": {"query": "payroll"}},
        },
    )
    assert search_work.json()["result"]["structuredContent"]["hits"] == []

    inspect_work = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "lifelog_inspect_evidence", "arguments": {"source_id": str(work_cap.id)}},
        },
    )
    assert inspect_work.json()["result"]["isError"] is True

    # 4. Attempt to call a write/propose tool on read-only grant is denied
    denied_write = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "lifelog_remember", "arguments": {"text": "Unauthorized write"}},
        },
    )
    assert denied_write.json()["result"]["isError"] is True

    # 5. Revoke grant -> immediately returns HTTP 401 ("stranger again")
    revoked = await async_client.delete(f"/api/v1/clients/grants/{grant_id}")
    assert revoked.status_code == 204

    after_revoke = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 7, "method": "tools/list"},
    )
    assert after_revoke.status_code == 401


@pytest.mark.asyncio
@pytest.mark.integration
async def test_mcp_capture_and_propose_capabilities_work_and_never_mutate_silently(
    async_client: AsyncClient, session: AsyncSession, mock_user: User
) -> None:
    issued = await async_client.post(
        "/api/v1/clients/grants",
        json={
            "name": "Cursor Assistant",
            "client_type": "mcp",
            "scope_all_areas": True,
            "capabilities": ["read", "capture", "propose"],
            "expires_in_days": 30,
        },
    )
    assert issued.status_code == 201, issued.text
    headers = {"Authorization": f"Bearer {issued.json()['token']}"}

    # Capture a note via MCP
    rem = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "lifelog_remember",
                "arguments": {
                    "text": "Left off implementing the MCP transport bridge.",
                    "intent": "Project checkpoint",
                },
            },
        },
    )
    assert rem.status_code == 200
    remembered = rem.json()["result"]["structuredContent"]
    assert remembered["capture_id"]

    # Immediately searchable via MCP
    found = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "lifelog_search", "arguments": {"query": "MCP transport bridge"}},
        },
    )
    hits = found.json()["result"]["structuredContent"]["hits"]
    assert any(h["source_id"] == remembered["capture_id"] for h in hits)

    # Propose saving a standing preference via MCP (stages in Inbox, does NOT apply yet)
    prop = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "lifelog_propose_action",
                "arguments": {
                    "summary": "Save standing coding project preference",
                    "action_type": "save_user_context",
                    "action": {
                        "kind": "preference",
                        "key": "coding_return",
                        "content": "When I reopen a coding project, remind me of the last failing test.",
                    },
                },
            },
        },
    )
    assert prop.status_code == 200
    review_id = prop.json()["result"]["structuredContent"]["review_item_id"]
    assert (await session.scalars(select(UserContext))).all() == []

    # Owner confirms in Inbox -> now persisted!
    ok = await async_client.post(f"/api/v1/inbox/{review_id}/decision", json={"decision": "accept"})
    assert ok.status_code == 200
    saved_ctx = list(await session.scalars(select(UserContext)))
    assert len(saved_ctx) == 1 and saved_ctx[0].key == "coding_return"

    # Resources read works too
    res_read = await async_client.post(
        "/api/v1/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 13, "method": "resources/read", "params": {"uri": "lifelog://user-context"}},
    )
    assert res_read.status_code == 200
    assert "coding_return" in res_read.json()["result"]["contents"][0]["text"]

    # Usage counter incremented
    grants = (await async_client.get("/api/v1/clients/grants")).json()
    assert grants[0]["use_count"] >= 4 and grants[0]["last_used_at"] is not None
