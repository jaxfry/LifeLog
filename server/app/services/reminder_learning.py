"""Reminder timing learned from behaviour, not a settings maze.

The owner already tells us when reminders should land, by acting:
snoozing a 09:00 buzz to the evening, finishing work the night before
it is due, living on a personal day that starts at 17:00. This module
turns that evidence into one learned default (lead days + local time)
with a confidence and an evidence trail.

Consent semantics are the guardrail:

- An explicit per-item reminder always wins (handled by the caller).
- A preset the owner actually chose — including explicitly choosing
  "standard" — always wins. Learning only fills the gap where the
  owner never chose anything; it never overrides a stated choice.
- Weak or inconsistent evidence learns nothing: the legacy standard
  (morning of, 09:00 local) stands until behaviour is clear.
- The learned time is kept inside the owner's awake stretch when a
  personal-day anchor is ratified; a proposal is never applied here.

Signals are shrunk toward the standard with a small prior, so a handful
of evenings moves the default partway, not to an extreme.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

STANDARD_LEAD_DAYS = 0
STANDARD_LOCAL_MINUTES = 9 * 60
MIN_EFFECTIVE_WEIGHT = 4.0
MIN_CONFIDENCE = 0.5
_PRIOR_WEIGHT = 2.0
_RECENCY_HALF_LIFE_DAYS = 90.0
_ALLOWED_LEAD_DAYS = (0, 1, 2, 3, 7)


@dataclass(frozen=True)
class ReminderSignal:
    """One behavioural observation of when the owner actually acts."""

    kind: str  # "snooze" | "completion"
    local_minutes: int  # time of day the owner chose/acted, local
    lead_days: float  # days before the due date that moment fell
    weight: float
    at: datetime  # naive UTC, for recency decay


@dataclass(frozen=True)
class LearnedTiming:
    lead_days: int
    local_hour: int
    local_minute: int
    confidence: float
    sample_count: int
    evidence: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "lead_days": self.lead_days,
            "local_hour": self.local_hour,
            "local_minute": self.local_minute,
            "local_time": f"{self.local_hour:02d}:{self.local_minute:02d}",
            "confidence": round(self.confidence, 3),
            "sample_count": self.sample_count,
            "evidence": self.evidence,
            "source": "learned_from_behaviour",
        }


def _circular_blend_minutes(
    weighted_minutes: list[tuple[float, float]],
) -> float:
    """Weighted circular mean on a 24h clock, returned as minutes."""
    x = y = 0.0
    for minutes, weight in weighted_minutes:
        angle = 2 * math.pi * (minutes % 1440) / 1440
        x += weight * math.cos(angle)
        y += weight * math.sin(angle)
    if x == 0 and y == 0:
        return float(STANDARD_LOCAL_MINUTES)
    return (math.atan2(y, x) % (2 * math.pi)) * 1440 / (2 * math.pi)


def _circular_deviation(minutes: float, centre: float) -> float:
    diff = abs((minutes - centre) % 1440)
    return min(diff, 1440 - diff)


def _snap_lead(value: float) -> int:
    return min(_ALLOWED_LEAD_DAYS, key=lambda lead: (abs(lead - value), lead))


def learn_timing(
    signals: list[ReminderSignal],
    *,
    now: datetime,
    anchor: dict | None = None,
) -> LearnedTiming | None:
    """Learn (lead_days, local time) from behaviour, or decline.

    ``anchor`` is a ratified personal-day config (or None). A ratified
    wake far from the standard morning is itself evidence: reminders
    belong shortly after wake, not at 09:00 in the middle of sleep.
    """
    weighted: list[tuple[ReminderSignal, float]] = []
    for signal in signals:
        age_days = max(0.0, (now - signal.at).total_seconds() / 86400)
        decay = 0.5 ** (age_days / _RECENCY_HALF_LIFE_DAYS)
        weighted.append((signal, signal.weight * decay))
    effective = sum(weight for _, weight in weighted)

    anchor_minutes: int | None = None
    if anchor:
        from app.services.personal_day import (
            DEFAULT_DIGEST_OFFSET_MINUTES,
            parse_wall_time,
        )

        boundary = parse_wall_time(anchor.get("boundary_time"))
        if boundary is not None:
            offset = anchor.get("digest_offset_minutes")
            offset = (
                int(offset) if isinstance(offset, int)
                and not isinstance(offset, bool) and 0 <= offset <= 720
                else DEFAULT_DIGEST_OFFSET_MINUTES
            )
            anchor_minutes = (
                boundary.hour * 60 + boundary.minute + offset
            ) % 1440
    anchor_is_evidence = (
        anchor_minutes is not None
        and _circular_deviation(anchor_minutes, STANDARD_LOCAL_MINUTES) >= 120
    )

    if effective < MIN_EFFECTIVE_WEIGHT and not anchor_is_evidence:
        return None

    evidence: list[dict[str, Any]] = []
    for kind in ("snooze", "completion", "feedback"):
        rows = [(s, w) for s, w in weighted if s.kind == kind]
        if rows:
            evidence.append({
                "kind": kind,
                "count": len(rows),
                "median_local_minutes": int(median(
                    [s.local_minutes for s, _ in rows])),
                "median_lead_days": round(float(median(
                    [s.lead_days for s, _ in rows])), 2),
            })

    if effective >= MIN_EFFECTIVE_WEIGHT:
        centre = _circular_blend_minutes(
            [(s.local_minutes, w) for s, w in weighted]
        )
        deviation = float(median([
            _circular_deviation(s.local_minutes, centre) for s, _ in weighted
        ]))
        consistency = max(0.0, 1.0 - deviation / 240.0)
        if consistency <= 0.15:
            # Behaviour scattered across the clock teaches no time.
            return None
        blended_minutes = _circular_blend_minutes([
            *[(s.local_minutes, w) for s, w in weighted],
            (STANDARD_LOCAL_MINUTES, _PRIOR_WEIGHT),
        ])
        lead_value = (
            sum(s.lead_days * w for s, w in weighted)
            + STANDARD_LEAD_DAYS * _PRIOR_WEIGHT
        ) / (effective + _PRIOR_WEIGHT)
        confidence = min(0.95, effective / (effective + 3)) * (
            0.5 + 0.5 * consistency
        )
        sample_count = len(weighted)
    else:
        # Anchor-only: wake + digest offset, morning-of lead, modest
        # confidence — the owner ratified this day shape explicitly.
        assert anchor_minutes is not None
        blended_minutes = float(anchor_minutes)
        lead_value = float(STANDARD_LEAD_DAYS)
        confidence = 0.65
        sample_count = 0
        evidence.append({
            "kind": "personal_day_anchor",
            "median_local_minutes": anchor_minutes,
        })

    if anchor_minutes is not None and anchor:
        # Keep the learned buzz inside the awake stretch: if it falls
        # in the ratified sleep window, move it to wake + offset.
        from app.services.personal_day import parse_wall_time, sleep_window

        window = sleep_window(anchor, now.date())
        if window is not None:
            start = window[0].hour * 60 + window[0].minute
            end = window[1].hour * 60 + window[1].minute
            minute = round(blended_minutes) % 1440
            in_sleep = (
                start <= minute < end if start < end
                else minute >= start or minute < end
            )
            if in_sleep:
                blended_minutes = float(anchor_minutes)
                evidence.append({
                    "kind": "moved_out_of_sleep",
                    "median_local_minutes": anchor_minutes,
                })

    if confidence < MIN_CONFIDENCE:
        return None
    total_minutes = round(blended_minutes) % 1440
    # Round to a quarter hour: learned timing should feel like a
    # person's rhythm ("evenings, about 19:00"), not 18:47 precision.
    total_minutes = (round(total_minutes / 15) * 15) % 1440
    return LearnedTiming(
        lead_days=_snap_lead(lead_value),
        local_hour=total_minutes // 60,
        local_minute=total_minutes % 60,
        confidence=confidence,
        sample_count=sample_count,
        evidence=evidence,
    )


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or "UTC"))
    except Exception:
        return ZoneInfo("UTC")


def _local_parts(
    instant_utc: datetime, zone: ZoneInfo, due_day: date,
) -> tuple[int, float]:
    local = instant_utc.replace(tzinfo=UTC).astimezone(zone)
    return local.hour * 60 + local.minute, float((due_day - local.date()).days)


async def gather_signals(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    timezone_name: str | None,
    now: datetime | None = None,
    profile_data: dict | None = None,
) -> list[ReminderSignal]:
    """Behavioural signals already in the record: snoozes + completions.

    Owner-scoped and bounded. A snooze is the owner naming a better
    time; a completion shows when work actually gets done relative to
    its deadline. Dismissals are deliberately not signals — they are
    ambiguous (done elsewhere, not mine, bad time) and learning from
    them would teach silence.
    """
    from app.models.files import Commitment, Notification
    from app.models.subjects import Subject
    from app.services.commitments import commitment_local_due_date
    from app.services.subjects import subject_is_open

    # Sealed partitions (megaloop Y) teach nothing: behaviour recorded
    # about a revoked/ended subject must not keep shaping reminders.
    sealed_subject_ids = {
        row.id for row in (await session.execute(
            select(Subject).where(Subject.owner_user_id == owner_user_id)
        )).scalars() if not subject_is_open(row)
    }

    now = now or datetime.now(UTC).replace(tzinfo=None)
    zone = _zone(timezone_name)
    since = now - timedelta(days=365)
    signals: list[ReminderSignal] = []

    notices = list((await session.execute(
        select(Notification).where(
            Notification.owner_user_id == owner_user_id,
            Notification.created_at >= since,
            col(Notification.idempotency_key).like("snooze:%"),
        ).order_by(col(Notification.created_at).desc()).limit(300)
    )).scalars())
    commitment_ids = {
        row.commitment_id for row in notices if row.commitment_id
    }
    original_ids: set[uuid.UUID] = set()
    for row in notices:
        raw = ((row.payload or {}).get("delivery") or {}).get("snooze_of")
        try:
            original_ids.add(uuid.UUID(str(raw)))
        except (TypeError, ValueError):
            continue
    commitments: dict[uuid.UUID, Commitment] = {}
    if commitment_ids:
        commitments = {
            row.id: row for row in (await session.execute(
                select(Commitment).where(col(Commitment.id).in_(commitment_ids))
            )).scalars()
        }
    originals: dict[uuid.UUID, Notification] = {}
    if original_ids:
        originals = {
            row.id: row for row in (await session.execute(
                select(Notification).where(col(Notification.id).in_(original_ids))
            )).scalars()
        }
    for row in notices:
        commitment = commitments.get(row.commitment_id) if row.commitment_id else None
        if commitment is None or commitment.subject_id in sealed_subject_ids:
            continue
        due_text = commitment_local_due_date(commitment)
        if not due_text:
            continue
        try:
            due_day = date.fromisoformat(due_text)
        except ValueError:
            continue
        minutes, lead = _local_parts(row.scheduled_for, zone, due_day)
        if not -1 <= lead <= 14:
            continue
        raw_original = ((row.payload or {}).get("delivery") or {}).get(
            "snooze_of")
        try:
            original = originals.get(uuid.UUID(str(raw_original)))
        except (TypeError, ValueError):
            original = None
        delta_minutes = (
            (row.scheduled_for - original.scheduled_for).total_seconds() / 60
            if original is not None else 0
        )
        # A 10-minute snooze mostly accepts the original time; pushing
        # hours later is a clear statement about when reminders land.
        weight = 1.5 if delta_minutes >= 240 else 0.8 if delta_minutes >= 60 else 0.3
        signals.append(ReminderSignal(
            kind="snooze", local_minutes=minutes, lead_days=lead,
            weight=weight, at=row.created_at,
        ))

    completed = list((await session.execute(
        select(Commitment).where(
            Commitment.owner_user_id == owner_user_id,
            Commitment.status == "completed",
            col(Commitment.completed_at).is_not(None),
            col(Commitment.completed_at) >= since,
        ).order_by(col(Commitment.completed_at).desc()).limit(300)
    )).scalars())
    for row in completed:
        if row.completed_at is None or row.subject_id in sealed_subject_ids:
            continue
        due_text = commitment_local_due_date(row)
        if not due_text:
            continue
        try:
            due_day = date.fromisoformat(due_text)
        except ValueError:
            continue
        minutes, lead = _local_parts(row.completed_at, zone, due_day)
        if not -2 <= lead <= 14:
            continue
        signals.append(ReminderSignal(
            kind="completion", local_minutes=minutes, lead_days=lead,
            weight=1.0, at=row.completed_at,
        ))

    # Explicit too-early/too-late taps on a reminder (REAUDIT-c7 item
    # 9): the owner naming the direction is the clearest signal there
    # is, recorded at tap time as the timing they asked for instead.
    # "Never for this" is deliberately not recorded here — like a
    # dismissal it is ambiguous, and learning silence from it would
    # teach the wrong lesson.
    for entry in (profile_data or {}).get("reminder_feedback") or []:
        if not isinstance(entry, dict):
            continue
        subject_id = entry.get("subject_id")
        try:
            if subject_id and uuid.UUID(str(subject_id)) in sealed_subject_ids:
                continue
            at = datetime.fromisoformat(str(entry["at"]))
            minutes = int(entry["local_minutes"])
            lead = float(entry["lead_days"])
        except (KeyError, TypeError, ValueError):
            continue
        if at < since or not 0 <= minutes < 1440 or not -1 <= lead <= 14:
            continue
        signals.append(ReminderSignal(
            kind="feedback", local_minutes=minutes, lead_days=lead,
            weight=1.5, at=at,
        ))
    return signals


async def learned_timing_for_owner(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    profile: Any | None = None,
    now: datetime | None = None,
) -> LearnedTiming | None:
    """Learned timing for one owner from record + ratified anchor."""
    from app.models.planning import PlanningProfile
    from app.services.personal_day import anchor_config

    if profile is None:
        profile = (await session.execute(
            select(PlanningProfile).where(
                PlanningProfile.owner_user_id == owner_user_id,
            )
        )).scalars().first()
    now = now or datetime.now(UTC).replace(tzinfo=None)
    signals = await gather_signals(
        session, owner_user_id,
        timezone_name=profile.timezone if profile else "UTC", now=now,
        profile_data=profile.data if profile else None,
    )
    return learn_timing(
        signals, now=now,
        anchor=anchor_config(profile.data if profile else None),
    )



# One tap moves a reminder one rung. The rungs are the timings the old
# preset list offered (morning/evening, day-before/morning-of, hours
# before), ordered earliest to latest — correction on the reminder
# itself replaces choosing among them in Settings.
FEEDBACK_LADDER: tuple[dict[str, int], ...] = (
    {"lead_days": 3, "local_hour": 9, "local_minute": 0},
    {"lead_days": 2, "local_hour": 9, "local_minute": 0},
    {"lead_days": 1, "local_hour": 9, "local_minute": 0},
    {"lead_days": 1, "local_hour": 19, "local_minute": 0},
    {"lead_days": 0, "local_hour": 9, "local_minute": 0},
    {"lead_days": 0, "local_hour": 19, "local_minute": 0},
    {"lead_minutes": 120},
    {"lead_minutes": 30},
)


def _rung_sort_key(rung: dict[str, int]) -> float:
    """Minutes before the due moment, roughly; larger = earlier."""
    if "lead_minutes" in rung:
        return float(rung["lead_minutes"])
    return rung["lead_days"] * 1440 + (1440 - (
        rung["local_hour"] * 60 + rung.get("local_minute", 0)))


def shift_timing(
    current: dict[str, int] | None, label: str, *, has_due_time: bool,
) -> dict[str, int]:
    """Move one rung later (too_early) or earlier (too_late).

    ``current`` is the commitment's stamped timing (lead_days /
    local_hour / local_minute / lead_minutes), or None for the
    standard morning-of. Date-only deadlines have no due time, so
    the hours-before rungs do not exist for them.
    """
    rungs = [r for r in FEEDBACK_LADDER
             if has_due_time or "lead_minutes" not in r]
    if current and "lead_minutes" in current:
        key = float(current["lead_minutes"])
    elif current and "lead_days" in current:
        key = _rung_sort_key({
            "lead_days": int(current["lead_days"]),
            "local_hour": int(current.get("local_hour", 9)),
            "local_minute": int(current.get("local_minute", 0)),
        })
    else:
        key = _rung_sort_key({"lead_days": STANDARD_LEAD_DAYS,
                              "local_hour": 9, "local_minute": 0})
    keys = [_rung_sort_key(r) for r in rungs]
    # Nearest rung to the current timing; ties go to the earlier rung
    # so a too-early tap always visibly moves later.
    index = min(range(len(rungs)),
                key=lambda i: (abs(keys[i] - key), -keys[i]))
    if label == "too_early":
        index = min(index + 1, len(rungs) - 1)
    elif label == "too_late":
        index = max(index - 1, 0)
    else:
        raise ValueError(f"unknown reminder feedback label {label!r}")
    return dict(rungs[index])


__all__ = [
    "FEEDBACK_LADDER",
    "MIN_CONFIDENCE",
    "MIN_EFFECTIVE_WEIGHT",
    "LearnedTiming",
    "ReminderSignal",
    "gather_signals",
    "learn_timing",
    "learned_timing_for_owner",
    "shift_timing",
]
