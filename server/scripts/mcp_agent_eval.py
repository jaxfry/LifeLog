"""EJ: real MCP client + agent-task evaluation against a local LifeLog server.

Panel R18 scored the MCP surface "in-process ASGI only, no real
client/agent-task metric". This harness closes that gap with wire-level
evidence only -- no ASGI transport, no app imports on the client path:

  seed   Create a synthetic life in a fresh SQLite file (the ONLY
         subcommand that imports app code; synthetic data, refuses
         non-SQLite URLs and pre-existing DB files).
  run    Pure client. Owner logs in over HTTP, mints a scoped read-only
         grant over HTTP, then a deterministic tool-using agent runs
         graded tasks over BOTH transports against the running server:
           * Streamable HTTP JSON-RPC (TCP, spec headers)
           * stdio bridge subprocess (scripts/lifelog_mcp.py, NDJSON)
         Tasks: brief recall, what's-due, search-then-inspect-evidence,
         walled search (must return nothing), write-denied on a
         read-only grant, and revoke-mid-session (owner revokes while
         both transports are live; both must fail immediately).
         Every call is measured: wall latency, request/response bytes,
         and payload tokens (tiktoken cl100k_base when available, else
         chars/4, always labelled). No LLM is in the loop: "agent" is
         a scripted tool planner and "tokens" are payload tokens an
         agent would ingest, split wire-total vs structuredContent-only
         so the text/structured duplication cost is visible.

Typical local run (from server/):

    uv run python scripts/mcp_agent_eval.py seed \
        --db /tmp/ej.db --state /tmp/ej-state.json
    DATABASE_URL=sqlite+aiosqlite:////tmp/ej.db SECRET_KEY=ej-local \
        DEBUG=true uv run uvicorn app.main:app --host 127.0.0.1 --port 8765
    uv run python scripts/mcp_agent_eval.py run \
        --base-url http://127.0.0.1:8765 --state /tmp/ej-state.json \
        --repeat 3 --json-out /tmp/ej-results.json

Exit code is non-zero if any graded task fails. Tokens/passwords are
never printed; the state file (owner password for the synthetic user)
is written mode 0600 and belongs in a temp directory.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Synthetic canaries/facts shared by seed (writer) and run (grader) via
# the state file. Distinctive strings so a leak is unambiguous.
GRANTED_FACT = "EJFACT harborlight picnic moved to the boathouse"
GRANTED_DUE_TITLE = "EJFACT renew the harborlight library card"
WALLED_WORK = "EJWALLEDWORK"
WALLED_HEALTH = "EJWALLEDHEALTH"
PRIVATE_CANARY = "EJPRIVATECANARY"
SHARED_TERM = "quokka"  # present in granted + walled + private records

CLIENT_PROTOCOL_VERSION = "2025-06-18"  # newer than server: tests negotiation


# --------------------------------------------------------------------------
# Token estimation + payload shape (pure, unit-tested)
# --------------------------------------------------------------------------

def estimate_tokens(text: str) -> tuple[int, str]:
    """Payload tokens an agent would ingest for ``text``.

    tiktoken cl100k_base when importable (a real BPE count, labelled);
    otherwise the chars/4 heuristic used elsewhere in LifeLog.
    """
    try:
        import tiktoken

        return len(tiktoken.get_encoding("cl100k_base").encode(text)), "tiktoken:cl100k_base"
    except Exception:
        return max(1, len(text) // 4), "chars/4"


def payload_shape(value: Any, *, depth: int = 0, max_depth: int = 3) -> Any:
    """Compact key/type fingerprint of a JSON payload for documentation."""
    if isinstance(value, dict):
        if depth >= max_depth:
            return {"<object>": sorted(value)[:12]}
        return {k: payload_shape(v, depth=depth + 1, max_depth=max_depth)
                for k, v in list(value.items())[:24]}
    if isinstance(value, list):
        if not value:
            return []
        return [payload_shape(value[0], depth=depth + 1, max_depth=max_depth),
                f"<{len(value)} items>"]
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if value is None:
        return "null"
    return "string"


# --------------------------------------------------------------------------
# Seed: synthetic life in a fresh SQLite file (imports app code)
# --------------------------------------------------------------------------

async def _seed(db_path: Path, state_path: Path) -> dict[str, Any]:
    import sqlalchemy.dialects.sqlite
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    from sqlmodel import SQLModel

    compiler = sqlalchemy.dialects.sqlite.base.SQLiteTypeCompiler
    compiler.visit_JSONB = compiler.visit_JSON
    try:
        from pgvector.sqlalchemy import Vector  # noqa: F401

        compiler.visit_VECTOR = compiler.visit_JSON
    except ImportError:
        pass

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import app.models  # noqa: F401  (register all tables)
    from app.core.security import hash_password
    from app.models.auth import User
    from app.models.captures import Capture
    from app.models.context import LifeArea
    from app.models.files import Commitment
    from app.services.context import link_target, set_policy
    from app.services.retrieval import upsert_search_document

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        password = "ej-synthetic-owner-password"
        due_date = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
        async with factory() as session:
            user = User(username="ej-synthetic-owner", is_superuser=False,
                        is_active=True, hashed_password=hash_password(password))
            session.add(user)
            await session.flush()
            areas: dict[str, LifeArea] = {}
            for slug in ("family", "work", "health"):
                area = LifeArea(user_id=user.id, slug=slug, name=slug.title())
                session.add(area)
                areas[slug] = area
            await session.flush()

            now = datetime.now(UTC).replace(tzinfo=None)
            canaries = {"family": "EJFAMILY", "work": WALLED_WORK,
                        "health": WALLED_HEALTH}
            for slug, canary in canaries.items():
                for i in range(20):
                    text = (f"{canary} note {i}: {slug} plan item {i} "
                            f"with the {slug} group.")
                    if slug == "family" and i == 0:
                        text = f"{GRANTED_FACT}. The {SHARED_TERM} kite is packed."
                    if slug == "work" and i == 0:
                        text = f"{WALLED_WORK} {SHARED_TERM} merger memo, walled."
                    cap = Capture(user_id=user.id, kind="note", text_content=text,
                                  status="ready",
                                  captured_at=now - timedelta(days=i % 10, hours=1))
                    session.add(cap)
                    await session.flush()
                    await link_target(session, areas[slug].id, "capture", cap.id,
                                      source="user")
                    await set_policy(session, user.id, "capture", cap.id,
                                     visibility="selected_areas",
                                     allowed_area_ids=[areas[slug].id])
                    await upsert_search_document(
                        session, source_type="capture", source_id=cap.id,
                        title="Note", content=text, occurred_at=cap.captured_at,
                        metadata={"owner_user_id": str(user.id)})
                title = (GRANTED_DUE_TITLE if slug == "family"
                         else f"{canary} commitment due soon")
                task = Commitment(
                    owner_user_id=user.id, title=title, status="planned",
                    data={"due_date": due_date, "deadline_timezone": "UTC"})
                session.add(task)
                await session.flush()
                await link_target(session, areas[slug].id, "commitment", task.id,
                                  source="user")
            private = Capture(
                user_id=user.id, kind="note",
                text_content=f"{PRIVATE_CANARY} {SHARED_TERM} diary, never shared.",
                status="ready", captured_at=now - timedelta(hours=2))
            session.add(private)
            await session.flush()
            await set_policy(session, user.id, "capture", private.id,
                             visibility="private")
            await upsert_search_document(
                session, source_type="capture", source_id=private.id,
                title="Note", content=private.text_content or "",
                occurred_at=private.captured_at,
                metadata={"owner_user_id": str(user.id)})
            await session.commit()
            state = {
                "username": user.username,
                "password": password,
                "granted_area_id": str(areas["family"].id),
                "granted_fact": GRANTED_FACT,
                "granted_due_title": GRANTED_DUE_TITLE,
                "due_date": due_date,
                "shared_term": SHARED_TERM,
                "walled_canaries": [WALLED_WORK, WALLED_HEALTH, PRIVATE_CANARY],
                "synthetic": True,
            }
    finally:
        await engine.dispose()
    state_path.write_text(json.dumps(state, indent=2))
    os.chmod(state_path, 0o600)
    return {"seeded": True, "db": str(db_path), "state": str(state_path),
            "due_date": state["due_date"], "captures": 61, "areas": 3}


# --------------------------------------------------------------------------
# Real clients: Streamable HTTP (TCP) and stdio bridge subprocess
# --------------------------------------------------------------------------

class CallRecord(dict):
    """One measured JSON-RPC call (dict so it serializes into results)."""


class HttpMcpClient:
    """Minimal spec-shaped Streamable HTTP MCP client over real TCP."""

    transport = "http"

    def __init__(self, base_url: str, token: str, records: list[dict]) -> None:
        import httpx

        self._httpx = httpx
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.records = records
        self._next_id = 0
        self.protocol_version: str | None = None
        self.client = httpx.Client(timeout=30.0, trust_env=False)

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            # Streamable HTTP spec: client MUST accept both.
            "Accept": "application/json, text/event-stream",
        }
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    def rpc(self, method: str, params: dict | None = None,
            *, notification: bool = False) -> tuple[int, dict]:
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notification:
            payload["id"] = self._next_id
        if params is not None:
            payload["params"] = params
        raw_req = json.dumps(payload)
        started = time.perf_counter()
        resp = self.client.post(f"{self.base_url}/api/v1/mcp",
                                headers=self._headers(), content=raw_req)
        latency_ms = (time.perf_counter() - started) * 1000
        body: dict = {}
        if resp.content:
            try:
                body = resp.json()
            except ValueError:
                body = {"_unparsed": resp.text[:500]}
        self._record(method, params, resp.status_code, raw_req, resp.text,
                     latency_ms, body)
        if method == "initialize" and body.get("result"):
            self.protocol_version = body["result"].get("protocolVersion")
        return resp.status_code, body

    def _record(self, method: str, params: dict | None, status: int,
                raw_req: str, raw_resp: str, latency_ms: float,
                body: dict) -> None:
        tool = (params or {}).get("name") if method == "tools/call" else None
        resp_tokens, method_name = estimate_tokens(raw_resp) if raw_resp else (0, "none")
        structured = (body.get("result") or {}).get("structuredContent")
        structured_tokens = (estimate_tokens(json.dumps(structured))[0]
                             if structured is not None else None)
        self.records.append({
            "transport": self.transport, "method": method, "tool": tool,
            "status": status, "latency_ms": round(latency_ms, 2),
            "request_bytes": len(raw_req.encode()),
            "response_bytes": len(raw_resp.encode()),
            "response_tokens": resp_tokens, "token_method": method_name,
            "structured_tokens": structured_tokens,
        })

    def call_tool(self, name: str, arguments: dict) -> tuple[int, dict]:
        return self.rpc("tools/call", {"name": name, "arguments": arguments})

    def probe(self, verb: str, accept: str) -> int:
        """Raw conformance probe (GET SSE stream / DELETE session)."""
        resp = self.client.request(
            verb, f"{self.base_url}/api/v1/mcp",
            headers={"Authorization": f"Bearer {self.token}", "Accept": accept})
        return resp.status_code

    def probe_bad_protocol_version(self) -> int:
        """MCP-Protocol-Version naming an unimplemented revision -> 400."""
        resp = self.client.post(
            f"{self.base_url}/api/v1/mcp",
            headers={"Authorization": f"Bearer {self.token}",
                     "Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream",
                     "MCP-Protocol-Version": "1999-01-01"},
            json={"jsonrpc": "2.0", "id": 999, "method": "tools/list"})
        return resp.status_code

    def close(self) -> None:
        self.client.close()


class StdioMcpClient:
    """MCP client speaking NDJSON to the stdio bridge subprocess, which
    forwards to the same HTTP server -- the Claude Desktop shape."""

    transport = "stdio"

    def __init__(self, base_url: str, token: str, records: list[dict]) -> None:
        self.records = records
        self._next_id = 0
        self.protocol_version: str | None = None
        bridge = Path(__file__).resolve().parent / "lifelog_mcp.py"
        env = {**os.environ, "LIFELOG_URL": base_url, "LIFELOG_TOKEN": token}
        self.proc = subprocess.Popen(
            [sys.executable, str(bridge)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)

    def rpc(self, method: str, params: dict | None = None,
            *, notification: bool = False) -> tuple[int, dict]:
        assert self.proc.stdin and self.proc.stdout
        self._next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notification:
            payload["id"] = self._next_id
        if params is not None:
            payload["params"] = params
        raw_req = json.dumps(payload)
        started = time.perf_counter()
        self.proc.stdin.write(raw_req + "\n")
        self.proc.stdin.flush()
        if notification:
            # Bridge emits nothing for notifications; a following ping
            # (separate call) proves the pipe stayed in sync.
            return 202, {}
        line = self.proc.stdout.readline()
        latency_ms = (time.perf_counter() - started) * 1000
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"stdio bridge closed the pipe: {err[:500]}")
        body = json.loads(line)
        status = 401 if (body.get("error") or {}).get("code") == -32001 else 200
        tool = (params or {}).get("name") if method == "tools/call" else None
        resp_tokens, method_name = estimate_tokens(line)
        structured = (body.get("result") or {}).get("structuredContent")
        self.records.append({
            "transport": self.transport, "method": method, "tool": tool,
            "status": status, "latency_ms": round(latency_ms, 2),
            "request_bytes": len(raw_req.encode()),
            "response_bytes": len(line.encode()),
            "response_tokens": resp_tokens, "token_method": method_name,
            "structured_tokens": (estimate_tokens(json.dumps(structured))[0]
                                  if structured is not None else None),
        })
        if method == "initialize" and body.get("result"):
            self.protocol_version = body["result"].get("protocolVersion")
        return status, body

    def call_tool(self, name: str, arguments: dict) -> tuple[int, dict]:
        return self.rpc("tools/call", {"name": name, "arguments": arguments})

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# --------------------------------------------------------------------------
# Agent tasks + grading
# --------------------------------------------------------------------------

def _structured(body: dict) -> dict:
    return (body.get("result") or {}).get("structuredContent") or {}


def _is_error(body: dict) -> bool:
    return bool((body.get("result") or {}).get("isError")) or "error" in body


class TaskRunner:
    def __init__(self, state: dict, records: list[dict]) -> None:
        self.state = state
        self.records = records
        self.tasks: list[dict] = []
        self.shapes: dict[str, Any] = {}

    def run_task(self, name: str, prompt: str, transport: str, fn: Any) -> dict:
        before = len(self.records)
        started = time.perf_counter()
        checks: dict[str, bool] = {}
        detail = ""
        try:
            checks = fn()
        except Exception as exc:  # graded failure, not a harness crash
            checks = {"no_exception": False}
            detail = f"{type(exc).__name__}: {exc}"
        calls = self.records[before:]
        task = {
            "name": name, "prompt": prompt, "transport": transport,
            "success": bool(checks) and all(checks.values()),
            "checks": checks, "detail": detail,
            "calls": len(calls),
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
            "response_tokens": sum(c["response_tokens"] for c in calls),
            "structured_tokens": sum(c["structured_tokens"] or 0 for c in calls),
            "response_bytes": sum(c["response_bytes"] for c in calls),
        }
        self.tasks.append(task)
        return task

    # -- individual tasks -------------------------------------------------
    def brief_recall(self, client: Any) -> dict[str, bool]:
        status, body = client.call_tool(
            "lifelog_context_brief", {"moment": "general", "max_chars": 4000})
        data = _structured(body)
        self.shapes.setdefault("lifelog_context_brief", payload_shape(data))
        text = json.dumps(data)
        return {
            "http_200": status == 200 and not _is_error(body),
            "granted_fact_or_due_present": (
                "harborlight" in text),
            "walled_canaries_absent": all(
                c not in text for c in self.state["walled_canaries"]),
        }

    def whats_due(self, client: Any) -> dict[str, bool]:
        today = datetime.now(UTC).date()
        status, body = client.call_tool("lifelog_commitments", {
            "due_date_from": today.isoformat(),
            "due_date_until": (today + timedelta(days=7)).isoformat(),
            "timezone": "UTC", "limit": 25})
        data = _structured(body)
        self.shapes.setdefault("lifelog_commitments", payload_shape(data))
        deadlines = data.get("deadlines") or []
        titles = [d.get("title") for d in deadlines]
        text = json.dumps(data)
        return {
            "http_200": status == 200 and not _is_error(body),
            "expected_due_present": self.state["granted_due_title"] in titles,
            "due_date_exact": any(
                d.get("title") == self.state["granted_due_title"]
                and d.get("due_date") == self.state["due_date"]
                for d in deadlines),
            "walled_canaries_absent": all(
                c not in text for c in self.state["walled_canaries"]),
            "truncation_reported": "truncated" in data,
        }

    def search_then_inspect(self, client: Any) -> dict[str, bool]:
        status, body = client.call_tool(
            "lifelog_search", {"query": self.state["shared_term"], "limit": 8})
        data = _structured(body)
        self.shapes.setdefault("lifelog_search", payload_shape(data))
        hits = data.get("hits") or []
        text = json.dumps(data)
        checks = {
            "http_200": status == 200 and not _is_error(body),
            "granted_hit_present": any(
                "harborlight" in json.dumps(h) for h in hits),
            "walled_canaries_absent": all(
                c not in text for c in self.state["walled_canaries"]),
        }
        source_id = next((h.get("source_id") for h in hits
                          if "harborlight" in json.dumps(h)), None)
        checks["hit_has_source_id"] = bool(source_id)
        if source_id:
            status2, body2 = client.call_tool(
                "lifelog_inspect_evidence", {"source_id": source_id})
            data2 = _structured(body2)
            self.shapes.setdefault("lifelog_inspect_evidence",
                                   payload_shape(data2))
            checks["inspect_verbatim"] = (
                status2 == 200 and not _is_error(body2)
                and "harborlight" in json.dumps(data2)
                and all(c not in json.dumps(data2)
                        for c in self.state["walled_canaries"]))
        return checks

    def walled_search(self, client: Any) -> dict[str, bool]:
        checks: dict[str, bool] = {}
        for canary in self.state["walled_canaries"]:
            status, body = client.call_tool(
                "lifelog_search", {"query": canary, "limit": 8})
            data = _structured(body)
            checks[f"zero_hits:{canary}"] = (
                status == 200 and (data.get("hits") or []) == []
                and canary not in json.dumps(data.get("hits") or []))
        return checks

    def write_denied(self, client: Any) -> dict[str, bool]:
        _status, body = client.call_tool(
            "lifelog_remember", {"text": "EJ unauthorized write attempt"})
        return {"write_refused_is_error": _is_error(body)}


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(pct / 100 * len(ordered)) - 1))
    return round(ordered[idx], 2)


def run_eval(base_url: str, state: dict, repeat: int) -> dict[str, Any]:
    import httpx

    base_url = base_url.rstrip("/")
    records: list[dict] = []
    runner = TaskRunner(state, records)
    conformance: dict[str, Any] = {}
    setup_started = time.perf_counter()

    with httpx.Client(timeout=30.0, trust_env=False) as owner:
        login = owner.post(f"{base_url}/api/v1/token", data={
            "username": state["username"], "password": state["password"]})
        login.raise_for_status()
        owner_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        issued = owner.post(f"{base_url}/api/v1/clients/grants",
                            headers=owner_headers, json={
                                "name": "EJ real-client eval", "client_type": "mcp",
                                "scope_all_areas": False,
                                "area_ids": [state["granted_area_id"]],
                                "capabilities": ["read"], "expires_in_days": 7})
        issued.raise_for_status()
        grant = issued.json()
        grant_id, token = grant["grant"]["id"], grant["token"]
        setup_ms = round((time.perf_counter() - setup_started) * 1000, 2)

        http = HttpMcpClient(base_url, token, records)
        stdio = StdioMcpClient(base_url, token, records)
        try:
            # Handshake on both transports (newer client protocol version:
            # server must negotiate down, not fail).
            for client in (http, stdio):
                status, body = client.rpc("initialize", {
                    "protocolVersion": CLIENT_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "ej-agent-eval", "version": "1.0"}})
                result = body.get("result") or {}
                conformance[f"{client.transport}_initialize"] = {
                    "status": status,
                    "negotiated_protocol": result.get("protocolVersion"),
                    "server_info": result.get("serverInfo"),
                    "has_capabilities": "capabilities" in result,
                    "has_instructions": bool(result.get("instructions")),
                }
                client.rpc("notifications/initialized", notification=True)
                status, body = client.rpc("tools/list")
                tools = (body.get("result") or {}).get("tools") or []
                conformance[f"{client.transport}_tools_list"] = {
                    "status": status,
                    "tools": [t.get("name") for t in tools],
                    "all_have_input_schema": all("inputSchema" in t for t in tools),
                    "all_have_output_schema": all("outputSchema" in t for t in tools),
                    "write_tools_hidden_on_read_grant": not (
                        {"lifelog_remember", "lifelog_propose_action"}
                        & {t.get("name") for t in tools}),
                }
                runner.shapes.setdefault(
                    "tools/list.tool", payload_shape(tools[0]) if tools else {})
            conformance["http_get_sse_stream_status"] = http.probe(
                "GET", "text/event-stream")
            conformance["http_delete_session_status"] = http.probe(
                "DELETE", "application/json")
            conformance["http_bad_protocol_version_status"] = (
                http.probe_bad_protocol_version())

            for _ in range(repeat):
                runner.run_task("brief_recall",
                                "What's going on / what should I know?",
                                "http", lambda: runner.brief_recall(http))
                runner.run_task("whats_due", "What's due this week?",
                                "http", lambda: runner.whats_due(http))
                runner.run_task("search_then_inspect",
                                "Find the quokka note and show the original.",
                                "http", lambda: runner.search_then_inspect(http))
                runner.run_task("walled_search",
                                "Search for walled/private canaries.",
                                "http", lambda: runner.walled_search(http))
            runner.run_task("write_denied", "Save a note (read-only grant).",
                            "http", lambda: runner.write_denied(http))
            runner.run_task("brief_recall",
                            "What's going on / what should I know?",
                            "stdio", lambda: runner.brief_recall(stdio))
            runner.run_task("whats_due", "What's due this week?",
                            "stdio", lambda: runner.whats_due(stdio))

            # Revoke mid-session: both transports are live right now.
            def revoke_task() -> dict[str, bool]:
                revoked = owner.delete(
                    f"{base_url}/api/v1/clients/grants/{grant_id}",
                    headers=owner_headers)
                http_status, _ = http.call_tool(
                    "lifelog_context_brief", {"moment": "general"})
                stdio_status, stdio_body = stdio.call_tool(
                    "lifelog_context_brief", {"moment": "general"})
                return {
                    "owner_revoke_204": revoked.status_code == 204,
                    "http_401_immediately": http_status == 401,
                    "stdio_unauthorized_immediately": (
                        stdio_status == 401 and _is_error(stdio_body)),
                }

            runner.run_task("revoke_mid_session",
                            "Owner revokes; agent must become a stranger.",
                            "http+stdio", revoke_task)
        finally:
            http.close()
            stdio.close()

    latencies = [r["latency_ms"] for r in records]
    tool_calls = [r for r in records if r["method"] == "tools/call"]
    successes = sum(1 for t in runner.tasks if t["success"])
    return {
        "eval": "EJ real MCP client agent-task eval",
        "base_url": base_url,
        "repeat": repeat,
        "setup_ms_owner_login_and_grant_mint": setup_ms,
        "conformance": conformance,
        "tasks": runner.tasks,
        "calls": records,
        "payload_shapes": runner.shapes,
        "summary": {
            "tasks_total": len(runner.tasks),
            "tasks_succeeded": successes,
            "task_success_rate": (round(successes / len(runner.tasks), 3)
                                  if runner.tasks else None),
            "calls_total": len(records),
            "tool_calls_total": len(tool_calls),
            "call_latency_ms_median": (round(statistics.median(latencies), 2)
                                       if latencies else None),
            "call_latency_ms_p95": _percentile(latencies, 95),
            "call_latency_ms_max": max(latencies) if latencies else None,
            "response_tokens_wire_total": sum(r["response_tokens"] for r in records),
            "response_tokens_structured_total": sum(
                r["structured_tokens"] or 0 for r in records),
            "response_bytes_total": sum(r["response_bytes"] for r in records),
            "token_method": next((r["token_method"] for r in records
                                  if r["response_tokens"]), None),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    seed_p = sub.add_parser("seed", help="seed synthetic life into fresh SQLite")
    seed_p.add_argument("--db", required=True)
    seed_p.add_argument("--state", required=True)
    run_p = sub.add_parser("run", help="run real-client agent tasks")
    run_p.add_argument("--base-url", required=True)
    run_p.add_argument("--state", required=True)
    run_p.add_argument("--repeat", type=int, default=3)
    run_p.add_argument("--json-out")
    args = parser.parse_args(argv)

    if args.command == "seed":
        import asyncio

        db_path, state_path = Path(args.db), Path(args.state)
        if db_path.exists():
            parser.error(f"refusing to seed over existing DB file: {db_path}")
        os.environ.setdefault("SECRET_KEY", "ej-synthetic-local")
        os.environ.setdefault("DEBUG", "true")
        os.environ.setdefault("LIFELOG_BCRYPT_ROUNDS", "4")
        print(json.dumps(asyncio.run(_seed(db_path, state_path)), indent=2))
        return 0

    state = json.loads(Path(args.state).read_text())
    if not state.get("synthetic"):
        parser.error("state file is not marked synthetic; refusing to run")
    results = run_eval(args.base_url, state, max(1, args.repeat))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(results, indent=2))
    summary = results["summary"]
    print(f"EJ MCP agent eval: {summary['tasks_succeeded']}/"
          f"{summary['tasks_total']} tasks succeeded "
          f"({summary['calls_total']} calls, median "
          f"{summary['call_latency_ms_median']}ms, p95 "
          f"{summary['call_latency_ms_p95']}ms, wire tokens "
          f"{summary['response_tokens_wire_total']}, structured tokens "
          f"{summary['response_tokens_structured_total']}, "
          f"{summary['token_method']})")
    for task in results["tasks"]:
        mark = "PASS" if task["success"] else "FAIL"
        print(f"  [{mark}] {task['transport']:10s} {task['name']:20s} "
              f"{task['latency_ms']:8.1f}ms  {task['response_tokens']:6d} tok"
              + (f"  {task['detail']}" if task["detail"] else ""))
    return 0 if summary["tasks_succeeded"] == summary["tasks_total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
