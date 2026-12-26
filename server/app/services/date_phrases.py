"""Deterministic date-phrase resolution for how people actually write dates.

The model locates a verbatim phrase in evidence; this module owns calendar
arithmetic. Boards write "Fri Jan 8", "Jan. 8", "1/9" — not "January 8" — so
abbreviations, numeric dates, and weekday+date combinations are first-class.

Every resolution carries an explicit ``status`` so uncertainty is surfaced,
never silently dropped or silently guessed:

- ``resolved``  one defensible date.
- ``past``      one defensible date, already past at capture time. Recent
  past dates are *not* rolled a year forward: "Dec 18" photographed Dec 24
  is a past-due item to flag, not next December's homework.
- ``ambiguous`` more than one defensible reading (e.g. numeric "1/9"). A
  provisional date (nearest future reading) is committed *with* the flag and
  all candidates, so a reminder still fires early rather than never, and the
  ambiguity stays visible for correction.
- ``conflict``  the phrase contradicts itself (weekday disagrees with
  month/day). No date is committed; both candidate readings are surfaced.
  Picking one silently is how "Fri Jan 8" became a Christmas Day reminder.
- ``unknown``   no defensible reading. Needs review, never a silent
  dateless task.

Year inference for a month/day with no explicit year: the capture year,
unless that date is more than 120 days before capture, in which case it is
the next cycle ("Jan 8" photographed Dec 24 is next January; "Dec 18"
photographed Dec 24 stays six days in the past). An explicit year is never
rolled. One silent-wrong shape remains in that rule (BH audit): "Dec 18"
photographed Jan 4 is 17 days past, yet the capture-year reading lands
~11 months out. When a no-year date's most recent occurrence is recently
past (<=60 days) while the committed reading is >300 days out, the result
is ``ambiguous`` with both candidates and a ``recently_past_year_roll``
flag — provisional future date, loud flag, never a silent Christmas
reminder a year away for a stale board line.
"""

import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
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
MONTH_ABBREVIATIONS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
    # French (immersion boards): full names and the abbreviations teachers
    # actually write. Accented and unaccented spellings both occur.
    "janvier": 1, "janv": 1, "février": 2, "fevrier": 2, "févr": 2,
    "fevr": 2, "mars": 3, "avril": 4, "avr": 4, "mai": 5, "juin": 6,
    "juillet": 7, "juil": 7, "août": 8, "aout": 8, "septembre": 9,
    "octobre": 10, "novembre": 11, "décembre": 12, "decembre": 12,
    "déc": 12,
}
# French weekday names expand to English in _normalize, like abbreviations.
FRENCH_WEEKDAYS = {
    "lundi": "monday", "mardi": "tuesday", "mercredi": "wednesday",
    "jeudi": "thursday", "vendredi": "friday", "samedi": "saturday",
    "dimanche": "sunday",
}
WEEKDAYS = {
    name: index
    for index, name in enumerate(
        ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    )
}
WEEKDAY_ABBREVIATIONS = {
    "mon": "monday", "tue": "tuesday", "tues": "tuesday", "wed": "wednesday",
    "thu": "thursday", "thur": "thursday", "thurs": "thursday", "fri": "friday",
    "sat": "saturday", "sun": "sunday",
}
NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12,
}
# A no-year month/day this far behind capture belongs to the next cycle.
YEAR_ROLLOVER_DAYS = 120
# BH Dec-18 guard: most-recent occurrence within this window behind
# capture while the committed reading is beyond the far threshold means
# the phrase is as plausibly stale as it is next-cycle: flag, don't pick.
RECENTLY_PAST_DAYS = 60
YEAR_ROLL_FAR_DAYS = 300

# Longer spellings first so "janvier"/"mars"/"décembre" win over their
# abbreviations; the (?![a-z]) guards at use sites reject partial words.
_MONTH_TOKEN = (
    r"(?:january|janvier|janv\.?|jan\.?|february|février|fevrier|févr\.?|fevr\.?|feb\.?|"
    r"march|mars|mar\.?|april|avril|apr\.?|avr\.?|may\.?|mai\.?|"
    r"june|juin|jun\.?|july|juillet|juil\.?|jul\.?|august|août|aout|aug\.?|"
    r"september|septembre|sept\.?|sep\.?|october|octobre|oct\.?|"
    r"november|novembre|nov\.?|december|décembre|decembre|déc\.?|dec\.?)"
)
_WEEKDAY_TOKEN = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
_ORDINAL = r"(?:st|nd|rd|th|er|re)?"
_YEAR = r"(?:\s+(?:(\d{4})|'(\d{2})))?"


@dataclass(frozen=True)
class DateResolution:
    """One date-phrase interpretation, with its uncertainty kept attached."""

    due_at: datetime | None = None  # naive UTC instant (23:59 local if date-only)
    due_date: str | None = None  # local ISO calendar date, when date-only
    precision: str = "unknown"  # exact | date | relative | unknown
    status: str = "unknown"  # resolved | past | ambiguous | conflict | unknown
    flags: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()  # local ISO dates considered
    reason: str | None = None

    @property
    def needs_review(self) -> bool:
        """Surface to the user; does not by itself block tracking."""
        return self.status != "resolved"

    def as_data(self) -> dict:
        """JSON-safe fields for commitment/claim ``data`` payloads."""
        return {
            "date_status": self.status,
            "date_flags": list(self.flags),
            "date_candidates": list(self.candidates),
            "date_reason": self.reason,
        }


def _unknown(reason: str, flags: tuple[str, ...] = ("needs_review",)) -> DateResolution:
    return DateResolution(status="unknown", flags=flags, reason=reason)


def _normalize(phrase: str) -> str:
    value = " ".join(phrase.casefold().replace(",", " ").split())
    # Expand weekday abbreviations ("Fri.", "Thurs") to full names so every
    # later pattern only deals with one spelling. Month abbreviations are
    # handled by _MONTH_TOKEN directly.
    value = re.sub(
        r"\b(mon|tues|tue|wed|thurs|thur|thu|fri|sat|sun)\.?(?=\s|$)",
        lambda match: WEEKDAY_ABBREVIATIONS[match.group(1)],
        value,
    )
    value = re.sub(
        r"\b(lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)\b",
        lambda match: FRENCH_WEEKDAYS[match.group(1)],
        value,
    )
    value = re.sub(r"\bdemain\b", "tomorrow", value)
    value = re.sub(r"\baujourd'hui\b", "today", value)
    # Board shorthand expands to the word it abbreviates; the verbatim
    # phrase stays the evidence and grounding treats them as the same word.
    value = re.sub(r"\b(?:tmrw|tmrrw|tom)\b", "tomorrow", value)
    return re.sub(r"\beod\b", "end of day", value)


def _month_number(token: str) -> int:
    token = token.rstrip(".")
    return MONTHS.get(token) or MONTH_ABBREVIATIONS[token]


def _infer_day(month: int, day_number: int, anchor: date, year: int | None) -> date | None:
    """Place a month/day in a year; see module docstring for the rollover rule."""
    if year is not None:
        try:
            return date(year, month, day_number)
        except ValueError:
            return None
    try:
        candidate = date(anchor.year, month, day_number)
    except ValueError:
        # Feb 29 in a non-leap capture year: accept next year's only when it
        # is plausibly the coming one, else it is a typo to review.
        try:
            following = date(anchor.year + 1, month, day_number)
        except ValueError:
            return None
        return following if following <= anchor + timedelta(days=200) else None
    if candidate < anchor - timedelta(days=YEAR_ROLLOVER_DAYS):
        try:
            return candidate.replace(year=candidate.year + 1)
        except ValueError:  # Feb 29 whose next cycle is years away: keep, flag past
            return candidate
    return candidate


def _finish(
    day: date,
    *,
    anchor: datetime,
    timezone: ZoneInfo,
    clock: time | None,
    precision: str | None = None,
    status: str | None = None,
    flags: tuple[str, ...] = (),
    candidates: tuple[str, ...] = (),
    reason: str | None = None,
) -> DateResolution:
    due_at = _to_utc(day, clock or time(23, 59), timezone)
    if status is None:
        past = day < anchor.date() or (
            clock is not None and due_at < anchor.astimezone(UTC).replace(tzinfo=None)
            and day == anchor.date()
        )
        status = "past" if past else "resolved"
        if past and "past_due" not in flags:
            flags = (*flags, "past_due")
    return DateResolution(
        due_at=due_at,
        due_date=day.isoformat(),
        precision=precision or ("exact" if clock else "date"),
        status=status,
        flags=flags,
        candidates=candidates or (day.isoformat(),),
        reason=reason,
    )


def _nearest_weekday(day: date, weekday: int) -> date:
    """Closest date to ``day`` falling on ``weekday`` (ties go later)."""
    forward = (weekday - day.weekday()) % 7
    backward = forward - 7
    return day + timedelta(days=forward if forward <= -backward else backward)


def _explicit_days(value: str, anchor: date) -> tuple[list[date], str] | None:
    """Calendar dates named outright: month/day, day/month-name, ISO, numeric.

    Returns (candidate days, kind) or None when the phrase names no explicit
    calendar date. Multiple candidates mean the *format* is ambiguous
    (numeric); the caller decides status.
    """
    iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", value)
    month_first = re.search(
        r"\b(" + _MONTH_TOKEN + r")(?![a-z])[\s\-/]*(\d{1,2})" + _ORDINAL + _YEAR + r"\b",
        value,
    )
    day_first = None
    if not month_first:
        day_first = re.search(
            r"\b(\d{1,2})" + _ORDINAL + r"\s+(?:of\s+)?(" + _MONTH_TOKEN + r")(?![a-z])"
            + _YEAR + r"\b",
            value,
        )
    numeric = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?\b", value)
    named = [bool(iso), bool(month_first or day_first), bool(numeric)]
    if sum(named) > 1:
        return [], "multiple"
    if iso:
        try:
            return [date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))], "iso"
        except ValueError:
            return [], "invalid"
    if month_first or day_first:
        match = month_first or day_first
        if month_first:
            month = _month_number(match.group(1))
            day_number = int(match.group(2))
        else:
            day_number = int(match.group(1))
            month = _month_number(match.group(2))
        year = None
        if match.group(3):
            year = int(match.group(3))
        elif match.group(4):
            year = 2000 + int(match.group(4))
        day = _infer_day(month, day_number, anchor, year)
        return ([day] if day else []), "month"
    if numeric:
        first, second = int(numeric.group(1)), int(numeric.group(2))
        year = None
        if numeric.group(3):
            year = int(numeric.group(3))
            if year < 100:
                year += 2000
        readings = {(first, second), (second, first)}  # month/day and day/month
        days = {
            day
            for month, day_number in readings
            if 1 <= month <= 12
            and (day := _infer_day(month, day_number, anchor, year)) is not None
        }
        return sorted(days), "numeric"
    return None


def _relative_day(
    value: str, anchor: datetime
) -> tuple[date, str] | None:
    """Relative expressions: today/tomorrow, offsets, week/weekend bounds."""
    offset = re.search(
        r"\bin\s+(\d+|" + "|".join(NUMBER_WORDS) + r")\s+(day|week)s?\b", value
    )
    if offset:
        count = int(offset.group(1)) if offset.group(1).isdigit() else NUMBER_WORDS[offset.group(1)]
        if count > 520:
            return None
        unit_days = 7 if offset.group(2) == "week" else 1
        return anchor.date() + timedelta(days=count * unit_days), "date"
    if re.search(r"\bend of (?:the )?day\b", value) and not re.search(
        r"\b(" + _WEEKDAY_TOKEN + r")\b", value
    ):
        # Bare EOD is today; "Fri EOD" is Friday end-of-day, weekday carries.
        return anchor.date(), "date"
    relative = re.search(r"\b(today|tomorrow|tonight)\b", value)
    if relative:
        return anchor.date() + timedelta(days=1 if relative.group(1) == "tomorrow" else 0), "date"
    weekend = re.search(r"\b(?:(this|next)\s+)?weekend\b", value)
    if weekend:
        days_ahead = (6 - anchor.weekday()) % 7
        if weekend.group(1) == "next":
            days_ahead += 7
        return anchor.date() + timedelta(days=days_ahead), "date"
    week = re.search(r"\b(?:(this|next)\s+week|end\s+of\s+(?:the\s+)?week)\b", value)
    if week:
        # "this/next week" and "end of week" bound to that week's Sunday.
        days_ahead = (6 - anchor.weekday()) % 7
        if week.group(1) == "next":
            days_ahead += 7
        return anchor.date() + timedelta(days=days_ahead), "date"
    if re.search(r"\bend\s+of\s+(?:the\s+)?month\b", value):
        first_next = (anchor.date().replace(day=28) + timedelta(days=4)).replace(day=1)
        return first_next - timedelta(days=1), "date"
    return None


def _date_range(value: str, anchor: date) -> tuple[date, date] | None:
    """A stated span ("Jan 12-14", "Jan 12 to Jan 14"), never day one alone."""
    month_range = re.search(
        r"\b(" + _MONTH_TOKEN + r")(?![a-z])[\s\-/]*(\d{1,2})" + _ORDINAL
        + r"\s*(?:[-\u2013\u2014]|to)\s*(?:(" + _MONTH_TOKEN + r")(?![a-z])[\s\-/]*)?"
        + r"(\d{1,2})" + _ORDINAL + _YEAR + r"\b",
        value,
    )
    if month_range:
        first_month = _month_number(month_range.group(1))
        second_month = (
            _month_number(month_range.group(3)) if month_range.group(3) else first_month
        )
        year = None
        if month_range.group(5):
            year = int(month_range.group(5))
        elif month_range.group(6):
            year = 2000 + int(month_range.group(6))
        first = _infer_day(first_month, int(month_range.group(2)), anchor, year)
        second = _infer_day(second_month, int(month_range.group(4)), anchor, year)
        if first and second and first != second:
            return (min(first, second), max(first, second))
        return None
    day_first_range = re.search(
        r"\b(\d{1,2})" + _ORDINAL + r"\s*(?:[-\u2013\u2014]|to)\s*(\d{1,2})"
        + _ORDINAL + r"\s+(?:of\s+)?(" + _MONTH_TOKEN + r")(?![a-z])" + _YEAR + r"\b",
        value,
    )
    if day_first_range:
        month = _month_number(day_first_range.group(3))
        year = None
        if day_first_range.group(4):
            year = int(day_first_range.group(4))
        elif day_first_range.group(5):
            year = 2000 + int(day_first_range.group(5))
        first = _infer_day(month, int(day_first_range.group(1)), anchor, year)
        second = _infer_day(month, int(day_first_range.group(2)), anchor, year)
        if first and second and first != second:
            return (min(first, second), max(first, second))
    return None


def _recently_past_roll(
    day: date, value: str, anchor: datetime, timezone: ZoneInfo,
    clock: time | None,
) -> DateResolution | None:
    """BH silent-wrong guard for no-year dates (see module docstring)."""
    if re.search(r"\b\d{4}\b|'\d{2}\b", value):
        return None  # explicit year is never second-guessed
    if (day - anchor.date()).days <= YEAR_ROLL_FAR_DAYS:
        return None
    try:
        recent = day.replace(year=day.year - 1)
    except ValueError:  # Feb 29: no occurrence last year to be stale
        return None
    behind = (anchor.date() - recent).days
    if not 1 <= behind <= RECENTLY_PAST_DAYS:
        return None
    return _finish(
        day, anchor=anchor, timezone=timezone, clock=clock,
        status="ambiguous",
        flags=("recently_past_year_roll", "needs_review"),
        candidates=(recent.isoformat(), day.isoformat()),
        reason=(
            f"no-year date was {behind} days ago; the far reading may be "
            "a stale line rolled a year forward"
        ),
    )


def _resolve(value: str, anchor: datetime, timezone: ZoneInfo) -> DateResolution:
    """Resolve an already-normalized phrase. ``anchor`` is tz-aware local."""
    if re.search(r"\b(?:or|either|between|around)\b", value):
        return _unknown("phrase offers alternatives")
    weekdays = set(re.findall(r"\b(" + _WEEKDAY_TOKEN + r")\b", value))
    if len(weekdays) > 1 or len(set(re.findall(r"\b(?:today|tomorrow)\b", value))) > 1:
        return _unknown("phrase names conflicting days")
    weekday = WEEKDAYS[next(iter(weekdays))] if weekdays else None

    # Exact literal timestamps are common in documents and source payloads.
    timestamp = re.search(
        r"\b\d{4}-\d{2}-\d{2}t\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:z|[+-]\d{2}:\d{2})?",
        value,
    )
    if timestamp:
        try:
            parsed = datetime.fromisoformat(timestamp.group().replace("z", "+00:00"))
        except ValueError:
            return _unknown("invalid timestamp")
        explicit_offset = parsed.tzinfo is not None and not timestamp.group().endswith("z")
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone)
        due_at = parsed.astimezone(UTC).replace(tzinfo=None)
        # An explicit-offset timestamp asserts its own wall date
        # ("2027-01-15T23:59:00-08:00" is a Jan 15 deadline). Converting
        # the instant into the deadline zone can shift it a day when the
        # zone's offset differs from the stated one (permanent-DST
        # tzdata makes Vancouver -07 in Jan 2027) — display, reminder,
        # and brief bucketing must all keep the stated local date.
        local_day = parsed.date() if explicit_offset else parsed.astimezone(timezone).date()
        past = due_at < anchor.astimezone(UTC).replace(tzinfo=None) and local_day < anchor.date()
        return DateResolution(
            due_at=due_at, due_date=local_day.isoformat(), precision="exact",
            status="past" if past else "resolved",
            flags=("past_due",) if past else (),
            candidates=(local_day.isoformat(),),
        )

    clock = _clock(value)
    if clock is None and re.search(
        r"\bat\s+\d|@\s*\d|\b\d{1,2}:\d{2}\b|\b\d+\s*(?:am|pm)\b", value
    ):
        return _unknown("unreadable clock time")

    # Sub-day offsets keep their exact instant.
    sub_day = re.search(r"\bin\s+(\d+)\s+(hour|minute)s?\b", value)
    if sub_day:
        count = int(sub_day.group(1))
        if count > 3650:
            return _unknown("offset too large")
        shifted = anchor + timedelta(**{f"{sub_day.group(2)}s": count})
        return DateResolution(
            due_at=shifted.astimezone(UTC).replace(tzinfo=None),
            due_date=shifted.date().isoformat(), precision="exact", status="resolved",
            candidates=(shifted.date().isoformat(),),
        )

    explicit = _explicit_days(value, anchor.date())
    relative = _relative_day(value, anchor)

    span = _date_range(value, anchor.date())
    if span is not None:
        # A range is ambiguous by construction: provisional first day (a
        # reminder still fires early), both ends as candidates, flagged.
        first, second = span
        flags = ["date_range", "needs_review"]
        if first < anchor.date():
            flags.append("past_due")
        return _finish(
            first, anchor=anchor, timezone=timezone, clock=clock,
            status="ambiguous", flags=tuple(flags),
            candidates=(first.isoformat(), second.isoformat()),
            reason="date is a range; which day is the deadline?",
        )

    if explicit is not None:
        days, kind = explicit
        if not days:
            return _unknown(
                "phrase names more than one date" if kind == "multiple"
                else "named date does not exist"
            )
        if relative is not None and relative[0] not in days:
            candidates = tuple(sorted({*(day.isoformat() for day in days), relative[0].isoformat()}))
            return DateResolution(
                status="conflict", flags=("date_conflict", "needs_review"),
                candidates=candidates,
                reason="relative and explicit dates disagree",
            )
        if weekday is not None:
            agreeing = [day for day in days if day.weekday() == weekday]
            if not agreeing:
                # Weekday and month/day contradict: surface both readings,
                # commit neither. The weekday reading is the nearest such
                # weekday to the named date (the teacher's likely week).
                named_day = days[0]
                candidates = (named_day.isoformat(), _nearest_weekday(named_day, weekday).isoformat())
                return DateResolution(
                    status="conflict", flags=("weekday_conflict", "needs_review"),
                    candidates=candidates,
                    reason="weekday disagrees with month/day",
                )
            days = agreeing
        if len(days) > 1:
            # Numeric format ambiguity: provisional nearest future reading
            # (most recent past if none is future), flag and candidates kept.
            future = [day for day in days if day >= anchor.date()]
            provisional = min(future) if future else max(days)
            flags = ["ambiguous_numeric", "needs_review"]
            if provisional < anchor.date():
                flags.append("past_due")
            return _finish(
                provisional, anchor=anchor, timezone=timezone, clock=clock,
                status="ambiguous", flags=tuple(flags),
                candidates=tuple(day.isoformat() for day in days),
                reason="numeric date could be month/day or day/month",
            )
        rolled = _recently_past_roll(days[0], value, anchor, timezone, clock)
        if rolled is not None:
            return rolled
        return _finish(days[0], anchor=anchor, timezone=timezone, clock=clock)

    if relative is not None:
        day, precision = relative
        if weekday is not None and day.weekday() != weekday:
            return DateResolution(
                status="conflict", flags=("weekday_conflict", "needs_review"),
                candidates=(day.isoformat(), _nearest_weekday(day, weekday).isoformat()),
                reason="weekday disagrees with relative date",
            )
        return _finish(
            day, anchor=anchor, timezone=timezone, clock=clock,
            precision="exact" if clock else precision,
        )

    if weekday is not None:
        # Bare/"this" weekday: the coming occurrence, today included.
        # "next <weekday>" is genuinely ambiguous when a nearer occurrence
        # exists ("next Fri" said Monday: this Friday or the one after?).
        # Surface both candidates with the nearer as provisional (an early
        # reminder beats a late one) instead of asserting certainty.
        # Said on the day itself, "next Fri" unambiguously means +7.
        target = weekday
        days_ahead = (target - anchor.weekday()) % 7
        if re.search(r"\bnext\s+" + _WEEKDAY_TOKEN + r"\b", value):
            if days_ahead == 0:
                days_ahead = 7
            else:
                nearer = anchor.date() + timedelta(days=days_ahead)
                farther = nearer + timedelta(days=7)
                return _finish(
                    nearer, anchor=anchor, timezone=timezone, clock=clock,
                    precision="exact" if clock else "relative",
                    status="ambiguous",
                    flags=("next_weekday_ambiguous", "needs_review"),
                    candidates=(nearer.isoformat(), farther.isoformat()),
                    reason="'next <weekday>' could mean the coming one or the week after",
                )
        day = anchor.date() + timedelta(days=days_ahead)
        return _finish(
            day, anchor=anchor, timezone=timezone, clock=clock,
            precision="exact" if clock else "relative",
        )
    return _unknown("no recognizable date")


def _date_components(value: str) -> dict:
    """Explicit components a phrase asserts, for grounding a normalization."""
    normalized = _normalize(value)
    numbers = {int(n) for n in re.findall(r"\d+", normalized)}
    # Char-class OCR misreads inside a number ("Jan l5", "Jan 1S", "Jan 1O"):
    # the letter stands where a digit belongs, so a normalization that maps
    # l/I->1, S->5, O->0 is grounded in the verbatim text, not invented.
    for token in re.findall(r"\b[0-9lios]+\b", normalized):
        if any(c.isdigit() for c in token) and any(c.isalpha() for c in token):
            mapped = token.translate(str.maketrans({"l": "1", "i": "1", "s": "5", "o": "0"}))
            if mapped.isdigit():
                numbers.add(int(mapped))
    components: dict = {"numbers": numbers}
    month = re.search(r"\b(" + _MONTH_TOKEN + r")(?![a-z])", normalized)
    components["month"] = _month_number(month.group(1)) if month else None
    weekday = re.search(r"\b(" + _WEEKDAY_TOKEN + r")\b", normalized)
    components["weekday"] = WEEKDAYS[weekday.group(1)] if weekday else None
    explicit = _explicit_days(normalized, date(2000, 1, 1))
    components["day"] = explicit[0][0].day if explicit and explicit[0] else None
    years = [n for n in components["numbers"] if n >= 1000]
    components["year"] = years[0] if years else None
    components["relative_words"] = {
        word for word in ("today", "tomorrow", "tonight", "weekend", "yesterday")
        if re.search(rf"\b{word}\b", normalized)
    }
    # _normalize already expanded tmrw/EOD, so shorthand grounds its word.
    return components


def normalized_is_grounded(verbatim: str, normalized: str) -> bool:
    """A model normalization may expand spelling, never add information.

    Every component the normalized form asserts (month, day, year, weekday,
    relative word) must already be present in the verbatim phrase, as a name,
    abbreviation, or number. "Jan 8" -> "January 8" passes; "after the
    break" -> "January 8" does not. The verbatim quote stays the evidence.
    """
    source = _date_components(verbatim)
    proposed = _date_components(normalized)
    if proposed["month"] is not None and proposed["month"] not in (
        source["month"], *source["numbers"]
    ):
        return False
    if proposed["day"] is not None and proposed["day"] not in (
        source["day"], *source["numbers"]
    ):
        return False
    if proposed["year"] is not None and proposed["year"] not in (
        source["year"], *source["numbers"]
    ) and proposed["year"] % 100 not in source["numbers"]:
        return False
    if proposed["weekday"] is not None and proposed["weekday"] != source["weekday"]:
        return False
    return proposed["relative_words"] <= source["relative_words"]


def resolve_date_phrase_detailed(
    phrase: str | None,
    *,
    observed_at: datetime,
    timezone_name: str,
    normalized_phrase: str | None = None,
) -> DateResolution:
    """Resolve a phrase, keeping uncertainty explicit (see module docstring).

    ``normalized_phrase`` is an optional model-proposed expansion of the
    verbatim ``phrase``. It is only consulted when the verbatim phrase does
    not resolve cleanly, only when every component it asserts is grounded in
    the verbatim text, and its use is always flagged ``model_normalized``.
    A clean verbatim resolution always wins.
    """
    if not phrase or not phrase.strip():
        return _unknown("no date phrase")
    try:
        timezone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError):
        return _unknown("unknown timezone")
    anchor = naive_utc(observed_at).replace(tzinfo=UTC).astimezone(timezone)
    base = _resolve(_normalize(phrase), anchor, timezone)
    if not normalized_phrase or not normalized_phrase.strip():
        return base
    if base.status in {"resolved", "past"}:
        proposed = _resolve(_normalize(normalized_phrase), anchor, timezone)
        if proposed.due_date and proposed.due_date != base.due_date:
            return replace(base, flags=(*base.flags, "normalized_ignored"))
        return base
    if not normalized_is_grounded(phrase, normalized_phrase):
        return replace(base, flags=(*base.flags, "normalized_rejected"))
    proposed = _resolve(_normalize(normalized_phrase), anchor, timezone)
    if proposed.status not in {"resolved", "past"} or proposed.due_date is None:
        return replace(base, flags=(*base.flags, "normalized_rejected"))
    if base.status == "conflict" and proposed.due_date not in base.candidates:
        return replace(base, flags=(*base.flags, "normalized_rejected"))
    # The model's reading becomes provisional; the original uncertainty
    # (ambiguous/conflict) stays attached rather than being laundered away.
    status = "ambiguous" if base.status == "unknown" else base.status
    flags = tuple(dict.fromkeys((*base.flags, "model_normalized", "needs_review")))
    return replace(
        proposed, status=status, flags=flags,
        candidates=base.candidates or proposed.candidates,
        reason=base.reason or "date supplied by model normalization",
    )


def local_due_date(result: DateResolution) -> str | None:
    """Deadline-local calendar date for display/bucketing, exact or not."""
    if result.due_date:
        return result.due_date
    if result.due_at is not None and result.candidates:
        return result.candidates[0]
    return None


def describe_resolution(result: DateResolution, phrase: str | None) -> str:
    """One human line for Inbox/review surfaces: what date, how sure, why."""
    shown = f'"{phrase}"' if phrase else "the stated date"
    # Exact deadlines carry their deadline-local date in candidates;
    # due_at is naive UTC, whose date is already tomorrow for a
    # late-evening local deadline ("Jan 14 @ 11:59pm" -> "Due Jan 15").
    due = result.due_date or (
        result.candidates[0] if result.candidates and result.status in {"resolved", "past"}
        else result.due_at.date().isoformat() if result.due_at else None
    )
    if result.status == "resolved" and due:
        return f"Due {due} (from {shown})."
    if result.status == "past" and due:
        return f"Due {due} — already past when captured (from {shown}). Check before tracking."
    if result.status == "ambiguous" and due:
        others = ", ".join(c for c in result.candidates if c != due)
        return f"Due {due}? {shown} could also mean {others} — check the date."
    if result.status == "conflict":
        options = " or ".join(result.candidates)
        return f"Date unclear: {shown} contradicts itself — could be {options}. Needs review."
    return f"Date unclear: could not read {shown} as a date. Needs review."


def resolve_date_phrase(
    phrase: str | None,
    *,
    observed_at: datetime,
    timezone_name: str,
) -> tuple[datetime | None, str]:
    """Tuple API: (due instant, precision). Conflict/unknown stay dateless."""
    result = resolve_date_phrase_detailed(
        phrase, observed_at=observed_at, timezone_name=timezone_name
    )
    if result.status in {"conflict", "unknown"}:
        return None, "unknown"
    return result.due_at, result.precision


def _clock(value: str) -> time | None:
    match = re.search(r"(?:\bat\s+|@\s*)?(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)\b", value)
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


def _to_utc(day: date, clock: time, timezone: ZoneInfo) -> datetime:
    return datetime.combine(day, clock, tzinfo=timezone).astimezone(UTC).replace(tzinfo=None)


def resolve_obligation_deadline_detailed(
    phrase: str | None,
    *,
    observed_at: datetime,
    timezone_name: str,
    evidence_quote: str | None = None,
    normalized_phrase: str | None = None,
) -> DateResolution:
    """Obligation form: calendar-only deadlines stay dates, never fake times.

    Exactly one of ``due_at`` (a real clock time was stated) and ``due_date``
    (a calendar day) is set on a committed resolution.
    """
    if not phrase:
        return _unknown("no date phrase")
    try:
        zone = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError):
        return _unknown("unknown timezone")
    value = phrase.strip().casefold()
    # Readers sometimes extract only "Thursday" from "Thursday, just yesterday".
    # Preserve the adjacent explicit qualifier from grounded evidence rather than
    # interpreting a reported past event as next week's occurrence.
    weekday = re.fullmatch(r"(?:on\s+)?(" + _WEEKDAY_TOKEN + r")", _normalize(value))
    if weekday and evidence_quote and re.search(
        rf"\b{weekday.group(1)}\s*,?\s*(?:just\s+)?yesterday\b", evidence_quote, re.I,
    ):
        value += ", yesterday"
    anchor = naive_utc(observed_at).replace(tzinfo=UTC).astimezone(zone)
    if "yesterday" in value:
        day = anchor.date() - timedelta(days=1)
        named = next(
            (number for name, number in WEEKDAYS.items() if name in _normalize(value)), None
        )
        if named is not None and named != day.weekday():
            return DateResolution(
                status="conflict", flags=("weekday_conflict", "needs_review"),
                candidates=(day.isoformat(), _nearest_weekday(day, named).isoformat()),
                reason="weekday disagrees with yesterday",
            )
        return DateResolution(
            due_date=day.isoformat(), precision="date", status="past",
            flags=("past_due",), candidates=(day.isoformat(),),
        )
    ordinal = re.fullmatch(r"(?:on |by |before |for )?(?:the )?(\d{1,2})(?:st|nd|rd|th)", value)
    if ordinal:
        # A bare ordinal refers to this capture's local month, not processing time.
        try:
            day = anchor.date().replace(day=int(ordinal.group(1)))
        except ValueError:
            return _unknown("named date does not exist")
        past = day < anchor.date()
        return DateResolution(
            due_date=day.isoformat(), precision="date",
            status="past" if past else "resolved",
            flags=("past_due",) if past else (),
            candidates=(day.isoformat(),),
        )
    result = resolve_date_phrase_detailed(
        value, observed_at=observed_at, timezone_name=timezone_name,
        normalized_phrase=normalized_phrase,
    )
    if result.due_at is None:
        return replace(result, due_date=None)
    has_clock = _clock(_normalize(value)) is not None or bool(
        re.search(r"\d{4}-\d{2}-\d{2}t\d", value)
    ) or (result.precision == "exact" and re.search(r"\b(hour|minute)s?\b", value))
    if has_clock:
        return replace(result, due_date=None, precision="exact")
    local_day = result.due_at.replace(tzinfo=UTC).astimezone(zone).date()
    return replace(result, due_at=None, due_date=local_day.isoformat(), precision="date")


def resolve_obligation_deadline(
    phrase: str | None, *, observed_at: datetime, timezone_name: str,
    evidence_quote: str | None = None,
) -> tuple[datetime | None, str | None, str]:
    """Tuple API: (due instant, due date, precision)."""
    result = resolve_obligation_deadline_detailed(
        phrase, observed_at=observed_at, timezone_name=timezone_name,
        evidence_quote=evidence_quote,
    )
    if result.status in {"conflict", "unknown"}:
        return None, None, "unknown"
    return result.due_at, result.due_date, result.precision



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
_MONTH_ATOM = (
    # Day may carry a char-class OCR misread ("Jan l5", "Jan 1S").
    r"(?:" + _MONTH_TOKEN + r")(?![a-z])[\s\-/]*(?:\d[0-9lIOS]?|[lIOS]\d)" + _ORDINAL
    + r"(?:\s*[-\u2013\u2014]\s*(?:(?:" + _MONTH_TOKEN + r")(?![a-z])[\s\-/]*)?\d{1,2}"
    + _ORDINAL + r")?"
    + r"(?:\s*,?\s*(?:\d{4}|'\d{2}))?"
)
_DAY_FIRST_ATOM = (
    r"\d{1,2}" + _ORDINAL + r"\s+(?:of\s+)?(?:" + _MONTH_TOKEN + r")(?![a-z])"
    r"(?:\s*,?\s*(?:\d{4}|'\d{2}))?"
)
_WEEKDAY_ATOM = (
    r"(?:(?:next|this)\s+)?(?:monday|mon\.?|tuesday|tues\.?|tue\.?|wednesday|wed\.?"
    r"|thursday|thurs\.?|thur\.?|thu\.?|friday|fri\.?|saturday|sat\.?|sunday|sun\.?"
    r"|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche)"
    r"(?![a-z])"
)
_NUMERIC_ATOM = r"\d{1,2}/\d{1,2}(?:/\d{2,4})?"
_DATE_ATOM = (
    r"(?:the\s+end\s+of\s+(?:the\s+)?(?:week|month)|end\s+of\s+(?:the\s+)?(?:week|month)"
    r"|this\s+weekend|next\s+weekend|weekend|this\s+week|next\s+week"
    r"|tonight|today|tomorrow|tmrw|tmrrw|eod|end\s+of\s+(?:the\s+)?day"
    r"|" + _WEEKDAY_ATOM + r"[\s,]+(?:" + _MONTH_ATOM + r"|" + _DAY_FIRST_ATOM
    + r"|" + _NUMERIC_ATOM + r")"
    r"|" + _MONTH_ATOM + r"|" + _DAY_FIRST_ATOM + r"|" + _NUMERIC_ATOM
    + r"|" + _WEEKDAY_ATOM
    + r"|\d{1,2}(?:st|nd|rd|th)"
    r"|\d{4}-\d{2}-\d{2})"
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

