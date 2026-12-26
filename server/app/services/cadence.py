"""Cadence-aware salience: slow rhythms are phase-shaped, not age-decayed.

A plain thread halves in salience every week, which is right for a
conversation and exactly wrong for an annual thing: eleven months after
the last occurrence it has decayed to invisibility precisely when the
next one is a few weeks away. Slow cadences (seasonal and slower) get a
phase curve instead:

- **dormant** — most of the cycle: a low floor, present but never
  nagging (it stays searchable; this is unprompted surfacing only);
- **approaching** — inside a lead window scaled to the period (annual
  ~29 days, decadal capped at 180): salience rises smoothly to due;
- **due / overdue** — loudest, with overdue growth scaled by the lead
  window so a decadal item a month late is not yet screaming.

The brief lead window (when it starts *surfacing*) is deliberately wider
than the reminder lead (when it *buzzes*): an annual renewal should be
visible for a month and buzz about two weeks out; a decadal one visible
for half a year, buzzing two months out.

Cadence can be stated (an interval shape's period) or inferred from
observed occurrence dates; inference demands regularity and says so with
a confidence instead of inventing a rhythm from two coincidences.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from statistics import median
from typing import Any

# At/above this period a rhythm is "slow" and phase-shaped salience
# replaces plain age decay. Below it the legacy curves already work.
SLOW_PERIOD_DAYS = 90.0
MAX_LEAD_DAYS = 180.0
MAX_REMINDER_LEAD_DAYS = 60.0
DORMANT_FLOOR = 0.05


def classify_cadence(period_days: float) -> str:
    """Name a period: daily/weekly/monthly/seasonal/annual/multi_year/decadal."""
    if period_days < 2:
        return "daily"
    if period_days < 10:
        return "weekly"
    if period_days < 45:
        return "monthly"
    if period_days < 300:
        return "seasonal"
    if period_days < 550:
        return "annual"
    if period_days < 2555:  # under ~7 years
        return "multi_year"
    return "decadal"


def is_slow(period_days: float | None) -> bool:
    return period_days is not None and period_days >= SLOW_PERIOD_DAYS


def lead_days(period_days: float) -> float:
    """Surfacing lead window: ~8% of the period, capped at half a year."""
    return min(MAX_LEAD_DAYS, max(1.0, period_days * 0.08))


def reminder_lead_days(period_days: float) -> float:
    """Buzz lead for slow cadences: ~4% of the period, capped at 60 days."""
    return min(MAX_REMINDER_LEAD_DAYS, max(1.0, period_days * 0.04))


def cadence_salience(
    days_until_next: float,
    period_days: float,
    *,
    milestone: bool = False,
) -> float:
    """Phase-shaped salience for one cadence occurrence.

    ``days_until_next`` is signed: negative means the expected occurrence
    is overdue by that many days (callers do not roll it to the next
    cycle — an overdue annual thing must not read as "in 364 days").
    """
    lead = lead_days(period_days)
    if days_until_next < 0:
        score = 1.6 + min(0.9, (-days_until_next / lead) * 0.45)
    elif days_until_next <= lead:
        # Smooth rise from the dormant shoulder (0.35) to due (1.6).
        score = 0.35 + 1.25 * (1.0 - days_until_next / lead) ** 1.5
    else:
        score = DORMANT_FLOOR + 0.30 * math.exp(
            -(days_until_next - lead) / lead
        )
    if milestone and days_until_next <= lead:
        # A 10th/25th occurrence is not just another cycle.
        score += 0.4
    return score


def cadence_phase(days_until_next: float, period_days: float) -> str:
    if days_until_next < 0:
        return "overdue"
    if days_until_next <= max(1.0, lead_days(period_days) * 0.1):
        return "due"
    if days_until_next <= lead_days(period_days):
        return "approaching"
    return "dormant"


def add_years(day: date, years: int) -> tuple[date, bool]:
    """Calendar year addition; Feb 29 lands on Feb 28, disclosed by flag."""
    try:
        return day.replace(year=day.year + years), False
    except ValueError:  # Feb 29 -> Feb 28 in a non-leap year
        return day.replace(year=day.year + years, day=28), True


def next_occurrence(
    anchor: date,
    *,
    period_days: float | None = None,
    period_years: int | None = None,
    today: date,
) -> tuple[date, int, bool]:
    """Next occurrence on/after ``today`` from a known anchor occurrence.

    Returns ``(next_date, occurrence_number, feb29_adjusted)`` where the
    anchor itself is occurrence 1. Annual/decadal rhythms use calendar
    years (a birthday does not drift by leap days); other periods use
    plain day arithmetic.
    """
    if period_years:
        years = max(0, today.year - anchor.year)
        # Start a cycle early so a not-yet-reached anniversary this year
        # is found, then step forward whole periods.
        steps = max(0, (years // period_years) - 1)
        while True:
            candidate, adjusted = add_years(anchor, steps * period_years)
            if candidate >= today:
                return candidate, steps + 1, adjusted
            steps += 1
    if not period_days or period_days <= 0:
        raise ValueError("period_days or period_years is required")
    elapsed = (today - anchor).days
    steps = max(0, math.ceil(elapsed / period_days)) if elapsed > 0 else 0
    return anchor + timedelta(days=round(steps * period_days)), steps + 1, False


def is_milestone(occurrence_number: int) -> bool:
    """Round-number occurrences (5th, 10th, 25th, 50th...) worth a boost."""
    return occurrence_number >= 5 and (
        occurrence_number % 10 == 0
        or occurrence_number % 25 == 0
        or occurrence_number == 5
    )


@dataclass(frozen=True)
class InferredCadence:
    period_days: float
    kind: str
    confidence: float
    occurrence_count: int
    next_expected: date
    regularity: float  # 1.0 = metronome, 0.0 = scattered

    def as_dict(self) -> dict[str, Any]:
        return {
            "period_days": round(self.period_days, 1),
            "kind": self.kind,
            "confidence": round(self.confidence, 3),
            "occurrence_count": self.occurrence_count,
            "next_expected": self.next_expected.isoformat(),
            "regularity": round(self.regularity, 3),
            "source": "inferred_from_occurrences",
        }


def infer_cadence(occurrences: list[date]) -> InferredCadence | None:
    """Infer a rhythm from observed occurrence dates, or decline.

    Needs at least three occurrences (two gaps): two dates ten years
    apart are a coincidence until a third lands on rhythm. Gaps must be
    regular (median absolute deviation within 25% of the median gap);
    scattered history returns None rather than a fabricated cadence.
    """
    days = sorted(set(occurrences))
    if len(days) < 3:
        return None
    gaps = [(b - a).days for a, b in pairwise(days)]
    if any(gap <= 0 for gap in gaps):
        return None
    period = float(median(gaps))
    if period < 1:
        return None
    deviation = float(median([abs(gap - period) for gap in gaps]))
    regularity = max(0.0, 1.0 - (deviation / period) / 0.25)
    if regularity <= 0:
        return None
    # Confidence grows with count and regularity; three perfect annual
    # occurrences are suggestive (~0.6), six are strong (~0.85).
    confidence = min(0.95, len(days) / (len(days) + 2)) * (0.4 + 0.6 * regularity)
    return InferredCadence(
        period_days=period,
        kind=classify_cadence(period),
        confidence=confidence,
        occurrence_count=len(days),
        next_expected=days[-1] + timedelta(days=round(period)),
        regularity=regularity,
    )


def cadence_info(
    *,
    period_days: float,
    last_done: datetime | None,
    now: datetime,
    occurrence_count: int | None = None,
) -> dict[str, Any] | None:
    """Brief/card-ready cadence block for a slow interval, else None."""
    if not is_slow(period_days) or last_done is None:
        return None
    next_due = last_done + timedelta(days=period_days)
    days_until = (next_due - now).total_seconds() / 86400.0
    upcoming_number = (occurrence_count or 1) + 1
    milestone = is_milestone(upcoming_number)
    return {
        "kind": classify_cadence(period_days),
        "period_days": round(period_days, 1),
        "lead_days": round(lead_days(period_days), 1),
        "days_until_next": round(days_until, 1),
        "next_due_at": next_due.isoformat(),
        "phase": cadence_phase(days_until, period_days),
        "salience": round(
            cadence_salience(days_until, period_days, milestone=milestone), 3
        ),
        "milestone": milestone,
        "occurrence_number": upcoming_number,
    }


__all__ = [
    "DORMANT_FLOOR",
    "MAX_LEAD_DAYS",
    "MAX_REMINDER_LEAD_DAYS",
    "SLOW_PERIOD_DAYS",
    "InferredCadence",
    "add_years",
    "cadence_info",
    "cadence_phase",
    "cadence_salience",
    "classify_cadence",
    "infer_cadence",
    "is_milestone",
    "is_slow",
    "lead_days",
    "next_occurrence",
    "reminder_lead_days",
]
