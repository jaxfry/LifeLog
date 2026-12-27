"""Thin stdio-to-HTTP bridge for LifeLog's scoped MCP server.

Use with Claude Desktop, Cursor, or any stdio-only MCP host:
    LIFELOG_URL=http://127.0.0.1:8000 LIFELOG_TOKEN=llg_... uv run scripts/lifelog_mcp.py

HTTP-native MCP hosts can point directly at ``POST $LIFELOG_URL/api/v1/mcp`` with
``Authorization: Bearer $LIFELOG_TOKEN``.
"""

import json
import os
import sys

import httpx


def _validate_target(url: httpx.URL, token: str | None) -> str:
    if not token or not token.startswith("llg_"):
        sys.exit("Set LIFELOG_TOKEN to an active LifeLog client grant (llg_...).")
    if url.scheme != "https" and not (
        url.scheme == "http" and url.host in {"127.0.0.1", "localhost", "::1"}
    ):
        sys.exit("Use HTTPS or a local loopback LifeLog URL.")
    return token


def main() -> int:
    url = httpx.URL(os.getenv("LIFELOG_URL", "http://127.0.0.1:8000").rstrip("/"))
    token = _validate_target(url, os.getenv("LIFELOG_TOKEN"))
    endpoint = f"{url}/api/v1/mcp"
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    with httpx.Client(timeout=30.0, trust_env=False) as client:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                sys.stdout.write(
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": "Parse error"},
                        }
                    )
                    + "\n"
                )
                sys.stdout.flush()
                continue
            try:
                response = client.post(endpoint, headers=headers, json=message)
                if response.status_code == 202 or not response.content:
                    continue
                if response.status_code == 401:
                    out = {
                        "jsonrpc": "2.0",
                        "id": message.get("id"),
                        "error": {"code": -32001, "message": "LifeLog token unauthorized or revoked."},
                    }
                else:
                    response.raise_for_status()
                    out = response.json()
            except Exception as exc:
                out = {
                    "jsonrpc": "2.0",
                    "id": message.get("id") if isinstance(message, dict) else None,
                    "error": {"code": -32000, "message": f"LifeLog MCP transport error: {exc}"},
                }
            if message.get("id") is not None or "error" in out:
                sys.stdout.write(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n")
                sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
