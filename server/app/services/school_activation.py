"""School as inferred + ratified structure (megaloop cycle 11, lane AU).

School used to be default-on at composition time (``SCHOOL_ENABLED=True``)
and CRUD-first per owner: the only way in was typing a term/course/
timetable, the keyword auto-link wrote a ``school_link_proposal`` flag
nothing could ratify, and ratifying an inferred ``education`` structure
minted a differently-slugged LifeArea that never activated School.

Now school is like any other structure:

- default off per owner (auto mode): no area, no links, no planning
  inputs, no nav, no assistant tools until ratified;
- proposed from evidence only past a threshold (one "medical exam"
  capture proposes nothing): repeated school-shaped captures on
  distinct days, a course match, or an inferred education structure;
- ratified/rejected in one tap; rejection sticks until materially new
  evidence arrives;
- existing school users are migrated, not stranded: legacy terms/
  courses/work/area become a ratified structure with counts recorded,
  nothing deleted or moved, a deliberately deactivated area stays off;
- the timetable is inferred from recurring calendar events / course
  captures as ratifiable pattern proposals, not typed CRUD first.
  Manual patterns keep working untouched (correction path).
"""

import hashlib
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, time
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import col, select

from app.core.config import school_force_enabled, school_module_composed
from app.models.captures import Capture
from app.models.context import LifeArea
from app.models.inference import InferredStructure, StructureEvidence
from app.models.ingest import Event
from app.models.school import (
    AcademicTerm,
    AcademicWork,
    CourseMeetingPattern,
    CourseSection,
)
from app.services.context import link_target
from app.services.school import ensure_school_area
from app.services.textnorm import canonical_key

DERIVATION_KEY = "school:activation"
# Evidence bar for even *proposing* school. A parent researching a
# scholarship or a nurse's "exam" must never see a school proposal.
MIN_EVIDENCE_CAPTURES = 3
MIN_EVIDENCE_DAYS = 2
# After a rejection, this many *new* evidence captures re-open the ask.
REPROPOSE_NEW_CAPTURES = 3
# Timetable inference bar: a weekly class seen at least this often.
MIN_TIMETABLE_OCCURRENCES = 3


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _school_area(session: AsyncSession, owner_user_id: uuid.UUID) -> LifeArea | None:
    return (await session.execute(select(LifeArea).where(
        LifeArea.user_id == owner_user_id, LifeArea.slug == "school",
    ))).scalars().first()


async def _activation_structure(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> InferredStructure | None:
    return (await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == owner_user_id,
        InferredStructure.derivation_key == DERIVATION_KEY,
    ))).scalars().first()


async def _legacy_counts(session: AsyncSession, owner_user_id: uuid.UUID) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name, model in (("terms", AcademicTerm), ("courses", CourseSection),
                        ("work", AcademicWork)):
        counts[name] = int((await session.execute(
            select(func.count()).select_from(model).where(
                model.owner_user_id == owner_user_id)
        )).scalar_one())
    return counts


async def _evidence_captures(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> list[Capture]:
    """Captures the keyword/course observer flagged, newest last."""
    captures = list((await session.execute(
        select(Capture).where(Capture.user_id == owner_user_id)
        .order_by(col(Capture.captured_at).desc()).limit(500)
    )).scalars().all())
    flagged = [
        c for c in captures
        if isinstance((c.classification or {}).get("school_link_proposal"), dict)
    ]
    return list(reversed(flagged))


async def _education_structures(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> list[InferredStructure]:
    rows = list((await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == owner_user_id,
        InferredStructure.kind == "education",
        InferredStructure.derivation_key != DERIVATION_KEY,
    ))).scalars().all())
    return rows


async def school_status(session: AsyncSession, owner_user_id: uuid.UUID) -> dict[str, Any]:
    """Read-only status: off | proposed | active | paused | rejected.

    Legacy school data counts as active/paused even before the migration
    row is written, so an existing student never sees school vanish.
    """
    if not school_module_composed():
        return {"state": "off", "reason": "module_disabled", "evidence": {}}
    area = await _school_area(session, owner_user_id)
    structure = await _activation_structure(session, owner_user_id)
    legacy = await _legacy_counts(session, owner_user_id)
    has_legacy = any(legacy.values())
    evidence = {
        "legacy": legacy,
        "structure_state": structure.state if structure else None,
        "force_enabled": school_force_enabled(),
    }
    if area is not None and area.is_active:
        return {"state": "active", "reason": "ratified_area", "evidence": evidence,
                "life_area_id": str(area.id),
                "structure_id": str(structure.id) if structure else None}
    if area is not None and not area.is_active and (has_legacy or structure):
        return {"state": "paused", "reason": "area_deactivated", "evidence": evidence,
                "life_area_id": str(area.id),
                "structure_id": str(structure.id) if structure else None}
    if has_legacy:
        # Data exists but the slug-school area is gone: migrated on the
        # next write path; report active so nothing looks lost.
        return {"state": "active", "reason": "legacy_data", "evidence": evidence,
                "structure_id": str(structure.id) if structure else None}
    if structure is not None and structure.state == "proposed":
        return {"state": "proposed", "reason": "evidence_threshold_met",
                "evidence": {**evidence, **(structure.pattern or {}).get("evidence", {})},
                "structure_id": str(structure.id),
                "existence_confidence": structure.existence_confidence,
                "label_confidence": structure.label_confidence}
    if structure is not None and structure.state == "rejected":
        return {"state": "rejected", "reason": "user_rejected", "evidence": evidence,
                "structure_id": str(structure.id)}
    if school_force_enabled():
        return {"state": "active", "reason": "force_enabled", "evidence": evidence}
    return {"state": "off", "reason": "not_ratified", "evidence": evidence}


async def school_visible(session: AsyncSession, owner_user_id: uuid.UUID) -> bool:
    """Nav/features gate: only active (incl. legacy/force) owners see School."""
    return (await school_status(session, owner_user_id))["state"] == "active"


async def _upsert_structure(
    session: AsyncSession, owner_user_id: uuid.UUID, *, state: str,
    pattern: dict[str, Any], existence: float, label_conf: float,
    detector: str,
) -> InferredStructure:
    structure = await _activation_structure(session, owner_user_id)
    if structure is None:
        structure = InferredStructure(
            owner_user_id=owner_user_id, kind="education", label="School",
            label_source="mechanical", derivation_key=DERIVATION_KEY,
            detector=detector,
        )
    structure.state = state
    structure.pattern = {**(structure.pattern or {}), **pattern}
    structure.existence_confidence = existence
    structure.label_confidence = label_conf
    structure.evidence_day_count = int(pattern.get("evidence", {}).get("distinct_days", 0))
    structure.source_kinds = ["capture"]
    structure.updated_at = _now()
    session.add(structure)
    await session.flush()
    return structure


async def _record_evidence(
    session: AsyncSession, structure: InferredStructure, captures: list[Capture],
) -> None:
    existing = set((await session.execute(select(StructureEvidence.target_id).where(
        StructureEvidence.structure_id == structure.id,
        StructureEvidence.target_type == "capture",
    ))).scalars().all())
    for capture in captures:
        if capture.id in existing:
            continue
        proposal = (capture.classification or {}).get("school_link_proposal") or {}
        session.add(StructureEvidence(
            structure_id=structure.id, target_type="capture", target_id=capture.id,
            role="support", signal_group=str(proposal.get("source") or "keyword"),
            weight=0.5, detail={"matched_term": proposal.get("matched_term")},
            occurred_at=capture.captured_at,
        ))
    await session.flush()


async def propose_school_from_evidence(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Aggregate flagged captures; propose only past the evidence bar.

    Idempotent. Never creates the area or links anything: proposal only.
    """
    status = await school_status(session, owner_user_id)
    if status["state"] in {"active", "paused"}:
        return status
    captures = await _evidence_captures(session, owner_user_id)
    days = {c.captured_at.date() for c in captures}
    course_matches = [
        c for c in captures
        if ((c.classification or {}).get("school_link_proposal") or {}).get("source")
        == "course_match"
    ]
    education = await _education_structures(session, owner_user_id)
    proposed_education = [s for s in education if s.state in {"proposed", "ratified"}]
    rejected_education = [s for s in education if s.state == "rejected"]
    evidence = {
        "evidence_captures": len(captures), "distinct_days": len(days),
        "course_matches": len(course_matches),
        "education_structures": len(proposed_education),
        "capture_ids": [str(c.id) for c in captures],
    }
    meets_bar = (
        (len(captures) >= MIN_EVIDENCE_CAPTURES and len(days) >= MIN_EVIDENCE_DAYS)
        or bool(course_matches) or bool(proposed_education)
    )
    structure = await _activation_structure(session, owner_user_id)
    if structure is not None and structure.state == "rejected":
        at_rejection = int((structure.pattern or {}).get("evidence_at_rejection", 0))
        if len(captures) - at_rejection < REPROPOSE_NEW_CAPTURES:
            return await school_status(session, owner_user_id)
    if rejected_education and not proposed_education and not course_matches:
        # The user already told inference "this is not school"; a keyword
        # pile-up alone does not overrule that.
        return await school_status(session, owner_user_id)
    if not meets_bar:
        return await school_status(session, owner_user_id)
    # Mechanical, labelled as such -- not a calibrated probability.
    existence = min(0.9, 0.45 + 0.08 * len(days) + 0.05 * len(captures)
                    + (0.15 if course_matches or proposed_education else 0.0))
    structure = await _upsert_structure(
        session, owner_user_id, state="proposed",
        pattern={"evidence": evidence, "confidence_basis": "mechanical_evidence_count"},
        existence=round(existence, 3), label_conf=0.7,
        detector="school_activation",
    )
    structure.last_evidence_at = captures[-1].captured_at if captures else _now()
    session.add(structure)
    await _record_evidence(session, structure, captures)
    return await school_status(session, owner_user_id)


async def ratify_school(
    session: AsyncSession, owner_user_id: uuid.UUID, *, source: str = "user_ratified",
) -> dict[str, Any]:
    """One tap: area on, structure ratified, evidence captures linked."""
    area = await ensure_school_area(session, owner_user_id)
    captures = await _evidence_captures(session, owner_user_id)
    days = {c.captured_at.date() for c in captures}
    structure = await _upsert_structure(
        session, owner_user_id, state="ratified",
        pattern={"evidence": {"evidence_captures": len(captures),
                              "distinct_days": len(days),
                              "capture_ids": [str(c.id) for c in captures]},
                 "ratified_source": source, "ratified_at": _now().isoformat(),
                 "was_ratified": True},
        existence=1.0, label_conf=1.0, detector="school_activation",
    )
    structure.life_area_id = area.id
    session.add(structure)
    await _record_evidence(session, structure, captures)
    for capture in captures:
        await link_target(session, area.id, "capture", capture.id,
                          source="school_ratification")
        classification = dict(capture.classification or {})
        proposal = dict(classification.get("school_link_proposal") or {})
        proposal["status"] = "ratified"
        classification["school_link_proposal"] = proposal
        capture.classification = classification
        session.add(capture)
    await session.flush()
    return await school_status(session, owner_user_id)


async def reject_school(session: AsyncSession, owner_user_id: uuid.UUID) -> dict[str, Any]:
    captures = await _evidence_captures(session, owner_user_id)
    await _upsert_structure(
        session, owner_user_id, state="rejected",
        pattern={"evidence_at_rejection": len(captures),
                 "rejected_at": _now().isoformat()},
        existence=0.0, label_conf=0.0, detector="school_activation",
    )
    return await school_status(session, owner_user_id)


async def migrate_legacy_school(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> dict[str, Any]:
    """Grandfather an existing school user: ratified structure, no data loss.

    Idempotent; deletes/moves nothing. A deactivated area stays
    deactivated (paused, not silently re-on). A missing area with legacy
    rows is recreated so the data is reachable again.
    """
    legacy = await _legacy_counts(session, owner_user_id)
    area = await _school_area(session, owner_user_id)
    if not any(legacy.values()) and area is None:
        return await school_status(session, owner_user_id)
    structure = await _activation_structure(session, owner_user_id)
    if structure is not None and structure.state == "ratified" and area is not None:
        return await school_status(session, owner_user_id)
    if area is None:
        area = await ensure_school_area(session, owner_user_id)
    structure = await _upsert_structure(
        session, owner_user_id, state="ratified",
        pattern={"evidence": {"legacy": legacy, "distinct_days": 0},
                 "ratified_source": "legacy_migration",
                 "ratified_at": _now().isoformat(), "was_ratified": True},
        existence=1.0, label_conf=1.0, detector="school_activation_migration",
    )
    structure.life_area_id = area.id
    session.add(structure)
    await session.flush()
    return await school_status(session, owner_user_id)


# ---------------------------------------------------------------------------
# Timetable inference: recurring calendar/course captures -> pattern proposals
# ---------------------------------------------------------------------------

def _round5(value: time) -> time:
    minutes = (value.hour * 60 + value.minute + 2) // 5 * 5
    return time(minutes // 60 % 24, minutes % 60)


def _course_matches_title(course: CourseSection, title: str) -> bool:
    title_key = f" {canonical_key(title)} "
    for alias in (course.display_name, course.code or ""):
        key = canonical_key(alias or "")
        if len(key) >= 3 and f" {key} " in title_key:
            return True
    return False


async def infer_timetable_proposals(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """Scan calendar events + course captures for weekly recurrence.

    Returns (and stores) ratifiable proposals; creates no pattern and no
    meeting until the user ratifies. Existing manual/inferred patterns
    suppress duplicates.
    """
    if (await school_status(session, owner_user_id))["state"] != "active":
        return []
    courses = list((await session.execute(select(CourseSection).where(
        CourseSection.owner_user_id == owner_user_id,
        CourseSection.is_active == True,
    ))).scalars().all())
    if not courses:
        return []
    # (course_id, weekday, start) -> occurrences
    groups: dict[tuple[uuid.UUID, int, time], list[dict[str, Any]]] = defaultdict(list)
    events = list((await session.execute(select(Event).where(
        Event.owner_user_id == owner_user_id,
        col(Event.event_type).in_(["calendar", "calendar_event"]),
        Event.is_superseded == False,
    ).order_by(col(Event.start_time)))).scalars().all())
    for event in events:
        title = str((event.data or {}).get("title") or "")
        matches = [c for c in courses if _course_matches_title(c, title)]
        if len(matches) != 1:
            continue
        course = matches[0]
        duration = (
            (event.end_time - event.start_time).total_seconds() / 60
            if event.end_time and event.end_time > event.start_time else 60
        )
        groups[(course.id, event.start_time.weekday(), _round5(event.start_time.time()))].append({
            "date": event.start_time.date(), "duration_minutes": duration,
            "source": "calendar", "event_id": str(event.id),
            "room": (event.data or {}).get("location"),
        })
    captures = list((await session.execute(select(Capture).where(
        Capture.user_id == owner_user_id,
    ).order_by(col(Capture.captured_at)))).scalars().all())
    course_by_id = {c.id: c for c in courses}
    for capture in captures:
        raw = (capture.context_hints or {}).get("course_section_id")
        try:
            course_id = uuid.UUID(str(raw)) if raw else None
        except ValueError:
            continue
        if course_id not in course_by_id:
            continue
        local = capture.captured_at
        if capture.timezone:
            try:
                local = local.replace(tzinfo=UTC).astimezone(
                    ZoneInfo(capture.timezone)).replace(tzinfo=None)
            except ZoneInfoNotFoundError:
                pass
        groups[(course_id, local.weekday(), _round5(local.time()))].append({
            "date": local.date(), "duration_minutes": 60,
            "source": "capture", "capture_id": str(capture.id), "room": None,
        })

    existing = list((await session.execute(select(CourseMeetingPattern).where(
        CourseMeetingPattern.owner_user_id == owner_user_id,
    ))).scalars().all())
    proposals: list[dict[str, Any]] = []
    for (course_id, weekday, starts), occurrences in sorted(
            groups.items(), key=lambda kv: (str(kv[0][0]), kv[0][1], kv[0][2])):
        dates = sorted({o["date"] for o in occurrences})
        if len(dates) < MIN_TIMETABLE_OCCURRENCES:
            continue
        if any(p.course_section_id == course_id and p.weekday == weekday
               and abs((p.starts_at.hour * 60 + p.starts_at.minute)
                       - (starts.hour * 60 + starts.minute)) <= 15
               for p in existing):
            continue
        duration = int(median([o["duration_minutes"] for o in occurrences])) or 60
        ends_minutes = starts.hour * 60 + starts.minute + duration
        if ends_minutes >= 24 * 60:
            continue
        ends = time(ends_minutes // 60, ends_minutes % 60)
        proposal_id = hashlib.sha256(
            f"{course_id}|{weekday}|{starts.isoformat()}".encode()).hexdigest()[:16]
        proposals.append({
            "id": proposal_id, "status": "proposed",
            "course_section_id": str(course_id),
            "course_name": course_by_id[course_id].display_name,
            "weekday": weekday, "starts_at": starts.isoformat(),
            "ends_at": ends.isoformat(),
            "room": next((o["room"] for o in occurrences if o.get("room")), None),
            "occurrences": len(dates),
            "first_seen": dates[0].isoformat(), "last_seen": dates[-1].isoformat(),
            "sources": sorted({o["source"] for o in occurrences}),
            "evidence_event_ids": [o["event_id"] for o in occurrences if o.get("event_id")],
            "evidence_capture_ids": [o["capture_id"] for o in occurrences if o.get("capture_id")],
        })
    structure = await _activation_structure(session, owner_user_id)
    if structure is None:
        await migrate_legacy_school(session, owner_user_id)
        structure = await _activation_structure(session, owner_user_id)
    if structure is not None:
        prior = {p["id"]: p for p in (structure.pattern or {}).get("timetable_proposals", [])}
        merged = []
        for proposal in proposals:
            old = prior.get(proposal["id"])
            if old and old.get("status") in {"ratified", "rejected"}:
                merged.append(old)
            else:
                # CI: "Not now" sticks across re-inference too.
                if old and old.get("deferred_until"):
                    proposal["deferred_until"] = old["deferred_until"]
                merged.append(proposal)
        structure.pattern = {**(structure.pattern or {}),
                             "timetable_proposals": merged}
        flag_modified(structure, "pattern")
        structure.updated_at = _now()
        session.add(structure)
        await session.flush()
        return [p for p in merged if p["status"] == "proposed"]
    return proposals


async def decide_timetable_proposal(
    session: AsyncSession, owner_user_id: uuid.UUID, proposal_id: str, *, accept: bool,
) -> dict[str, Any]:
    """Ratify (creates the pattern; materialization expands it) or reject."""
    structure = await _activation_structure(session, owner_user_id)
    proposals = list((structure.pattern or {}).get("timetable_proposals", [])) if structure else []
    proposal = next((p for p in proposals if p["id"] == proposal_id), None)
    if structure is None or proposal is None:
        raise ValueError("Timetable proposal not found")
    if not accept:
        proposal["status"] = "rejected"
    else:
        course = await session.get(CourseSection, uuid.UUID(proposal["course_section_id"]))
        if course is None or course.owner_user_id != owner_user_id:
            raise ValueError("Course not found")
        term = await session.get(AcademicTerm, course.term_id)
        first_seen = date.fromisoformat(proposal["first_seen"])
        effective_from = max(first_seen, term.starts_on) if term else first_seen
        pattern = CourseMeetingPattern(
            owner_user_id=owner_user_id, course_section_id=course.id,
            weekday=int(proposal["weekday"]),
            starts_at=time.fromisoformat(proposal["starts_at"]),
            ends_at=time.fromisoformat(proposal["ends_at"]),
            effective_from=effective_from,
            effective_until=term.ends_on if term else None,
            room=proposal.get("room"),
        )
        session.add(pattern)
        await session.flush()
        proposal["status"] = "ratified"
        proposal["pattern_id"] = str(pattern.id)
        proposal["source"] = "inferred_timetable"
    structure.pattern = {**(structure.pattern or {}), "timetable_proposals": proposals}
    flag_modified(structure, "pattern")
    structure.updated_at = _now()
    session.add(structure)
    await session.flush()
    return proposal

