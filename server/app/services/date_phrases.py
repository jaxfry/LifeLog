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


def resolve_date_phrase(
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

    relative = re.search(r"\b(today|tomorrow|tonight)\b", value)
    if relative:
        day = anchor.date() + timedelta(days=1 if relative.group(1) == "tomorrow" else 0)
        return _to_utc(day, clock or time(23, 59), timezone), "exact" if clock else "date"

    # A weekend is one bounded period: its end is the coming Sunday. "this
    # weekend" while already inside the weekend means today, not next week.
    weekend_match = re.search(r"\b(?:(this|next)\s+)?weekend\b", value)
    if weekend_match:
        days_ahead = (6 - anchor.weekday()) % 7
        if weekend_match.group(1) == "next":
            days_ahead += 7
        day = anchor.date() + timedelta(days=days_ahead)
        return _to_utc(day, clock or time(23, 59), timezone), "exact" if clock else "date"

    week_match = re.search(
        r"\b(?:(this|next)\s+week|end\s+of\s+(?:the\s+)?week)\b",
        value,
    )
    if week_match:
        days_ahead = (6 - anchor.weekday()) % 7
        if week_match.group(1) == "next":
            days_ahead += 7
        day = anchor.date() + timedelta(days=days_ahead)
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


def resolve_obligation_deadline(
    phrase: str | None, *, observed_at: datetime, timezone_name: str,
    evidence_quote: str | None = None,
) -> tuple[datetime | None, str | None, str]:
    """Preserve a calendar-only deadline as a date, never a fictional clock time."""
    if not phrase:
        return None, None, "unknown"
    try:
        zone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError):
        return None, None, "unknown"
    value = phrase.strip().casefold()
    # Readers sometimes extract only "Thursday" from "Thursday, just yesterday".
    # Preserve the adjacent explicit qualifier from grounded evidence rather than
    # interpreting a reported past event as next week's occurrence.
    weekday = re.fullmatch(r"(?:on\s+)?(" + "|".join(WEEKDAYS) + r")", value)
    if weekday and evidence_quote and re.search(
        rf"\b{weekday.group(1)}\s*,?\s*(?:just\s+)?yesterday\b", evidence_quote, re.I,
    ):
        value += ", yesterday"
    anchor = naive_utc(observed_at).replace(tzinfo=UTC).astimezone(zone)
    if "yesterday" in value:
        day = anchor.date() - timedelta(days=1)
        named = next((number for name, number in WEEKDAYS.items() if name in value), None)
        return (None, day.isoformat(), "date") if named is None or named == day.weekday() else (None, None, "unknown")
    ordinal = re.fullmatch(r"(?:on |by |before |for )?(?:the )?(\d{1,2})(?:st|nd|rd|th)", value)
    if ordinal:
        # A bare ordinal refers to this capture's local month, not processing time.
        try:
            day = anchor.date().replace(day=int(ordinal.group(1)))
        except ValueError:
            return None, None, "unknown"
        return None, day.isoformat(), "date"
    resolved, precision = resolve_date_phrase(value, observed_at=observed_at, timezone_name=timezone_name)
    if resolved is None:
        return None, None, "unknown"
    has_clock = _clock(value) is not None or bool(re.search(r"\d{4}-\d{2}-\d{2}t\d", value))
    if has_clock or (precision == "exact" and re.search(r"\b(hour|minute)s?\b", value)):
        return resolved, None, "exact"
    return None, resolved.replace(tzinfo=UTC).astimezone(zone).date().isoformat(), "date"


# Deadline detection is a deterministic fallback for readers that miss an
# explicit phrase. It only accepts bounded, source-grounded expressions and
# rejects negated or conditional mentions so it never invents an obligation.
_CLAUSE_BOUNDARY = re.compile(r"[.;!?\n]|,\s*(?:but|so|then)\b", re.IGNORECASE)
_NEGATORS = re.compile(
    r"\b(?:not|never|no|none|nothing|nobody|isn'?t|aren'?t|wasn'?t|weren'?t|"
    r"don'?t|doesn'?t|didn'?t|won'?t|wouldn'?t|can'?t|couldn'?t|"
    r"haven'?t|hasn'?t|hadn'?t|without)\b",
    re.IGNORECASE,
)
_DATE_ATOM = (
    r"(?:the\s+end\s+of\s+(?:the\s+)?week|this\s+weekend|next\s+weekend|weekend|"
    r"this\s+week|next\s+week|tonight|today|tomorrow|"
    + "|".join(WEEKDAYS)
    + r"|\d{1,2}(?:st|nd|rd|th)|"
    r"(?:" + "|".join(MONTHS) + r")\s+\d{1,2}(?:\s+\d{4})?|"
    r"\d{4}-\d{2}-\d{2})"
)
_DEADLINE_PATTERN = re.compile(
    r"(?P<cued>\b(?:by|before|until|no\s+later\s+than|due(?:\s+(?:by|on))?)\s+" + _DATE_ATOM + r")"
    r"|(?P<period>\b(?:this|next)\s+(?:weekend|week)\b)"
    r"|(?P<tonight>\btonight\b)"
    r"|(?P<tomorrow>\btomorrow\b)"
    r"|(?P<verb>\b(?:finish|submit|send|complete|turn\s+in|hand\s+in|do)\b"
    r"[^.;!?\n]{0,40}?\b(?P<verbday>today|tonight|tomorrow)\b)",
    re.IGNORECASE,
)


def _phrase_is_negated(text: str, start: int, end: int, phrase: str) -> bool:
    window_start = 0
    for boundary in _CLAUSE_BOUNDARY.finditer(text, 0, start):
        window_start = boundary.end()
    window = text[window_start:start]
    # "not due until Friday" still names Friday as the deadline.
    if re.search(r"\b(?:until|before)\s+$", window, re.IGNORECASE):
        return False
    if phrase.strip().casefold().startswith(("until ", "before ")):
        return False
    if _NEGATORS.search(window):
        return True
    return bool(re.match(r"\s*,?\s*unless\b", text[end:end + 24], re.IGNORECASE))


def deadline_phrase_is_negated(text: str | None, phrase: str | None) -> bool:
    """Whether a model-supplied time expression is actually negated in its quote."""
    if not text or not phrase:
        return False
    index = text.casefold().find(phrase.strip().casefold())
    if index < 0:
        return False
    return _phrase_is_negated(text, index, index + len(phrase.strip()), phrase)


def find_deadline_phrase(text: str | None) -> tuple[str, int, int] | None:
    """Locate the first grounded, non-negated deadline phrase in source text."""
    if not text:
        return None
    for match in _DEADLINE_PATTERN.finditer(text):
        if match.group("cued"):
            group = "cued"
        elif match.group("period"):
            group = "period"
        elif match.group("tonight"):
            group = "tonight"
        elif match.group("tomorrow"):
            group = "tomorrow"
        else:
            group = "verbday"
        phrase = match.group(group)
        start, end = match.span(group)
        if _phrase_is_negated(text, start, end, phrase):
            continue
        cleaned = " ".join(phrase.split()).strip(" .,;:")
        if cleaned:
            return cleaned, start, end
    return None

