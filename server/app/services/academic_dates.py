import re
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.utils.intervals import naive_utc

MONTHS = {
    name: index
    for index, name in enumerate(
        (
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        ),
        start=1,
    )
}
WEEKDAYS = {
    name: index
    for index, name in enumerate(
        ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    )
}


def resolve_academic_date_phrase(
    phrase: str | None,
    *,
    observed_at: datetime,
    timezone_name: str,
) -> tuple[datetime | None, str]:
    """Resolve a deliberately bounded set of explicit/relative school date phrases.

    The model locates the phrase; this function owns calendar arithmetic. Unsupported
    or internally inconsistent phrases stay unknown and must be reviewed.
    """
    if not phrase or not phrase.strip():
        return None, "unknown"
    try:
        timezone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        return None, "unknown"
    anchor = naive_utc(observed_at).replace(tzinfo=UTC).astimezone(timezone)
    value = " ".join(phrase.casefold().replace(",", " ").split())
    abbreviations = {name[:3]: name for name in WEEKDAYS}
    value = re.sub(r"\b(mon|tue|wed|thu|fri|sat|sun)\b", lambda match: abbreviations[match.group()], value)
    if re.search(r"\b(?:or|either|between|around)\b", value):
        return None, "unknown"
    if len(set(re.findall(r"\b(?:today|tomorrow)\b", value))) > 1 or len(set(re.findall(
        r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", value
    ))) > 1:
        return None, "unknown"
    # Exact literal timestamps are common in documents and source payloads.
    # Preserve their offset; an unqualified literal uses the source timezone.
    timestamp = re.search(r"\b\d{4}-\d{2}-\d{2}t\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d{2}:\d{2})?", value)
    if timestamp:
        try:
            parsed = datetime.fromisoformat(timestamp.group().replace("z", "+00:00"))
        except ValueError:
            return None, "unknown"
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone)
        return parsed.astimezone(UTC).replace(tzinfo=None), "exact"
    clock = _clock(value)
    if clock is None and re.search(r"\bat\s+\d|\b\d{1,2}:\d{2}\b|\b\d+\s*(?:am|pm)\b", value):
        return None, "unknown"

    offset = re.search(r"\bin\s+(\d+)\s+(day|week|hour|minute)s?\b", value)
    if offset:
        count, unit = int(offset.group(1)), offset.group(2)
        if count > 3650:
            return None, "unknown"
        shifted = anchor + timedelta(**{f"{unit}s": count})
        if unit in {"hour", "minute"}:
            return shifted.astimezone(UTC).replace(tzinfo=None), "exact"
        return _to_utc(shifted.date(), clock or time(23, 59), timezone), "exact" if clock else "date"

    iso_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", value)
    if iso_match:
        try:
            day = datetime.strptime(iso_match.group(1), "%Y-%m-%d").date()
        except ValueError:
            return None, "unknown"
        return _to_utc(day, clock or time(23, 59), timezone), "exact" if clock else "date"

    relative = re.search(r"\b(today|tomorrow)\b", value)
    if relative:
        day = anchor.date() + timedelta(days=1 if relative.group(1) == "tomorrow" else 0)
        return _to_utc(day, clock or time(23, 59), timezone), "exact" if clock else "date"

    weekday_match = re.search(
        r"\b(?:(next)\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        value,
    )
    month_match = re.search(
        r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2})(?:\s+(\d{4}))?\b",
        value,
    )
    if month_match:
        month = MONTHS[month_match.group(1)]
        day_number = int(month_match.group(2))
        year = int(month_match.group(3) or anchor.year)
        try:
            day = datetime(year, month, day_number).date()
        except ValueError:
            return None, "unknown"
        if month_match.group(3) is None and day < anchor.date() - timedelta(days=120):
            try:
                day = day.replace(year=day.year + 1)
            except ValueError:
                return None, "unknown"
        if weekday_match and day.weekday() != WEEKDAYS[weekday_match.group(2)]:
            return None, "unknown"
        return _to_utc(day, clock or time(23, 59), timezone), "exact" if clock else "date"

    if weekday_match:
        target = WEEKDAYS[weekday_match.group(2)]
        days_ahead = (target - anchor.weekday()) % 7
        if weekday_match.group(1):
            days_ahead = days_ahead or 7
        day = anchor.date() + timedelta(days=days_ahead)
        return _to_utc(day, clock or time(23, 59), timezone), "relative"
    return None, "unknown"


def _clock(value: str) -> time | None:
    match = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b", value)
    if not match:
        clock24 = re.search(r"\b(\d{1,2}):(\d{2})\b", value)
        if clock24 and int(clock24.group(1)) <= 23 and int(clock24.group(2)) <= 59:
            return time(int(clock24.group(1)), int(clock24.group(2)))
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if not 1 <= hour <= 12 or not 0 <= minute <= 59:
        return None
    if match.group(3).startswith("p") and hour != 12:
        hour += 12
    if match.group(3).startswith("a") and hour == 12:
        hour = 0
    return time(hour, minute)


def _to_utc(day, clock: time, timezone: ZoneInfo) -> datetime:
    return datetime.combine(day, clock, tzinfo=timezone).astimezone(UTC).replace(tzinfo=None)
