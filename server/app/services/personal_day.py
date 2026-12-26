"""Personal day: a sleep/shift-anchored day boundary (any-life P0-2).

A "day" is the stretch between one wake and the next, not a calendar
date. The anchor (wake/boundary wall time, optional sleep window,
optional dated segments for rotating rosters) lives in
``PlanningProfile.data["personal_day"]`` once ratified. A *proposal*
lives under ``personal_day_proposal`` and changes nothing until the
owner ratifies it: inference proposes with evidence + confidence, the
human decides, corrections stick (north star).

Unconfigured owners keep exact legacy behaviour: boundary 00:00 local,
i.e. the calendar day every existing surface already used.

All instants in/out are naive UTC, per codebase convention. Wall times
are resolved through :func:`resolve_wall_time`, which discloses DST
nonexistent/ambiguous resolutions instead of silently shifting.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

DEFAULT_BOUNDARY = time(0, 0)
DEFAULT_DIGEST_OFFSET_MINUTES = 60


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(str(name or "UTC"))
    except Exception:
        return ZoneInfo("UTC")


def parse_wall_time(value: object) -> time | None:
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    if not isinstance(value, str):
        return None
    try:
        parsed = time.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed.replace(second=0, microsecond=0)


def resolve_wall_time(day: date, wall: time, zone: ZoneInfo) -> tuple[datetime, str | None]:
    """Resolve a local wall time to naive UTC, disclosing DST edge cases.

    Returns ``(instant_utc_naive, flag)`` where flag is ``None`` normally,
    ``"nonexistent_shifted_forward"`` for a spring-forward gap time
    (shifted forward by the gap, never silently), or
    ``"ambiguous_first_occurrence"`` for a fall-back repeated time.
    """
    naive = datetime.combine(day, wall)
    candidates: list[datetime] = []
    for fold in (0, 1):
        aware = naive.replace(tzinfo=zone, fold=fold)
        instant = aware.astimezone(UTC)
        # Round-trip: a real wall time maps back to itself.
        if instant.astimezone(zone).replace(tzinfo=None) == naive:
            candidates.append(instant.replace(tzinfo=None))
    unique = sorted(set(candidates))
    if len(unique) == 1:
        return unique[0], None
    if len(unique) > 1:
        return unique[0], "ambiguous_first_occurrence"
    # Nonexistent: the gap length is the offset change across the jump.
    before = (naive - timedelta(hours=3)).replace(tzinfo=zone).utcoffset()
    after = (naive + timedelta(hours=3)).replace(tzinfo=zone).utcoffset()
    gap = (after or timedelta()) - (before or timedelta())
    shifted = naive + gap if gap > timedelta() else naive + timedelta(hours=1)
    return shifted.replace(tzinfo=zone).astimezone(UTC).replace(tzinfo=None), (
        "nonexistent_shifted_forward"
    )


@dataclass(frozen=True)
class PersonalDay:
    label: date  # local date on which this personal day started (wake date)
    start_utc: datetime
    end_utc: datetime  # next personal day's start (exclusive)
    boundary_time: time
    source: str  # "ratified" | "default"
    confidence: float | None = None
    segment_label: str | None = None
    boundary_flag: str | None = None  # DST disclosure for the start wall time

    def contains(self, instant_utc: datetime) -> bool:
        return self.start_utc <= instant_utc < self.end_utc

    def as_dict(self) -> dict:
        return {
            "label": self.label.isoformat(),
            "start_at": self.start_utc.replace(tzinfo=UTC).isoformat(),
            "end_at": self.end_utc.replace(tzinfo=UTC).isoformat(),
            "boundary_time": self.boundary_time.strftime("%H:%M"),
            "source": self.source,
            "confidence": self.confidence,
            "segment_label": self.segment_label,
            "boundary_flag": self.boundary_flag,
        }


def anchor_config(profile_data: dict | None) -> dict | None:
    """Ratified anchor config from profile data, or None (legacy calendar)."""
    raw = (profile_data or {}).get("personal_day")
    if not isinstance(raw, dict):
        return None
    if parse_wall_time(raw.get("boundary_time")) is None and not raw.get("segments"):
        return None
    return raw


def _segment_for(config: dict, day: date) -> dict | None:
    chosen: dict | None = None
    chosen_from: date | None = None
    for segment in config.get("segments") or []:
        if not isinstance(segment, dict):
            continue
        try:
            from_date = date.fromisoformat(str(segment.get("from_date")))
        except (TypeError, ValueError):
            continue
        if (
            from_date <= day
            and (chosen_from is None or from_date > chosen_from)
            and parse_wall_time(segment.get("boundary_time")) is not None
        ):
            chosen, chosen_from = segment, from_date
    return chosen


def _boundary_for(config: dict | None, day: date) -> tuple[time, dict | None]:
    if config:
        segment = _segment_for(config, day)
        if segment is not None:
            return parse_wall_time(segment["boundary_time"]) or DEFAULT_BOUNDARY, segment
        boundary = parse_wall_time(config.get("boundary_time"))
        if boundary is not None:
            return boundary, None
    return DEFAULT_BOUNDARY, None


def _candidate_starts(
    now_utc: datetime, zone: ZoneInfo, config: dict | None,
) -> list[tuple[datetime, date, time, dict | None, str | None]]:
    local_date = now_utc.replace(tzinfo=UTC).astimezone(zone).date()
    starts = []
    for offset in range(-4, 5):
        day = local_date + timedelta(days=offset)
        boundary, segment = _boundary_for(config, day)
        start, flag = resolve_wall_time(day, boundary, zone)
        starts.append((start, day, boundary, segment, flag))
    starts.sort(key=lambda item: item[0])
    # Segment changes can make two labels share a start; keep the later label.
    deduped: list[tuple[datetime, date, time, dict | None, str | None]] = []
    for item in starts:
        if deduped and deduped[-1][0] == item[0]:
            deduped[-1] = item
        else:
            deduped.append(item)
    return deduped


def resolve_personal_day(
    now_utc: datetime, timezone_name: str | None, config: dict | None,
) -> PersonalDay:
    """The personal day containing ``now_utc`` (naive UTC)."""
    zone = _zone(timezone_name)
    starts = _candidate_starts(now_utc, zone, config)
    current = starts[0]
    following = starts[-1]
    for index, item in enumerate(starts):
        if item[0] <= now_utc:
            current = item
            following = starts[min(index + 1, len(starts) - 1)]
    start, label, boundary, segment, flag = current
    return PersonalDay(
        label=label,
        start_utc=start,
        end_utc=following[0],
        boundary_time=boundary,
        source="ratified" if config else "default",
        confidence=(config or {}).get("confidence"),
        segment_label=(segment or {}).get("label"),
        boundary_flag=flag,
    )


def personal_day_label(
    instant_utc: datetime, timezone_name: str | None, config: dict | None,
) -> date:
    return resolve_personal_day(instant_utc, timezone_name, config).label


def sleep_window(config: dict | None, day: date) -> tuple[time, time] | None:
    """(sleep_start, sleep_end) wall times for a personal-day label date."""
    if not config:
        return None
    segment = _segment_for(config, day) or {}
    start = parse_wall_time(segment.get("sleep_start") or config.get("sleep_start"))
    end = parse_wall_time(segment.get("sleep_end") or config.get("sleep_end"))
    if start is None or end is None or start == end:
        return None
    return start, end


def _in_wall_window(wall: time, start: time, end: time) -> bool:
    if start < end:
        return start <= wall < end
    return wall >= start or wall < end


def is_in_sleep(
    instant_utc: datetime, timezone_name: str | None, config: dict | None,
) -> bool:
    zone = _zone(timezone_name)
    local = instant_utc.replace(tzinfo=UTC).astimezone(zone)
    window = sleep_window(config, resolve_personal_day(instant_utc, timezone_name, config).label)
    if window is None:
        # Sleep may belong to the segment that started yesterday's label.
        window = sleep_window(config, local.date())
    return bool(window and _in_wall_window(local.time(), *window))


def shift_out_of_sleep(
    scheduled_utc: datetime,
    timezone_name: str | None,
    config: dict | None,
    *,
    deadline_utc: datetime | None = None,
) -> tuple[datetime, str | None]:
    """Move a notification out of the sleep window; never wake the owner.

    Prefers wake time (sleep end) when it still precedes the deadline;
    otherwise fires just before sleep starts. Returns (instant, reason).
    """
    if not config or not is_in_sleep(scheduled_utc, timezone_name, config):
        return scheduled_utc, None
    zone = _zone(timezone_name)
    local = scheduled_utc.replace(tzinfo=UTC).astimezone(zone)
    label = resolve_personal_day(scheduled_utc, timezone_name, config).label
    window = sleep_window(config, label) or sleep_window(config, local.date())
    if window is None:
        return scheduled_utc, None
    sleep_start, sleep_end = window
    # Wake instant: the next occurrence of sleep_end at/after scheduled.
    wake_day = local.date()
    wake, _ = resolve_wall_time(wake_day, sleep_end, zone)
    if wake <= scheduled_utc:
        wake, _ = resolve_wall_time(wake_day + timedelta(days=1), sleep_end, zone)
    if deadline_utc is None or wake < deadline_utc:
        return wake, "deferred_to_wake"
    # Wake would miss the deadline: fire just before this sleep began.
    start_day = local.date()
    start, _ = resolve_wall_time(start_day, sleep_start, zone)
    if start > scheduled_utc:
        start, _ = resolve_wall_time(start_day - timedelta(days=1), sleep_start, zone)
    return start - timedelta(minutes=1), "moved_before_sleep"


def next_digest_instant(
    now_utc: datetime, timezone_name: str | None, config: dict | None,
) -> tuple[datetime, date]:
    """Next anchored digest instant and the personal-day label it belongs to.

    Anchored digest = personal-day start + ``digest_offset_minutes``
    (default 60: shortly after wake, whenever wake is). Callers with no
    anchor keep the legacy calendar digest_hour path.
    """
    offset = timedelta(minutes=int(
        (config or {}).get("digest_offset_minutes") or DEFAULT_DIGEST_OFFSET_MINUTES
    ))
    today = resolve_personal_day(now_utc, timezone_name, config)
    candidate = today.start_utc + offset
    if candidate > now_utc:
        return candidate, today.label
    tomorrow = resolve_personal_day(today.end_utc, timezone_name, config)
    return tomorrow.start_utc + offset, tomorrow.label


# ---------------------------------------------------------------- inference

@dataclass
class AnchorProposal:
    boundary_time: time
    sleep_start: time | None = None
    sleep_end: time | None = None
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    source: str = "inferred"

    def as_dict(self) -> dict:
        return {
            "boundary_time": self.boundary_time.strftime("%H:%M"),
            "sleep_start": self.sleep_start.strftime("%H:%M") if self.sleep_start else None,
            "sleep_end": self.sleep_end.strftime("%H:%M") if self.sleep_end else None,
            "confidence": round(self.confidence, 3),
            "evidence": self.evidence,
            "source": self.source,
            "status": "proposed",
        }


def _circular_median_minutes(values: list[float]) -> float:
    """Median on a 24h clock: rotate so the densest cluster is central."""
    if not values:
        return 0.0
    best: tuple[float, float] | None = None
    for pivot in values:
        rotated = sorted((value - pivot) % 1440 for value in values)
        med = median(rotated)
        spread = median([abs(item - med) for item in rotated])
        if best is None or spread < best[0]:
            best = (spread, (pivot + med) % 1440)
    return best[1] if best else 0.0


def _minutes_to_time(minutes: float) -> time:
    total = round(minutes) % 1440
    return time(total // 60, total % 60)


def propose_from_sleep_windows(
    windows: list[tuple[datetime, datetime]], timezone_name: str | None,
) -> AnchorProposal | None:
    """Propose an anchor from observed sleep intervals (naive UTC pairs)."""
    zone = _zone(timezone_name)
    wakes: list[float] = []
    starts: list[float] = []
    for start_utc, end_utc in windows:
        if end_utc <= start_utc or end_utc - start_utc > timedelta(hours=16):
            continue
        wake_local = end_utc.replace(tzinfo=UTC).astimezone(zone)
        start_local = start_utc.replace(tzinfo=UTC).astimezone(zone)
        wakes.append(wake_local.hour * 60 + wake_local.minute)
        starts.append(start_local.hour * 60 + start_local.minute)
    if len(wakes) < 3:
        return None
    wake_minutes = _circular_median_minutes(wakes)
    deviations = [min(abs(w - wake_minutes), 1440 - abs(w - wake_minutes)) for w in wakes]
    consistency = max(0.0, 1.0 - median(deviations) / 180.0)
    confidence = min(0.95, len(wakes) / (len(wakes) + 3)) * (0.4 + 0.6 * consistency)
    boundary = _minutes_to_time(wake_minutes)
    return AnchorProposal(
        boundary_time=boundary,
        sleep_start=_minutes_to_time(_circular_median_minutes(starts)),
        sleep_end=boundary,
        confidence=confidence,
        evidence=[
            f"{len(wakes)} observed sleep windows; median wake "
            f"{boundary.strftime('%H:%M')} local",
            f"typical wake deviation {int(median(deviations))} minutes",
        ],
        source="sleep_windows",
    )


def propose_from_quiet_hours(quiet_hours: dict | None) -> AnchorProposal | None:
    start = parse_wall_time((quiet_hours or {}).get("start"))
    end = parse_wall_time((quiet_hours or {}).get("end"))
    if start is None or end is None or start == end:
        return None
    return AnchorProposal(
        boundary_time=end,
        sleep_start=start,
        sleep_end=end,
        confidence=0.8,
        evidence=[
            f"quiet hours you set ({start.strftime('%H:%M')}-"
            f"{end.strftime('%H:%M')}) imply wake at {end.strftime('%H:%M')}"
        ],
        source="quiet_hours",
    )


def propose_from_activity(
    timestamps_utc: list[datetime], timezone_name: str | None,
) -> AnchorProposal | None:
    """Propose from the longest recurring daily inactivity gap.

    Weak evidence by design (captures are sparse): confidence stays low
    and the proposal is never applied without ratification.
    """
    zone = _zone(timezone_name)
    local = [item.replace(tzinfo=UTC).astimezone(zone) for item in timestamps_utc]
    days = {item.date() for item in local}
    if len(days) < 5 or len(local) < 20:
        return None
    bins = [0] * 48  # 30-minute bins
    for item in local:
        bins[item.hour * 2 + item.minute // 30] += 1
    quiet_threshold = max(1, int(0.02 * len(local)))
    quiet = [count <= quiet_threshold for count in bins]
    # Longest wrapping run of quiet bins.
    best_run: tuple[int, int] | None = None  # (length, start_bin)
    for start_bin in range(48):
        length = 0
        while length < 48 and quiet[(start_bin + length) % 48]:
            length += 1
        if best_run is None or length > best_run[0]:
            best_run = (length, start_bin)
    if best_run is None or best_run[0] < 8:  # < 4 quiet hours: no signal
        return None
    length, start_bin = best_run
    sleep_start = _minutes_to_time(start_bin * 30)
    boundary = _minutes_to_time(((start_bin + length) % 48) * 30)
    confidence = min(0.6, 0.3 + 0.02 * len(days))
    return AnchorProposal(
        boundary_time=boundary,
        sleep_start=sleep_start,
        sleep_end=boundary,
        confidence=confidence,
        evidence=[
            f"little recorded activity {sleep_start.strftime('%H:%M')}-"
            f"{boundary.strftime('%H:%M')} across {len(days)} days "
            f"({len(local)} captures/events)",
        ],
        source="activity_gap",
    )


def _agree(left: time, right: time, within_minutes: int = 60) -> bool:
    diff = abs((left.hour * 60 + left.minute) - (right.hour * 60 + right.minute))
    return min(diff, 1440 - diff) <= within_minutes


async def propose_personal_day(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> AnchorProposal | None:
    """Best available proposal from evidence already in the record.

    Quiet hours (owner-stated) outrank activity gaps (inferred); when
    both agree, confidence rises. Only the owner's own captures count:
    other-actor/unknown captures are quarantined from inference.
    """
    from app.models.captures import Capture
    from app.models.planning import PlanningProfile

    profile = (
        await session.execute(
            select(PlanningProfile).where(
                PlanningProfile.owner_user_id == owner_user_id,
            )
        )
    ).scalars().first()
    timezone_name = profile.timezone if profile else "UTC"
    quiet_proposal = propose_from_quiet_hours(profile.quiet_hours if profile else None)
    since = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=28)
    rows = list(
        (
            await session.execute(
                select(Capture.captured_at).where(
                    Capture.user_id == owner_user_id,
                    Capture.actor_kind == "owner",
                    Capture.captured_at >= since,
                ).order_by(col(Capture.captured_at))
            )
        ).scalars()
    )
    activity_proposal = propose_from_activity(rows, timezone_name)
    if quiet_proposal and activity_proposal:
        if _agree(quiet_proposal.boundary_time, activity_proposal.boundary_time):
            quiet_proposal.confidence = min(0.95, quiet_proposal.confidence + 0.1)
            quiet_proposal.evidence += activity_proposal.evidence
        return quiet_proposal
    return quiet_proposal or activity_proposal


async def owner_anchor(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> tuple[dict | None, str]:
    """(ratified config or None, timezone name) for one owner."""
    from app.models.planning import PlanningProfile

    profile = (
        await session.execute(
            select(PlanningProfile).where(
                PlanningProfile.owner_user_id == owner_user_id,
            )
        )
    ).scalars().first()
    if profile is None:
        return None, "UTC"
    return anchor_config(profile.data), profile.timezone or "UTC"


def validate_anchor_payload(payload: dict) -> dict:
    """Normalize a ratified anchor payload or raise ValueError."""
    boundary = parse_wall_time(payload.get("boundary_time"))
    segments_raw = payload.get("segments") or []
    if boundary is None and not segments_raw:
        raise ValueError("boundary_time (HH:MM) is required")
    segments = []
    for segment in segments_raw:
        if not isinstance(segment, dict):
            raise ValueError("segments must be objects")
        seg_boundary = parse_wall_time(segment.get("boundary_time"))
        try:
            from_date = date.fromisoformat(str(segment.get("from_date")))
        except (TypeError, ValueError) as exc:
            raise ValueError("segment from_date must be YYYY-MM-DD") from exc
        if seg_boundary is None:
            raise ValueError("segment boundary_time (HH:MM) is required")
        entry: dict = {
            "from_date": from_date.isoformat(),
            "boundary_time": seg_boundary.strftime("%H:%M"),
        }
        for key in ("sleep_start", "sleep_end"):
            parsed = parse_wall_time(segment.get(key))
            if segment.get(key) is not None and parsed is None:
                raise ValueError(f"segment {key} must be HH:MM")
            if parsed is not None:
                entry[key] = parsed.strftime("%H:%M")
        if segment.get("label"):
            entry["label"] = str(segment["label"])[:80]
        segments.append(entry)
    config: dict = {"segments": segments, "source": "ratified"}
    if boundary is not None:
        config["boundary_time"] = boundary.strftime("%H:%M")
    for key in ("sleep_start", "sleep_end"):
        parsed = parse_wall_time(payload.get(key))
        if payload.get(key) is not None and parsed is None:
            raise ValueError(f"{key} must be HH:MM")
        if parsed is not None:
            config[key] = parsed.strftime("%H:%M")
    offset = payload.get("digest_offset_minutes")
    if offset is not None:
        if not isinstance(offset, int) or isinstance(offset, bool) or not 0 <= offset <= 720:
            raise ValueError("digest_offset_minutes must be 0-720")
        config["digest_offset_minutes"] = offset
    confidence = payload.get("confidence")
    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
        config["confidence"] = max(0.0, min(1.0, float(confidence)))
    evidence = payload.get("evidence")
    if isinstance(evidence, list):
        config["evidence"] = [str(item)[:300] for item in evidence[:10]]
    return config


__all__ = [
    "AnchorProposal",
    "PersonalDay",
    "anchor_config",
    "is_in_sleep",
    "next_digest_instant",
    "owner_anchor",
    "parse_wall_time",
    "personal_day_label",
    "propose_from_activity",
    "propose_from_quiet_hours",
    "propose_from_sleep_windows",
    "propose_personal_day",
    "resolve_personal_day",
    "resolve_wall_time",
    "shift_out_of_sleep",
    "sleep_window",
    "validate_anchor_payload",
]

