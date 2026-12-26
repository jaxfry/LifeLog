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


# Spoken script contract (§7): 45-75s, hard cap 90s. At ~150wpm that is
# roughly 110-190 words, never over ~225. Overflow is counted aloud, never
# read; the one ratification question is always last; empty means silence.
TARGET_MAX_WORDS = 190
HARD_MAX_WORDS = 225
WORDS_PER_SECOND = 2.5


def estimate_seconds(script: str) -> float:
    return len(script.split()) / WORDS_PER_SECOND


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


def render_wake_script(data: dict, proposal: dict | None = None) -> str | None:
    """Deterministic spoken script from the compact brief (§7.1 order).

    Order: missed reminders, overdue/due-today, today's calendar (max 3
    named), unaccepted due soon, counts, then at most one ratification
    question last. Returns None (silence) when there is nothing to say.
    """
    if data.get("silent") and not proposal:
        return None
    sections: list[tuple[int, list[str]]] = []  # (trim priority, lines); higher trims first

    missed: list[str] = []
    for entry in data.get("missed_reminders") or []:
        title = _clean(entry.get("title"))
        if title:
            missed.append(f"Missed reminder: {title} — your phone never synced it.")
    if data.get("missed_count") and not missed:
        missed.append(f"{data['missed_count']} missed reminder(s) — phone never synced.")
    if missed:
        sections.append((0, missed))

    commitments = data.get("open_commitments") or []
    try:
        zone = ZoneInfo(str(data.get("timezone") or "")) if data.get("timezone") else None
    except Exception:
        zone = None
    today_str = datetime.now(zone or UTC).date().isoformat()

    def urgency(entry: dict) -> str | None:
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

    overdue = [e for e in commitments if urgency(e) == "overdue"]
    due_today = [e for e in commitments if urgency(e) == "today"]
    upcoming = [e for e in commitments if urgency(e) is None]
    urgent_lines: list[str] = []
    for entry in overdue:
        title = _clean(entry.get("title"))
        if title:
            urgent_lines.append(f"Overdue: {title}.")
    for entry in due_today:
        title = _clean(entry.get("title"))
        if title:
            urgent_lines.append(f"Due today: {title}.")
    if urgent_lines:
        sections.append((1, urgent_lines))

    calendar_lines: list[str] = []
    calendar = [e for e in (data.get("calendar_today") or []) if _clean(e.get("title"))]
    for entry in calendar[:3]:
        when = _clean(entry.get("time"))
        title = _clean(entry.get("title"))
        calendar_lines.append(f"{when} — {title}." if when else f"{title}.")
    if len(calendar) > 3:
        calendar_lines.append(f"+ {len(calendar) - 3} more scheduled or due today.")
    if calendar_lines:
        sections.append((4, calendar_lines))

    unaccepted = data.get("unaccepted_due") or []
    unaccepted_count = data.get("unaccepted_due_count") or len(unaccepted)
    if unaccepted_count:
        titles = [_clean(e.get("title")) for e in unaccepted if _clean(e.get("title"))]
        if titles:
            soonest = _clean(unaccepted[0].get("due_date") or unaccepted[0].get("due"))
            line = (
                f"{unaccepted_count} possible deadline(s), not confirmed"
                + (f", soonest {soonest}" if soonest else "")
                + f": {'; '.join(titles[:3])}."
            )
        else:
            line = f"{unaccepted_count} possible deadline(s), not confirmed."
        sections.append((2, [line]))

    upcoming_lines: list[str] = []
    for entry in upcoming[:3]:
        title = _clean(entry.get("title"))
        if title:
            due = _clean(entry.get("due"))
            upcoming_lines.append(f"{title} (due {due})." if due else f"{title}.")
    if len(upcoming) > 3:
        upcoming_lines.append(f"+ {len(upcoming) - 3} more upcoming.")
    if upcoming_lines:
        sections.append((5, upcoming_lines))

    counts: list[str] = []
    if data.get("overflow_line"):
        counts.append(_clean(data["overflow_line"]).rstrip(".") + ".")
    if data.get("needs_review_count"):
        noun = "obligation" if data["needs_review_count"] == 1 else "obligations"
        counts.append(f"{data['needs_review_count']} {noun} need review — date unclear.")
    if data.get("unreadable_captures"):
        noun = "photo" if data["unreadable_captures"] == 1 else "photos"
        # Stale-data honesty: never present a clean brief that is not clean.
        counts.append(
            f"{data['unreadable_captures']} {noun} couldn't be read, so there may be more."
        )
    # Inbox pending is not loud (AB): a neutral trailing count only
    # (RT-08 shared-device privacy), never a headline/push and never
    # a substitute for naming a provisional deadline above.
    if data.get("pending_inbox_count"):
        noun = "item" if data["pending_inbox_count"] == 1 else "items"
        counts.append(
            f"{data['pending_inbox_count']} {noun} waiting for confirmation in Inbox."
        )
    if counts:
        sections.append((3, counts))

    # AMENDMENTS-1 §5.2: wake never asks or announces consequential /
    # identity / sensitive structure. Neutral pending counts above are
    # the only trace; the question itself is dropped, not rephrased.
    _proposal = proposal or {}
    _identity = (
        _proposal.get("kind") in {"inferred_structure", "entity_merge",
                                  "classification"}
        or _proposal.get("review_kind") in {"inferred_structure",
                                            "entity_merge", "classification"}
        or _proposal.get("structure_id")
        or _proposal.get("sensitive_category")
        or (_proposal.get("consequential") and _proposal.get("kind")
            not in {"obligation", "commitment"})
    )
    question = "" if _identity else _clean(_proposal.get("spoken_question"))

    def assemble(active: list[tuple[int, list[str]]], dropped: int) -> str:
        lines = [line for _, group in active for line in group]
        if dropped:
            lines.append(f"+{dropped} more in your Inbox.")
        if question:
            lines.append(question)  # always last; ignoring it costs nothing
        return " ".join(lines)

    if not sections and not question:
        # Older servers: fall back to highlight prose, still budgeted.
        highlights = [_clean(line) for line in (data.get("highlights") or []) if _clean(line)]
        if not highlights:
            return None
        sections = [(3, [line.rstrip(".") + "." for line in highlights])]

    active = list(sections)
    dropped = 0
    # Trim lowest-value sections first (upcoming, calendar, counts) until
    # the script fits the 75s target; missed/overdue/unaccepted never trim
    # below the hard cap, and dropped lines are counted, not vanished.
    while len(assemble(active, dropped).split()) > TARGET_MAX_WORDS:
        trimmable = [s for s in active if s[0] >= 3 and len(s[1]) > 0]
        if not trimmable:
            break
        victim = max(trimmable, key=lambda s: s[0])
        group = list(victim[1])
        dropped += 1
        group.pop()
        active = [
            (prio, group if (prio, lines) == victim else lines)
            for prio, lines in active
        ]
        active = [(prio, lines) for prio, lines in active if lines]
    script = assemble(active, dropped)
    if len(script.split()) > HARD_MAX_WORDS:
        # Last resort: keep headline sections + question, count the rest.
        kept = [(prio, lines) for prio, lines in active if prio <= 2]
        dropped += sum(len(lines) for prio, lines in active if prio > 2)
        script = assemble(kept, dropped)
    return script or None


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
        # One ratification question, appended last by the renderer. A grant
        # without ratify (403) simply gets the brief — never an error.
        proposal = None
        try:
            proposal_response = await client.get(
                "/api/v1/clients/proposals/next",
                params={"moment": "wake"}, headers=headers,
            )
            if proposal_response.status_code == 200:
                proposal = proposal_response.json().get("proposal")
        except httpx.RequestError:
            proposal = None
        return render_wake_script(data, proposal)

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
