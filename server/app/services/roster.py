"""Roster photo/text ingestion -> inferred shifts, proposed for ratification (AZ).

Infer-don't-define: the owner never declares a job, employer, shift names
or a rotation. A photographed roster (its OCR text) or pasted roster text
is read as a document that teaches its own vocabulary:

* a legend in the document ("N = 19:00-07:00") defines its codes;
* explicit time ranges are taken as written;
* a bare code with no legend stays a dated shift with *unknown* times --
  times are never invented;
* a repeating code sequence is detected from the sequence itself and one
  further cycle is projected, flagged ``projected``;
* a multi-person grid proposes its rows; picking your row is ratification
  of an inference, not defining a taxonomy.

Nothing here applies itself. ``propose_roster`` stores a proposal on the
planning profile; the ratified roster (and shift commitments) change only
on ``ratify_roster``. A new roster that disagrees with the ratified one
for future dates is reported as a rotation change in the proposal, and
ratifying supersedes future shift commitments while keeping the past.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.files import Commitment
from app.models.planning import PlanningProfile

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"])}
_TIME = r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?"
_RANGE_RE = re.compile(rf"{_TIME}\s*[-–—to]+\s*{_TIME}", re.I)
_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_MONTH_DAY_RE = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b", re.I)
_DAY_MONTH_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?(?:,?\s+(\d{4}))?\b", re.I)
_LEGEND_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9]{0,3})\s*[:=]\s*(.+?)\s*$")
_OFF_WORDS = {"off", "rest", "leave", "holiday", "vacation", "—", "-", "x"}


def _clock(h: str, m: str | None, ampm: str | None) -> time | None:
    hour = int(h)
    if ampm:
        if hour > 12:
            return None
        hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
    if hour > 23 or int(m or 0) > 59:
        return None
    return time(hour, int(m or 0))


def _range(text: str) -> tuple[time, time] | None:
    match = _RANGE_RE.search(text or "")
    if not match:
        return None
    start = _clock(match.group(1), match.group(2), match.group(3))
    end = _clock(match.group(4), match.group(5), match.group(6))
    return (start, end) if start and end else None


def _dates_in(text: str, reference: date) -> list[tuple[date, int, int]]:
    found: list[tuple[date, int, int]] = []
    for m in _ISO_RE.finditer(text):
        try:
            found.append((date(int(m[1]), int(m[2]), int(m[3])), m.start(), m.end()))
        except ValueError:
            pass
    for regex, month_first in ((_MONTH_DAY_RE, True), (_DAY_MONTH_RE, False)):
        for m in regex.finditer(text):
            month = _MONTHS[m[1][:3].lower()] if month_first else _MONTHS[m[2][:3].lower()]
            day = int(m[2]) if month_first else int(m[1])
            year = int(m[3]) if m[3] else reference.year
            try:
                when = date(year, month, day)
            except ValueError:
                continue
            if not m[3] and (reference - when).days > 183:
                when = date(year + 1, month, day)  # next year's roster, not last
            found.append((when, m.start(), m.end()))
    found.sort(key=lambda item: item[1])
    deduped: list[tuple[date, int, int]] = []
    for item in found:
        if not deduped or item[1] >= deduped[-1][2]:
            deduped.append(item)
    return deduped


def _shift(day: date, code: str | None, window, confidence: float,
           evidence: str, projected: bool = False) -> dict:
    start = end = None
    if window:
        start_dt = datetime.combine(day, window[0])
        end_dt = datetime.combine(day, window[1])
        if end_dt <= start_dt:  # overnight, as written
            end_dt += timedelta(days=1)
        start, end = start_dt.isoformat(), end_dt.isoformat()
    return {"date": day.isoformat(), "code": code, "start_at": start,
            "end_at": end, "times_known": bool(window),
            "confidence": round(min(confidence, 0.86), 2),
            "evidence": evidence.strip()[:200], "projected": projected}


def parse_roster_text(text: str, *, reference: date | None = None,
                      owner_labels: list[str] | None = None) -> dict:
    """Parse roster text into a proposal dict. Pure; creates nothing."""
    reference = reference or datetime.now(UTC).date()
    lines = [ln.rstrip() for ln in (text or "").splitlines() if ln.strip()]
    legend: dict[str, tuple[time, time] | None] = {}
    for line in lines:
        m = _LEGEND_RE.match(line)
        if m and not _dates_in(line, reference):
            window = _range(m[2])
            if window or m[2].strip().lower() in _OFF_WORDS:
                legend[m[1].upper()] = window

    rows: dict[str, list[dict]] = {}
    off_days: dict[str, list[str]] = {}
    header_dates: list[date] = []
    for line in lines:
        if _LEGEND_RE.match(line) and _range(line) and not _dates_in(line, reference):
            continue
        dates = _dates_in(line, reference)
        if len(dates) >= 3 and not _range(line):
            header_dates = [d for d, _, _ in dates]  # grid column header
            continue
        if header_dates and not dates:
            tokens = line.replace("|", " ").split()
            codes = [t for t in tokens if t.upper() in legend
                     or t.lower() in _OFF_WORDS
                     or (not legend and re.fullmatch(r"[A-Z]{1,2}", t))]
            name_tokens = tokens[:len(tokens) - len(codes)] if codes else tokens
            if codes and len(codes) >= 2 and name_tokens:
                label = " ".join(name_tokens)
                for day, code in zip(header_dates, codes):
                    if code.lower() in _OFF_WORDS or legend.get(code.upper(), "x") is None:
                        off_days.setdefault(label, []).append(day.isoformat())
                    else:
                        rows.setdefault(label, []).append(_shift(
                            day, code.upper(), legend.get(code.upper()),
                            0.78 if code.upper() in legend else 0.45, line))
                continue
        if len(dates) == 1:
            day = dates[0][0]
            rest = (line[:dates[0][1]] + " " + line[dates[0][2]:]).strip(" :|-")
            window = _range(rest)
            code_match = re.search(r"\b([A-Za-z][A-Za-z0-9]{0,3})\b", rest)
            code = code_match[1].upper() if code_match else None
            if rest.lower() in _OFF_WORDS or (code and code in legend
                                              and legend[code] is None and not window):
                off_days.setdefault("", []).append(day.isoformat())
            elif window or code:
                rows.setdefault("", []).append(_shift(
                    day, code if not window else (code if code in legend else None),
                    window or legend.get(code or ""),
                    0.86 if window else (0.78 if code in legend else 0.45), line))

    for label in rows:
        rows[label].sort(key=lambda s: s["date"])
    labels = [label for label in rows if label]
    owner_match = next((label for label in labels
                        if any(label.casefold() == o.casefold()
                               or o.casefold() in label.casefold()
                               for o in (owner_labels or []) if o)), None)
    selected = owner_match or (labels[0] if len(labels) == 1 else "" if "" in rows else None)
    shifts = rows.get(selected, []) if selected is not None else []
    cycle = _detect_cycle(shifts, off_days.get(selected or '', []))
    projected: list[dict] = []
    if cycle and shifts:
        last = date.fromisoformat(shifts[-1]["date"])
        by_code = {s["code"]: s for s in shifts if s["code"]}
        for i, code in enumerate(cycle):
            day = last + timedelta(days=i + 1)
            if code is None:
                continue
            template = by_code.get(code, {})
            window = None
            if template.get("start_at"):
                window = (datetime.fromisoformat(template["start_at"]).time(),
                          datetime.fromisoformat(template["end_at"]).time())
            projected.append(_shift(day, code, window, 0.5,
                                    "projected from repeating pattern", True))
    proposal = {
        "shifts": shifts, "projected_shifts": projected,
        "off_days": off_days.get(selected or "", []),
        "row_labels": labels, "selected_row": selected,
        "needs_row_choice": selected is None and bool(labels),
        "rows": {label: rows[label] for label in labels} if len(labels) > 1 else {},
        "legend_codes": sorted(legend), "cycle": cycle,
        "confidence": round(max((s["confidence"] for s in shifts), default=0.0), 2),
        "sentence": _sentence(shifts, selected, labels),
    }
    proposal["proposal_id"] = hashlib.sha256(
        repr(sorted((s["date"], s["code"], s["start_at"]) for s in shifts)
             + [(selected or "")]).encode()).hexdigest()[:32]
    return proposal


def _sentence(shifts: list[dict], selected, labels: list[str]) -> str:
    if selected is None and labels:
        return (f"This looks like a roster for {len(labels)} people. "
                "Which row is yours? Nothing is applied until you say.")
    if not shifts:
        return "No shifts could be read from that yet. Nothing was invented."
    known = sum(1 for s in shifts if s["times_known"])
    return (f"Looks like {len(shifts)} shifts from {shifts[0]['date']} to "
            f"{shifts[-1]['date']} ({known} with times read). "
            "Nothing changes until you say this is right.")


def _detect_cycle(shifts: list[dict], off_days: list[str] | None = None) -> list[str | None] | None:
    if len(shifts) < 4:
        return None
    by_date = {date.fromisoformat(s["date"]): s["code"] for s in shifts}
    for off in off_days or []:
        by_date.setdefault(date.fromisoformat(off), None)
    start, end = min(by_date), max(by_date)
    sequence = [by_date.get(start + timedelta(days=i))
                for i in range((end - start).days + 1)]
    for period in range(2, 15):
        if len(sequence) >= period * 2 and all(
                sequence[i] == sequence[i % period] for i in range(len(sequence))):
            return sequence[:period]
    return None


def roster_shape_evidence(proposal: dict) -> list[str] | None:
    """Evidence lines if a parsed document is roster-*shaped*, else None (CV).

    Auto-discovery gate for photographed/read captures. Structural only --
    no job/employer/shift vocabulary, the document must teach its own
    shape one of three ways:

    * a multi-person grid: >=2 named rows of dated codes (row pick is
      still the ratification; nothing is applied by noticing);
    * its own legend: >=2 dated shifts using codes the document itself
      defines ("N = 19:00-07:00");
    * explicit time ranges that repeat like shifts: >=4 dated ranges on
      >=4 days with one window recurring >=3 times.

    Bare codes with no legend are NOT enough: a homework list parses as
    dated "shifts" with invented-looking codes, so that shape stays
    manual-door only. A few one-off appointments fail the repeat bar.
    This only ever justifies a *proposal card*; Wrong drops it and the
    rejection sticks (ratification lane).
    """
    rows = proposal.get("rows") or {}
    if len(rows) >= 2:
        total = sum(len(shifts) for shifts in rows.values())
        if total >= 3 and all(rows.values()):
            return [
                f"It reads as a grid: {len(rows)} named rows of dated "
                f"codes, {total} shifts in all.",
            ]
    shifts = proposal.get("shifts") or []
    legend = set(proposal.get("legend_codes") or [])
    legend_shifts = [s for s in shifts if s.get("code") in legend]
    if len(legend_shifts) >= 2 and \
            len({s["date"] for s in legend_shifts}) >= 2:
        codes = ", ".join(sorted({s["code"] for s in legend_shifts}))
        return [
            f"The document defines its own codes ({codes}) and uses "
            f"them on {len(legend_shifts)} dated shifts.",
        ]
    ranged = [s for s in shifts if s.get("times_known") and s.get("start_at")]
    if len(ranged) >= 4 and len({s["date"] for s in ranged}) >= 4:
        windows: dict[tuple[str, str], int] = {}
        for shift in ranged:
            key = (str(shift["start_at"])[11:16],
                   str(shift.get("end_at") or "")[11:16])
            windows[key] = windows.get(key, 0) + 1
        (start, end), repeats = max(windows.items(), key=lambda kv: kv[1])
        if repeats >= 3:
            return [
                f"{len(ranged)} dated time ranges, and {start}-{end} "
                f"repeats {repeats} times like a shift pattern.",
            ]
    return None


def rotation_change(proposal: dict, ratified: dict | None,
                    today: date | None = None) -> dict:
    """How a proposal disagrees with the ratified roster (future only)."""
    today = today or datetime.now(UTC).date()
    old = {s["date"]: s for s in (ratified or {}).get("shifts", [])
           if date.fromisoformat(s["date"]) >= today}
    new = {s["date"]: s for s in proposal.get("shifts", [])
           if date.fromisoformat(s["date"]) >= today}
    changed = [d for d in sorted(old.keys() & new.keys())
               if (old[d].get("code"), old[d].get("start_at"))
               != (new[d].get("code"), new[d].get("start_at"))]
    removed = sorted(old.keys() - new.keys()) if new else []
    return {"is_change": bool(changed or removed), "changed_dates": changed,
            "removed_dates": removed,
            "sentence": ("This roster changes your upcoming pattern on "
                         f"{len(changed) + len(removed)} day(s). Your current "
                         "shifts stay until you ratify the new one."
                         if changed or removed else
                         "No change to your upcoming ratified shifts.")}


async def _profile(session: AsyncSession, user_id: uuid.UUID) -> PlanningProfile:
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == user_id))).scalars().first()
    if profile is None:
        profile = PlanningProfile(owner_user_id=user_id, timezone="UTC")
        session.add(profile)
    return profile


async def propose_roster(session: AsyncSession, user_id: uuid.UUID, text: str,
                         *, owner_labels=None, source_capture_id=None,
                         discovered_from: str | None = None,
                         discovery_evidence: list[str] | None = None) -> dict:
    profile = await _profile(session, user_id)
    proposal = parse_roster_text(text, owner_labels=owner_labels)
    proposal["source_capture_id"] = str(source_capture_id) if source_capture_id else None
    # CV auto-discovery provenance: how LifeLog noticed, in plain words
    # for the card. Still proposal-only; ratify is the only apply path.
    proposal["discovered_from"] = discovered_from
    proposal["discovery_evidence"] = discovery_evidence or []
    proposal["rotation_change"] = rotation_change(
        proposal, (profile.data or {}).get("roster"))
    proposal["applied"] = False
    profile.data = {**(profile.data or {}), "roster_proposal": proposal}
    session.add(profile)
    await session.commit()
    return proposal


async def ratify_roster(session: AsyncSession, user_id: uuid.UUID,
                        proposal_id: str, row_label: str | None = None,
                        *, now: datetime | None = None) -> dict:
    """Apply a stored proposal: shift commitments + personal-day proposal."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    profile = await _profile(session, user_id)
    proposal = (profile.data or {}).get("roster_proposal")
    if not proposal or proposal.get("proposal_id") != proposal_id:
        raise ValueError("No matching roster proposal to ratify; read it again first.")
    shifts = list(proposal.get("shifts") or [])
    if proposal.get("needs_row_choice"):
        if row_label not in (proposal.get("rows") or {}):
            raise ValueError("Choose which roster row is yours first.")
        shifts = list(proposal["rows"][row_label])
    if not shifts:
        raise ValueError("That proposal has no shifts to apply.")

    existing = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user_id,
        Commitment.status == "planned"))).scalars())
    future_roster = [c for c in existing
                     if (c.mapping_key or "").startswith("roster:")
                     and c.due_at and c.due_at >= now]
    new_keys = {f"roster:{s['date']}:{s['start_at'] or s['code']}" for s in shifts}
    superseded = 0
    for commitment in future_roster:
        if commitment.mapping_key not in new_keys:
            commitment.status = "cancelled"
            commitment.data = {**(commitment.data or {}),
                               "superseded_by_roster": proposal_id}
            session.add(commitment)
            superseded += 1
    have = {c.mapping_key for c in existing if c.status == "planned"}
    created = 0
    for shift in shifts:
        key = f"roster:{shift['date']}:{shift['start_at'] or shift['code']}"
        if key in have:
            continue
        session.add(Commitment(
            owner_user_id=user_id,
            title=f"Shift {shift['code']}" if shift["code"] else "Shift",
            status="planned", mapping_key=key,
            not_before=(datetime.fromisoformat(shift["start_at"])
                        if shift["start_at"] else None),
            due_at=(datetime.fromisoformat(shift["end_at"])
                    if shift["end_at"] else
                    datetime.combine(date.fromisoformat(shift["date"]),
                                     time(23, 59))),
            confidence=shift["confidence"],
            data={"roster": True, "code": shift["code"],
                  "times_known": shift["times_known"],
                  "evidence": shift["evidence"]}))
        created += 1

    data = {**(profile.data or {}),
            "roster": {"shifts": shifts, "off_days": proposal.get("off_days", []),
                       "cycle": proposal.get("cycle"),
                       "ratified_at": now.isoformat()}}
    data.pop("roster_proposal", None)
    overnight = [s for s in shifts if s["start_at"] and
                 datetime.fromisoformat(s["start_at"]).hour >= 17]
    if overnight:
        end = datetime.fromisoformat(overnight[0]["end_at"])
        sleep_start = (end + timedelta(hours=1)).time()
        sleep_end = (end + timedelta(hours=9)).time()
        # A proposal only: quiet hours move when the owner ratifies the
        # personal-day anchor through its existing endpoint.
        data["personal_day_proposal"] = {
            "boundary_time": sleep_end.strftime("%H:%M"),
            "sleep_start": sleep_start.strftime("%H:%M"),
            "sleep_end": sleep_end.strftime("%H:%M"), "confidence": 0.6,
            "evidence": "inferred from ratified overnight shifts; "
                        "sleep window is a guess to ratify or correct"}
    profile.data = data
    session.add(profile)
    await session.commit()
    return {"applied": True, "shifts": len(shifts), "created": created,
            "superseded_future": superseded,
            "personal_day_proposal": data.get("personal_day_proposal")}
