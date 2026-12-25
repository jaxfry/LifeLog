"""Display one wake handoff. Supports both scoped wake grants (wake_*) and full client grants (llg_*)."""

import asyncio
import os
import sys

import httpx


async def wake(client: httpx.AsyncClient, token: str) -> str | None:
    headers = {"Authorization": f"Bearer {token}"}
    if token.startswith("llg_"):
        response = await client.get(
            "/api/v1/clients/brief", params={"moment": "wake", "mode": "compact"}, headers=headers,
        )
        response.raise_for_status()
        data = response.json()
        if data.get("silent"):
            return None
        lines = []
        for entry in data.get("missed_reminders") or []:
            title = " ".join(str(entry.get("title") or "").split())
            if title:
                lines.append(f"Missed reminder: {title} — your phone never synced it")
        if data.get("missed_count") and not data.get("missed_reminders"):
            lines.append(f"{data['missed_count']} missed reminder(s) — phone never synced")
        for entry in data.get("open_commitments") or []:
            title = " ".join(str(entry.get("title") or "").split())
            if title:
                lines.append(f"{title} (due {entry['due']})" if entry.get("due") else title)
        if data.get("needs_review_count"):
            noun = "obligation" if data["needs_review_count"] == 1 else "obligations"
            lines.append(f"{data['needs_review_count']} {noun} need review — date unclear")
        if data.get("unreadable_captures"):
            noun = "photo" if data["unreadable_captures"] == 1 else "photos"
            lines.append(f"{data['unreadable_captures']} {noun} couldn't be read")
        # Older servers: fall back to highlight prose.
        if not lines:
            lines = [
                " ".join(str(line).split())
                for line in (data.get("highlights") or []) if str(line).strip()
            ]
        if not lines:
            return None
        return "\n".join(f"• {line}" for line in lines)

    response = await client.get("/api/v1/brief", params={"moment": "wake"}, headers=headers)
    response.raise_for_status()
    answer = response.json()["possible_answer"]
    if not answer:
        return None
    # Render note text as data. No assistant prompt, speech, action or local history.
    question, quote = (" ".join(answer[key].split()) for key in ("question", "quote"))
    return f'You asked “{question}”\nA later note might answer it. “{quote}”'


async def main() -> int:
    token = os.getenv("LIFELOG_BRIEF_TOKEN") or os.getenv("LIFELOG_TOKEN")
    url = httpx.URL(os.getenv("LIFELOG_URL", "http://127.0.0.1:8000"))
    if not token or not (token.startswith("wake_") or token.startswith("llg_")):
        sys.exit("Set LIFELOG_BRIEF_TOKEN (wake_...) or LIFELOG_TOKEN (llg_...).")
    if url.scheme != "https" and not (url.scheme == "http" and url.host in {"127.0.0.1", "localhost", "::1"}):
        sys.exit("Use HTTPS or a local LifeLog server.")
    async with httpx.AsyncClient(base_url=url, timeout=5, trust_env=False) as client:
        try:
            message = await wake(client, token)
        except httpx.HTTPStatusError as error:
            print(f"Brief unavailable (HTTP {error.response.status_code}).", file=sys.stderr)
            return 1
        except httpx.RequestError:
            print("LifeLog unavailable.", file=sys.stderr)
            return 1
        if message:
            print("".join(c for c in message if c.isprintable() or c == "\n"))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
