"""Display one wake handoff. Supports both scoped wake grants (wake_*) and full client grants (llg_*)."""

import asyncio
import os
import sys
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import httpx


def _local_iana_timezone() -> str | None:
    for candidate in (os.getenv("LIFELOG_TIMEZONE"), os.getenv("TZ")):
        if candidate:
            cleaned = candidate.lstrip(":").strip()
            try:
                ZoneInfo(cleaned)
                return cleaned
            except Exception:
                continue
    try:
        resolved = os.path.realpath("/etc/localtime")
        marker = "/zoneinfo/"
        if marker in resolved:
            candidate = resolved.split(marker, 1)[1]
            ZoneInfo(candidate)
            return candidate
    except Exception:
        pass
    return None


async def wake(client: httpx.AsyncClient, token: str, *, timezone: str | None = None) -> str | None:
    headers = {"Authorization": f"Bearer {token}"}
    if token.startswith("llg_"):
        params: dict[str, str] = {"moment": "wake", "mode": "compact"}
        tz = timezone or _local_iana_timezone()
        if tz:
            params["timezone"] = tz
        response = await client.get("/api/v1/clients/brief", params=params, headers=headers)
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
        # Calm completeness at the speech layer: overdue/due-today lines
        # plus today's remaining calendar, capped at 8 spoken lines with
        # the rest counted, never silently dropped. Upcoming obligations
        # follow by name; the Inbox count is spoken, not folded away.
        commitments = data.get("open_commitments") or []
        try:
            zone = ZoneInfo(str(data.get("timezone") or "")) if data.get("timezone") else None
        except Exception:
            zone = None
        today_str = datetime.now(zone or UTC).date().isoformat()

        def _urgency(entry: dict) -> str | None:
            if entry.get("is_overdue"):
                return "overdue"
            if entry.get("is_due_today"):
                return "today"
            due = str(entry.get("due") or "")[:10]
            if len(due) == 10 and due < today_str:
                return "overdue"
            if due == today_str:
                return "today"
            return None

        urgent = [e for e in commitments if _urgency(e)]
        urgent_ids = {id(e) for e in urgent}
        upcoming = [e for e in commitments if id(e) not in urgent_ids]
        today_lines = []
        for entry in urgent:
            title = " ".join(str(entry.get("title") or "").split())
            if not title:
                continue
            if _urgency(entry) == "overdue":
                today_lines.append(
                    f"Overdue: {title} (due {entry['due']})" if entry.get("due")
                    else f"Overdue: {title}"
                )
            else:
                today_lines.append(f"Due today: {title}")
        for entry in data.get("calendar_today") or []:
            title = " ".join(str(entry.get("title") or "").split())
            if not title:
                continue
            loc = " ".join(str(entry.get("location") or "").split())
            suffix = f" ({loc})" if loc else ""
            when = str(entry.get("time") or "").strip()
            today_lines.append(f"{when} — {title}{suffix}" if when else f"{title}{suffix}")
        if len(today_lines) > 8:
            lines.extend(today_lines[:8])
            lines.append(f"+ {len(today_lines) - 8} more scheduled or due today")
        else:
            lines.extend(today_lines)
        for entry in upcoming:
            title = " ".join(str(entry.get("title") or "").split())
            if title:
                lines.append(f"{title} (due {entry['due']})" if entry.get("due") else title)
        if data.get("overflow_line"):
            lines.append(str(data["overflow_line"]))
        if data.get("needs_review_count"):
            noun = "obligation" if data["needs_review_count"] == 1 else "obligations"
            lines.append(f"{data['needs_review_count']} {noun} need review — date unclear")
        if data.get("unreadable_captures"):
            noun = "photo" if data["unreadable_captures"] == 1 else "photos"
            lines.append(f"{data['unreadable_captures']} {noun} couldn't be read")
        if data.get("pending_inbox_count"):
            noun = "item" if data["pending_inbox_count"] == 1 else "items"
            lines.append(
                f"{data['pending_inbox_count']} {noun} waiting for confirmation in Inbox"
            )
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
