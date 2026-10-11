import re
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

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
    timezone = ZoneInfo(timezone_name)
    anchor = observed_at.replace(tzinfo=UTC).astimezone(timezone)
    value = " ".join(phrase.casefold().replace(",", " ").split())
    clock = _clock(value)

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
            day = day.replace(year=day.year + 1)
        if weekday_match and day.weekday() != WEEKDAYS[weekday_match.group(2)]:
            return None, "unknown"
        return _to_utc(day, clock or time(23, 59), timezone), "exact" if clock else "date"

    if weekday_match:
        target = WEEKDAYS[weekday_match.group(2)]
        days_ahead = (target - anchor.weekday()) % 7
        if weekday_match.group(1) or days_ahead == 0:
            days_ahead = days_ahead or 7
        day = anchor.date() + timedelta(days=days_ahead)
        return _to_utc(day, clock or time(23, 59), timezone), "relative"
    return None, "unknown"


def _clock(value: str) -> time | None:
    match = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b", value)
    if not match:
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
