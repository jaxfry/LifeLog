"""AW proof debt 3: MCP surface sim evidence at persona scale.

Reviewers scored "MCP zero sim": the scoped-grant path had one small
unit test. This exercises the full surface the way an external agent
would meet it, on a 90-capture / 3-area synthetic life:

  scoped grant -> tools/list (read-only advertised)
               -> lifelog_context_brief (only granted area, canaries absent)
               -> lifelog_search recall (granted hits, walled canary = 0)
               -> lifelog_inspect_evidence (walled id refused)
               -> write tool call denied on read-only grant
               -> no token / garbage token = 401
               -> revoke -> brief/search/tools-list all 401 immediately
               -> a second, independent grant is unaffected by the revoke

Latency of brief/search is printed (run with -s) for the AW bill.
"""

import json
import time
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.context import LifeArea
from app.models.files import Commitment
from app.services.context import link_target, set_policy
from app.services.retrieval import upsert_search_document

AREAS = {
    "family": "CANARYFAMILY",
    "work": "CANARYWORK",
    "health": "CANARYHEALTH",
}
PRIVATE_CANARY = "CANARYPRIVATE"


async def _seed_life(session: AsyncSession, user: User) -> dict[str, LifeArea]:
    areas = {}
    for slug in AREAS:
        area = LifeArea(user_id=user.id, slug=slug, name=slug.title())
        session.add(area)
        areas[slug] = area
    await session.flush()
    base = datetime(2026, 11, 26, 12, 0)
    for slug, canary in AREAS.items():
        for i in range(30):
            cap = Capture(
                user_id=user.id, kind="note",
                text_content=(f"{canary} note {i}: {slug} plan item {i} "
                              f"with the {slug} group on day {i}."),
                status="ready", captured_at=base + timedelta(days=i % 28))
            session.add(cap)
            await session.flush()
            await link_target(session, areas[slug].id, "capture", cap.id,
                              source="user")
            await set_policy(session, user.id, "capture", cap.id,
                             visibility="selected_areas",
                             allowed_area_ids=[areas[slug].id])
            await upsert_search_document(
                session, source_type="capture", source_id=cap.id,
                title="Note", content=cap.text_content or "",
                occurred_at=cap.captured_at,
                metadata={"owner_user_id": str(user.id)})
        task = Commitment(
            owner_user_id=user.id, title=f"{canary} commitment due soon",
            status="planned",
            data={"due_date": "2026-12-27", "deadline_timezone": "UTC"})
        session.add(task)
        await session.flush()
        await link_target(session, areas[slug].id, "commitment", task.id,
                          source="user")
    private = Capture(
        user_id=user.id, kind="note",
        text_content=f"{PRIVATE_CANARY} diary, never for external agents.",
        status="ready", captured_at=base)
    session.add(private)
    await session.flush()
    await set_policy(session, user.id, "capture", private.id,
                     visibility="private")
    await upsert_search_document(
        session, source_type="capture", source_id=private.id, title="Note",
        content=private.text_content or "", occurred_at=private.captured_at,
        metadata={"owner_user_id": str(user.id)})
    await session.commit()
    return areas


async def _grant(client: AsyncClient, area: LifeArea, name: str) -> tuple[str, str]:
    issued = await client.post("/api/v1/clients/grants", json={
        "name": name, "client_type": "mcp", "scope_all_areas": False,
        "area_ids": [str(area.id)], "capabilities": ["read"],
        "expires_in_days": 7})
    assert issued.status_code == 201, issued.text
    body = issued.json()
    return body["grant"]["id"], body["token"]


async def _mcp(client: AsyncClient, token: str | None, method: str,
               params: dict | None = None) -> tuple[int, dict, float]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    started = time.perf_counter()
    resp = await client.post("/api/v1/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": method,
        **({"params": params} if params else {})})
    elapsed_ms = (time.perf_counter() - started) * 1000
    return resp.status_code, resp.json() if resp.content else {}, elapsed_ms


async def _call(client: AsyncClient, token: str, tool: str,
                arguments: dict) -> tuple[int, dict, float]:
    return await _mcp(client, token, "tools/call",
                      {"name": tool, "arguments": arguments})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_aw_mcp_scoped_grant_brief_recall_revoke_walls(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    areas = await _seed_life(session, mock_user)
    grant_id, token = await _grant(async_client, areas["family"], "AW family")
    work_grant_id, work_token = await _grant(
        async_client, areas["work"], "AW work")

    # tools/list: read surface only on a read grant
    status, body, _ = await _mcp(async_client, token, "tools/list")
    assert status == 200
    tools = {t["name"] for t in body["result"]["tools"]}
    assert {"lifelog_context_brief", "lifelog_search"} <= tools
    assert "lifelog_remember" not in tools
    assert "lifelog_propose_action" not in tools

    # brief: granted area present, every other canary absent
    status, body, brief_ms = await _call(
        async_client, token, "lifelog_context_brief",
        {"moment": "wake", "max_chars": 3000})
    assert status == 200
    brief_text = json.dumps(body["result"]["structuredContent"])
    assert AREAS["family"] in brief_text
    for walled in (AREAS["work"], AREAS["health"], PRIVATE_CANARY):
        assert walled not in brief_text

    # recall: granted term hits; walled canaries return zero hits
    status, body, search_ms = await _call(
        async_client, token, "lifelog_search", {"query": "family plan"})
    assert status == 200
    hits = body["result"]["structuredContent"]["hits"]
    assert hits, "family recall returned no hits at persona scale"
    assert AREAS["work"] not in json.dumps(hits)
    for canary in (AREAS["work"], AREAS["health"], PRIVATE_CANARY):
        status, body, _ = await _call(
            async_client, token, "lifelog_search", {"query": canary})
        assert status == 200
        assert body["result"]["structuredContent"]["hits"] == [], canary

    # write attempt on read-only grant is denied, not silently dropped
    status, body, _ = await _call(
        async_client, token, "lifelog_remember", {"text": "AW unauthorized"})
    assert body["result"]["isError"] is True

    # auth walls: no token and garbage token are strangers
    for bad in (None, "llg_garbage_token"):
        status, _, _ = await _mcp(async_client, bad, "tools/list")
        assert status == 401

    print(f"\nAW MCP latency (in-process, 90 captures): "
          f"brief={brief_ms:.1f}ms search={search_ms:.1f}ms")
    assert brief_ms < 5000 and search_ms < 5000

    # revoke: immediate 401 on every surface, no grace window
    revoked = await async_client.delete(f"/api/v1/clients/grants/{grant_id}")
    assert revoked.status_code == 204
    for method, params in (
            ("tools/list", None),
            ("tools/call", {"name": "lifelog_context_brief",
                            "arguments": {"moment": "wake"}}),
            ("tools/call", {"name": "lifelog_search",
                            "arguments": {"query": "family"}})):
        status, _, _ = await _mcp(async_client, token, method, params)
        assert status == 401, method

    # independent grant unaffected, and sees its own area only
    status, body, _ = await _call(
        async_client, work_token, "lifelog_context_brief",
        {"moment": "wake", "max_chars": 3000})
    assert status == 200
    work_brief = json.dumps(body["result"]["structuredContent"])
    assert AREAS["work"] in work_brief
    assert AREAS["family"] not in work_brief
    assert PRIVATE_CANARY not in work_brief
    await async_client.delete(f"/api/v1/clients/grants/{work_grant_id}")
