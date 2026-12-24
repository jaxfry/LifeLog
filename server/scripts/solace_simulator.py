"""Solace simulator: first external client of LifeLog.

Fetches the wake brief with a scoped client token and does one knowing
thing: greets you with what's due. Revoke the token and it becomes a
stranger again — that's the demo.

Usage:
    LIFELOG_URL=http://localhost:8000 LIFELOG_CLIENT_TOKEN=llc_... \
        python scripts/solace_simulator.py
"""

import json
import os
import sys
import urllib.error
import urllib.request


def main() -> int:
    base = os.environ.get("LIFELOG_URL", "http://localhost:8000").rstrip("/")
    token = os.environ.get("LIFELOG_CLIENT_TOKEN", "")
    request = urllib.request.Request(
        f"{base}/api/v1/brief?moment=wake",
        headers={"X-Client-Token": token},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            brief = json.load(response)
    except urllib.error.HTTPError as exc:
        print(f"Solace: I don't know you (HTTP {exc.code}). Token revoked or invalid.")
        return 1
    due = brief.get("due_soon") or []
    if due:
        top = due[0]
        print(f"Solace: Morning. {top['title']} is due {top['due_at']} {top['citation']}")
        if len(due) > 1:
            print(f"Solace: {len(due) - 1} more due this week.")
    else:
        print("Solace: Morning. Nothing due this week.")
    print(f"(brief: {brief.get('estimated_tokens')} tokens, budget {brief.get('token_budget')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
