"""FE: official MCP SDK client check (panel R09 objection 2).

EJ's client was hand-rolled spec-shaped JSON-RPC; no official SDK
client had ever connected. This script is that client: it runs under
a Python with the official `mcp` SDK installed (throwaway venv, NOT
a server dependency) and drives a running local LifeLog server over
both transports:

  * Streamable HTTP via mcp.client.streamable_http
  * stdio via mcp.client.stdio spawning scripts/lifelog_mcp.py
    (the Claude Desktop shape)

It initializes, lists tools, calls brief/search/commitments, reads
the life-md resource, and prints a JSON verdict. Exit non-zero on
any failure. The server + grant are the caller's job (synthetic
seed via scripts/mcp_model_eval.py or mcp_agent_eval.py).

Usage:
    python scripts/mcp_sdk_check.py --base-url http://127.0.0.1:8765 \
        --token "$GRANT_TOKEN" --bridge scripts/lifelog_mcp.py
"""

import argparse
import asyncio
import json
import os
import sys
from typing import Any


def _structured(result: Any) -> dict:
    structured = (getattr(result, "structured_content", None)
                  or getattr(result, "structuredContent", None))
    return structured if isinstance(structured, dict) else {}


async def _exercise(session: Any, transport: str) -> dict[str, Any]:
    init = await session.initialize()
    tools = await session.list_tools()
    names = [t.name for t in tools.tools]
    brief = await session.call_tool(
        "lifelog_context_brief", {"moment": "general", "max_chars": 6000})
    brief_data = _structured(brief)
    search = await session.call_tool(
        "lifelog_search", {"query": "quokka", "limit": 5})
    search_data = _structured(search)
    commitments = await session.call_tool(
        "lifelog_commitments", {"limit": 10})
    commitments_data = _structured(commitments)
    resources = await session.list_resources()
    life_md = await session.read_resource("lifelog://life-md")
    life_md_text = "".join(
        getattr(c, "text", "") or "" for c in life_md.contents)
    return {
        "transport": transport,
        "protocol_version": getattr(init, "protocol_version", None)
        or getattr(init, "protocolVersion", None),
        "server_info": {
            "name": (init.server_info or init.serverInfo).name,
            "version": (init.server_info or init.serverInfo).version,
        },
        "instructions_present": bool(init.instructions),
        "tools": names,
        "brief_keys": sorted(brief_data)[:20],
        "brief_epistemics": brief_data.get("epistemics"),
        "search_hits": len(search_data.get("hits") or []),
        "search_retrieval": search_data.get("retrieval"),
        "search_hit_labels": [
            {k: h.get(k) for k in ("provenance", "trust", "confidence")}
            for h in (search_data.get("hits") or [])[:3]],
        "commitments": len(commitments_data.get("deadlines") or []),
        "commitment_labels": [
            {k: d.get(k) for k in ("provenance", "confidence")}
            for d in (commitments_data.get("deadlines") or [])[:3]],
        "resources": [str(r.uri) for r in resources.resources],
        "life_md_chars": len(life_md_text),
        "errors": [name for name, res in (
            ("brief", brief), ("search", search),
            ("commitments", commitments)) if getattr(res, "is_error", None) or getattr(res, "isError", None)],
    }


async def _run(base_url: str, token: str, bridge: str,
               bridge_python: str) -> dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    from mcp.client.streamable_http import streamable_http_client

    verdict: dict[str, Any] = {}
    # SDK v2: auth headers ride a caller-configured httpx2 client.
    import httpx2

    async with httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx2.Timeout(30.0)) as http_client, streamable_http_client(
            f"{base_url.rstrip('/')}/api/v1/mcp",
            http_client=http_client) as streams:
        read, write = streams[0], streams[1]
        async with ClientSession(read, write) as session:
            verdict["http"] = await _exercise(session, "http")
    params = StdioServerParameters(
        command=bridge_python, args=[bridge],
        env={**os.environ, "LIFELOG_URL": base_url,
             "LIFELOG_TOKEN": token})
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        verdict["stdio"] = await _exercise(session, "stdio")
    verdict["ok"] = all(
        not verdict[t]["errors"] and verdict[t]["tools"]
        for t in ("http", "stdio"))
    return verdict


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--bridge", required=True,
                        help="path to scripts/lifelog_mcp.py")
    parser.add_argument(
        "--bridge-python", default=sys.executable,
        help="Python for the stdio bridge (needs httpx; the SDK venv "
             "may not have it -- pass the server venv python)")
    args = parser.parse_args(argv)
    try:
        import mcp  # noqa: F401
    except ImportError:
        parser.error("official mcp SDK not installed in this Python; "
                     "run under a venv with `pip install mcp`")
    verdict = asyncio.run(_run(args.base_url, args.token, args.bridge, args.bridge_python))
    print(json.dumps(verdict, indent=2, default=str))
    return 0 if verdict.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
