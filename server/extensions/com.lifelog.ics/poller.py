from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from lifelog_sdk import PollContext, PollPage, SourceRecord, stable_revision


def _now() -> datetime:
    return datetime.now(UTC)


def _normalize_feed_url(raw_url: str) -> str:
    url = raw_url.strip()
    if url.startswith("webcals://"):
        url = "https://" + url[len("webcals://") :]
    elif url.startswith("webcal://"):
        url = "https://" + url[len("webcal://") :]
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("ICS feed_url secret must be a valid http, https, or webcal URL")
    return url


def _unfold_lines(raw_text: str) -> list[str]:
    unfolded: list[str] = []
    for raw_line in raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw_line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += raw_line[1:]
        else:
            unfolded.append(raw_line)
    return unfolded


def _unescape_text(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _parse_property(line: str) -> tuple[str, dict[str, str], str] | None:
    if ":" not in line:
        return None
    left, value = line.split(":", 1)
    parts = left.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            key, param_val = part.split("=", 1)
            params[key.strip().upper()] = param_val.strip().strip('"')
    return name, params, value.strip()


def _resolve_tz(tz_name: str | None) -> ZoneInfo | Any:
    if not tz_name:
        return UTC
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return UTC


def _parse_ics_datetime(
    value: str,
    params: dict[str, str],
    default_tz: str | None,
) -> tuple[datetime | None, bool]:
    cleaned = value.strip()
    if not cleaned:
        return None, False
    is_date = params.get("VALUE", "").upper() == "DATE" or (len(cleaned) == 8 and cleaned.isdigit())
    if is_date:
        try:
            dt = datetime.strptime(cleaned[:8], "%Y%m%d").replace(tzinfo=UTC)
            return dt, True
        except ValueError:
            return None, False
    if cleaned.endswith("Z"):
        try:
            dt = datetime.strptime(cleaned, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            return dt, False
        except ValueError:
            return None, False
    try:
        naive = datetime.strptime(cleaned, "%Y%m%dT%H%M%S")
    except ValueError:
        return None, False
    tz = _resolve_tz(params.get("TZID") or default_tz)
    return naive.replace(tzinfo=tz).astimezone(UTC), False


def parse_ics_events(raw_text: str, *, default_timezone: str | None = None) -> list[dict[str, Any]]:
    """Parse RFC 5545 VEVENT entries into normalized dictionaries."""
    calendar_name: str | None = None
    calendar_tz: str | None = default_timezone
    events: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    alarm_depth = 0

    for line in _unfold_lines(raw_text):
        stripped = line.strip()
        if not stripped:
            continue
        upper = stripped.upper()
        if upper == "BEGIN:VEVENT":
            current = {}
            alarm_depth = 0
            continue
        if upper == "END:VEVENT":
            if current is not None:
                events.append(current)
                current = None
            alarm_depth = 0
            continue
        if current is not None:
            if upper == "BEGIN:VALARM":
                alarm_depth += 1
                continue
            if upper == "END:VALARM":
                alarm_depth = max(0, alarm_depth - 1)
                continue
            if alarm_depth > 0:
                continue

        parsed = _parse_property(line)
        if parsed is None:
            continue
        name, params, value = parsed
        if current is None:
            if name == "X-WR-CALNAME" and value:
                calendar_name = _unescape_text(value)
            elif name == "X-WR-TIMEZONE" and value and not calendar_tz:
                calendar_tz = value
            continue

        if name == "UID":
            current["uid"] = value
        elif name == "SUMMARY":
            current["summary"] = _unescape_text(value)
        elif name == "DESCRIPTION":
            current["description"] = _unescape_text(value)
        elif name == "LOCATION":
            current["location"] = _unescape_text(value)
        elif name == "STATUS":
            current["status"] = value.strip().lower()
        elif name == "SEQUENCE":
            current["sequence"] = value.strip()
        elif name == "DTSTART":
            dt, all_day = _parse_ics_datetime(value, params, calendar_tz)
            if dt is not None:
                current["start_time"] = dt.isoformat()
                current["all_day"] = all_day
        elif name == "DTEND":
            dt, _ = _parse_ics_datetime(value, params, calendar_tz)
            if dt is not None:
                current["end_time"] = dt.isoformat()
        elif name == "LAST-MODIFIED":
            dt, _ = _parse_ics_datetime(value, params, calendar_tz)
            if dt is not None:
                current["last_modified"] = dt.isoformat()

    results: list[dict[str, Any]] = []
    for item in events:
        uid = str(item.get("uid") or "").strip()
        summary = str(item.get("summary") or "").strip()
        if not uid or not summary:
            continue
        start_time = item.get("start_time")
        end_time = item.get("end_time") or start_time
        if start_time and end_time:
            start_dt = datetime.fromisoformat(start_time)
            end_dt = datetime.fromisoformat(end_time)
            if end_dt < start_dt:
                end_time = start_time
        record: dict[str, Any] = {
            "uid": uid,
            "summary": summary,
            "start_time": start_time,
            "end_time": end_time,
            "all_day": bool(item.get("all_day", False)),
            "status": item.get("status") or "confirmed",
            "source": "ics",
        }
        if calendar_name:
            record["calendar_name"] = calendar_name
        if item.get("description"):
            record["description"] = item["description"]
        if item.get("location"):
            record["location"] = item["location"]
        if item.get("sequence") is not None:
            record["sequence"] = item["sequence"]
        if item.get("last_modified"):
            record["last_modified"] = item["last_modified"]
        results.append(record)
    return results


async def poll(config: dict[str, Any]) -> PollPage:
    context = PollContext.model_validate(config)
    feed_url = _normalize_feed_url(context.require_secret("feed_url"))
    checkpoint = context.checkpoint_for()
    default_timezone = str(context.config.get("timezone") or "") or None
    calendar_label = str(context.config.get("calendar_name") or "").strip() or None

    headers: dict[str, str] = {"Accept": "text/calendar, text/plain;q=0.9"}
    if checkpoint.get("etag"):
        headers["If-None-Match"] = str(checkpoint["etag"])
    if checkpoint.get("last_modified"):
        headers["If-Modified-Since"] = str(checkpoint["last_modified"])

    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
        response = await client.get(feed_url, headers=headers)

    if response.status_code == 304:
        return PollPage(
            records=[],
            next_checkpoint={
                **checkpoint,
                "last_synced_at": _now().isoformat(),
            },
            has_more=False,
        )

    response.raise_for_status()
    parsed_events = parse_ics_events(response.text, default_timezone=default_timezone)
    records: list[SourceRecord] = []
    for item in parsed_events:
        if calendar_label and not item.get("calendar_name"):
            item["calendar_name"] = calendar_label
        updated_at = (
            datetime.fromisoformat(item["last_modified"])
            if item.get("last_modified")
            else None
        )
        records.append(
            SourceRecord.replace(
                f"ics:event:{item['uid']}",
                item,
                revision=stable_revision(item),
                source_updated_at=updated_at,
            )
        )

    next_checkpoint: dict[str, Any] = {
        "last_synced_at": _now().isoformat(),
        "event_count": len(records),
    }
    if response.headers.get("ETag"):
        next_checkpoint["etag"] = response.headers["ETag"]
    if response.headers.get("Last-Modified"):
        next_checkpoint["last_modified"] = response.headers["Last-Modified"]

    return PollPage(
        records=records,
        next_checkpoint=next_checkpoint,
        has_more=False,
    )
