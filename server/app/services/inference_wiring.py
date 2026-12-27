"""Inference wiring (megaloop cycle 2, impl J).

The engine (``services/inference.py``) detects and proposes; this module
connects it to the rest of LifeLog:

- triggers: a coalesced DirtyScope (``inference:*``) consumed on an
  interval, plus a nightly pass per owner with events, where the real
  reference time makes staleness/dormancy honest;
- brief payload: ratified structures only, descriptive lines — a proposed
  structure is never briefed as fact and never reaches a scoped client;
- life map: the draft "your life, as I understand it so far" view with a
  coverage line and evidence one tap away.

Deterministic throughout; no LLM anywhere in this module.
"""

import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.logger import get_logger
from app.models.inference import InferredStructure, StructureEvidence
from app.models.ingest import Event
from app.models.intelligence import DirtyScope
from app.services.inference import (
    confidence_band,
    run_inference,
    serialize_structure,
)

logger = get_logger(__name__)

INFERENCE_DIRTY_PREFIX = "inference:"
# Stream universe for the life-map coverage line. Absence is phrased as
# "no X data here yet", never "I can't see X" — no events may just mean
# nothing arrived, and the map must not imply coverage it does not have.
COVERAGE_STREAMS: tuple[tuple[str, str, str], ...] = (
    # (source_kind, label, what it would teach)
    ("calendar", "calendar", "schedule, people you meet, places"),
    ("activitywatch", "computer activity", "work/project clusters and hours"),
    ("email", "email", "people, organizations, deadlines"),
    ("message", "messages", "people and follow-ups"),
    ("gps", "location", "places and routines"),
    ("photo", "photos", "boards, letters, rosters"),
)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# --------------------------------------------------------------------------
# Triggers: dirty-scope + nightly
# --------------------------------------------------------------------------


async def request_inference(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    reason: str = "inference:requested",
    quiet_period: timedelta = timedelta(minutes=5),
) -> DirtyScope:
    """Queue a coalesced re-inference; repeated requests collapse to one."""
    from app.services.dirty_scopes import mark_dirty_scope

    if not reason.startswith(INFERENCE_DIRTY_PREFIX):
        reason = INFERENCE_DIRTY_PREFIX + reason
    return await mark_dirty_scope(
        session,
        owner_user_id=owner_user_id,
        reason=reason,
        materiality=1.0,
        quiet_period=quiet_period,
    )


async def consume_inference_dirty_scopes(
    session: AsyncSession,
    *,
    limit: int = 20,
    now: datetime | None = None,
) -> dict:
    """Run inference once per owner with a mature ``inference:*`` scope.

    Scopes still inside their quiet period wait (late data coalesces
    instead of causing churn). A failed run puts its scopes back to
    pending with a one-hour quiet period — never silently dropped, and
    one owner's failure does not block another owner's run.
    """
    moment = now or _now()
    scopes = list((
        await session.execute(
            select(DirtyScope)
            .where(
                col(DirtyScope.reason).startswith(INFERENCE_DIRTY_PREFIX),
                DirtyScope.status.in_(("pending", "queued")),
                (col(DirtyScope.quiet_until).is_(None))
                | (DirtyScope.quiet_until <= moment),
            )
            .order_by(col(DirtyScope.created_at).asc())
            .limit(limit)
        )
    ).scalars().all())
    by_owner: dict[uuid.UUID, list[DirtyScope]] = {}
    for scope in scopes:
        by_owner.setdefault(scope.owner_user_id, []).append(scope)

    owners_run = 0
    owners_failed = 0
    for owner_user_id, owner_scopes in by_owner.items():
        # Capture ids before any rollback expires the ORM objects.
        owner_scope_ids = [scope.id for scope in owner_scopes]
        for scope in owner_scopes:
            scope.status = "running"
            scope.updated_at = moment
            session.add(scope)
        await session.flush()
        try:
            await run_inference(
                session, owner_user_id=owner_user_id, reference_time=moment)
        except Exception:
            logger.exception(
                "Inference dirty-scope run failed for owner %s", owner_user_id)
            await session.rollback()
            for scope_id in owner_scope_ids:
                refreshed = await session.get(DirtyScope, scope_id)
                if refreshed is not None and refreshed.status != "cancelled":
                    refreshed.status = "pending"
                    refreshed.quiet_until = moment + timedelta(hours=1)
                    refreshed.updated_at = moment
                    session.add(refreshed)
            await session.flush()
            owners_failed += 1
            continue
        for scope in owner_scopes:
            scope.status = "resolved"
            scope.updated_at = _now()
            session.add(scope)
        await session.flush()
        owners_run += 1
    return {
        "scopes": len(scopes),
        "owners_run": owners_run,
        "owners_failed": owners_failed,
    }


async def run_nightly_inference(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict:
    """Nightly detector pass for every owner with events.

    Reference time is real now (not latest evidence), so a ratified
    structure gone quiet actually goes dormant and earns its budgeted
    "still at X?" ask instead of being asserted present-tense forever.
    """
    moment = now or _now()
    owner_ids = list((
        await session.execute(
            select(Event.owner_user_id)
            .where(col(Event.owner_user_id).is_not(None))
            .distinct()
        )
    ).scalars().all())
    results: dict[str, dict] = {}
    failed = 0
    for owner_user_id in owner_ids:
        try:
            results[str(owner_user_id)] = await run_inference(
                session, owner_user_id=owner_user_id, reference_time=moment)
            # School is a structure too (AU): migrate legacy owners,
            # propose from evidence, infer timetable proposals nightly.
            from app.core.config import school_module_composed
            if school_module_composed():
                from app.services.school_activation import (
                    infer_timetable_proposals,
                    migrate_legacy_school,
                    propose_school_from_evidence,
                )
                await migrate_legacy_school(session, owner_user_id)
                await propose_school_from_evidence(session, owner_user_id)
                await infer_timetable_proposals(session, owner_user_id)
            await session.commit()
        except Exception:
            logger.exception(
                "Nightly inference failed for owner %s", owner_user_id)
            await session.rollback()
            failed += 1
    return {"owners": len(owner_ids), "failed": failed, "results": results}


# --------------------------------------------------------------------------
# Brief payload: ratified only, descriptive
# --------------------------------------------------------------------------


def _descriptive_line(structure: InferredStructure) -> str:
    serialized = serialize_structure(structure)
    descriptive = serialized["descriptive"]
    if descriptive and structure.label.casefold() not in descriptive.casefold():
        return f"{descriptive} · {structure.label}"
    return descriptive or structure.label


# Brief admission is tighter than state dormancy (STALE_DAYS=45 in the
# engine): the brief is unprompted surfacing, so a ratified structure
# whose evidence stopped over a week ago leaves the brief (it stays in
# the life map and searchable) instead of being asserted present-tense
# for 45 days — the c2 lemons half-life was 16-18d. A recent dormant
# confirmation ("still at X?" answered yes) refreshes admission.
BRIEF_STRUCTURE_EVIDENCE_DAYS = 7


async def brief_structure_payload(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    area_ids: list[uuid.UUID] | None = None,
    limit: int = 8,
    suppression_patterns: list | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """Ratified structures for the context brief, as descriptive lines.

    Only ``ratified`` — proposed/candidate/dormant/ended structures are
    never briefed as present-tense fact (dormant silence is not an end,
    but it is also not a current claim). Ended-likely, valid-until-past,
    and evidence-stale (>7d, when ``now`` is given) ratified structures
    are excluded too: state transitions lag evidence, brief admission
    must not. Scoped grants fail closed: with ``area_ids`` set, only
    structures ratified into one of those Life Areas appear; whole-life
    (``None``) sees all ratified structures.
    """
    statement = select(InferredStructure).where(
        InferredStructure.owner_user_id == owner_user_id,
        InferredStructure.state == "ratified",
    )
    if area_ids is not None:
        if not area_ids:
            return []
        statement = statement.where(
            col(InferredStructure.life_area_id).in_(area_ids))
    structures = list((
        await session.execute(
            statement.order_by(
                col(InferredStructure.existence_confidence).desc(),
                col(InferredStructure.created_at).asc(),
            )
        )
    ).scalars().all())

    payload: list[dict] = []
    for structure in structures:
        pattern = structure.pattern or {}
        # H walls: sensitive-tier structure never enters brief/grant
        # payloads (even ratified/consented), and a legacy auto-ratified
        # row is unratified structure, never briefed as fact.
        # Label fallback: a structure renamed into a sensitive label
        # after ratification carries no pattern flag, but is still
        # sensitive-tier and must never brief/grant (RT-05/06).
        from app.services.amendments import sensitive_category_for

        if (
            pattern.get("sensitive_category")
            or sensitive_category_for(structure.kind, structure.label)
            or pattern.get("auto_ratified")
            or pattern.get("ended_likely")
            or pattern.get("ended_announced_at")
        ):
            continue
        if now is not None:
            if structure.valid_until is not None \
                    and structure.valid_until <= now:
                continue
            confirmed_raw = pattern.get("dormant_confirmed_at")
            try:
                confirmed_at = (
                    datetime.fromisoformat(str(confirmed_raw))
                    if confirmed_raw else None
                )
            except ValueError:
                confirmed_at = None
            freshest = max(
                (stamp for stamp in
                 (structure.last_evidence_at, confirmed_at) if stamp),
                default=None,
            )
            if freshest is not None and \
                    (now - freshest).days > BRIEF_STRUCTURE_EVIDENCE_DAYS:
                continue
        line = _descriptive_line(structure)
        if suppression_patterns:
            from app.services.brief_quality import matches_suppression

            if matches_suppression(line, suppression_patterns) or (
                matches_suppression(structure.label, suppression_patterns)
            ):
                continue
        from app.services.epistemics import structure_label

        payload.append({
            "structure_id": str(structure.id),
            "kind": structure.kind,
            "label": structure.label,
            "state": structure.state,
            # FE: brief structures are ratified-only; say so in-band
            # with the existence confidence the owner ratified over.
            **structure_label(
                state=structure.state,
                existence_confidence=structure.existence_confidence),
            # Descriptive-before-semantic: the provable pattern first.
            "descriptive": line,
            "evidence_day_count": structure.evidence_day_count,
            "source_kinds": structure.source_kinds,
            "last_evidence_at": (
                structure.last_evidence_at.isoformat()
                if structure.last_evidence_at else None),
            "life_area_id": (
                str(structure.life_area_id) if structure.life_area_id else None),
        })
        if len(payload) >= limit:
            break
    return payload


def _sensitive_without_consent(structure, consent) -> bool:
    from app.services.amendments import sensitive_category_for

    category = (structure.pattern or {}).get(
        "sensitive_category") or sensitive_category_for(
        structure.kind, structure.label)
    return bool(category and not consent.get(str(category)))


# --------------------------------------------------------------------------
# Life map: draft view, coverage line, evidence
# --------------------------------------------------------------------------

_BAND_WORDS = {
    "confident": "pretty sure",
    "likely": "looks like",
    "forming": "guess",
}
_MAP_EXCLUDED_STATES = {"rejected", "merged", "split", "withdrawn"}


def _map_sentence(structure: InferredStructure) -> str:
    line = _descriptive_line(structure)
    kind_text = structure.kind.replace("_", " ")
    if structure.state == "ratified":
        return f"{line} ({kind_text}, confirmed by you)"
    if structure.state == "dormant":
        last = (
            structure.last_evidence_at.strftime("%b %-d, %Y")
            if structure.last_evidence_at else "a while ago")
        return f"{line} ({kind_text}) — quiet since {last}"
    if structure.state == "ended":
        return f"{line} ({kind_text}, ended)"
    if structure.state == "proposed":
        return f"Looks like {kind_text}: {line}"
    return f"Guess: {line} might be {kind_text}"


async def life_map_groups(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    visible: list[InferredStructure],
    *,
    evidence_per_structure: int = 3,
) -> dict:
    """Grouped sentences + stream coverage for the one life map.

    Megaloop O consolidation: there is exactly one life-map endpoint
    (``GET /lifemap``, services/onboarding.build_life_map). This helper
    supplies the former J payload's groups/evidence/coverage over the
    caller's already sensitive-gated visible set, so the stricter gate
    wins everywhere. Confidence is words, never a bare %.
    """
    # Defense in depth (integration-3, N x O): caller gates, but re-apply
    # the label-fallback sensitive gate here so no future caller can leak
    # a renamed-into-sensitive structure through the map groups.
    from app.services.amendments import sensitive_consent

    consent = await sensitive_consent(session, owner_user_id)
    visible = [s for s in visible if not _sensitive_without_consent(s, consent)]
    structures = visible

    evidence_by_structure: dict[uuid.UUID, list[dict]] = {}
    if visible:
        rows = list((
            await session.execute(
                select(StructureEvidence)
                .where(col(StructureEvidence.structure_id).in_(
                    [s.id for s in visible]))
                .order_by(col(StructureEvidence.occurred_at).desc())
            )
        ).scalars().all())
        for row in rows:
            bucket = evidence_by_structure.setdefault(row.structure_id, [])
            if len(bucket) < evidence_per_structure:
                bucket.append({
                    "target_type": row.target_type,
                    "target_id": str(row.target_id),
                    "role": row.role,
                    "signal_group": row.signal_group,
                    "occurred_at": row.occurred_at.isoformat(),
                    "detail": row.detail,
                })

    groups: dict[str, list[dict]] = {
        "pretty_sure": [], "looks_like": [], "guess": [], "past_or_quiet": [],
    }
    for structure in visible:
        band = confidence_band(structure.existence_confidence)
        entry = {
            "structure_id": str(structure.id),
            "kind": structure.kind,
            "label": structure.label,
            "state": structure.state,
            "confidence_word": (
                "confirmed" if structure.state == "ratified"
                else _BAND_WORDS[band]),
            "sentence": _map_sentence(structure),
            "descriptive": _descriptive_line(structure),
            "evidence_summary": serialize_structure(structure)["evidence_summary"],
            "evidence_day_count": structure.evidence_day_count,
            "source_kinds": structure.source_kinds,
            "valid_from": (
                structure.valid_from.isoformat() if structure.valid_from else None),
            "valid_until": (
                structure.valid_until.isoformat()
                if structure.valid_until else None),
            "last_evidence_at": (
                structure.last_evidence_at.isoformat()
                if structure.last_evidence_at else None),
            "evidence": evidence_by_structure.get(structure.id, []),
            "choices": (
                ["ratify", "wrong_kind", "rename", "not_real", "defer",
                 "dont_infer_kind"]
                if structure.state == "proposed"
                else ["still_there", "end", "defer"]
                if structure.state == "dormant" and (
                    (structure.pattern or {}).get("was_ratified")
                    or (structure.entity_id
                        and not (structure.pattern or {}).get("auto_ratified")))
                else []),
        }
        if structure.state in {"dormant", "ended"}:
            groups["past_or_quiet"].append(entry)
        elif structure.state == "ratified" or band == "confident":
            groups["pretty_sure"].append(entry)
        elif band == "likely":
            groups["looks_like"].append(entry)
        else:
            groups["guess"].append(entry)

    # Coverage: what streams actually have data, and what is missing.
    from app.services.inference_signals import source_kind_for

    events = list((
        await session.execute(
            select(Event).where(
                Event.owner_user_id == owner_user_id,
                col(Event.is_superseded).is_(False),
            )
        )
    ).scalars().all())
    stream_counts: Counter = Counter(source_kind_for(event) for event in events)
    distinct_days = len({event.start_time.date() for event in events})
    seen = [
        {"source_kind": kind, "label": label, "event_count": stream_counts[kind]}
        for kind, label, _teaches in COVERAGE_STREAMS if stream_counts.get(kind)
    ]
    other_seen = sorted(
        kind for kind in stream_counts
        if kind not in {entry[0] for entry in COVERAGE_STREAMS})
    seen.extend(
        {"source_kind": kind, "label": kind, "event_count": stream_counts[kind]}
        for kind in other_seen)
    missing = [
        {"source_kind": kind, "label": label, "would_teach": teaches}
        for kind, label, teaches in COVERAGE_STREAMS
        if not stream_counts.get(kind)
    ]
    if seen:
        coverage_line = "I can see: " + ", ".join(
            entry["label"] for entry in seen) + "."
    else:
        coverage_line = "I can't see any streams yet."
    if missing:
        coverage_line += " No " + ", ".join(
            entry["label"] for entry in missing
        ) + " data here yet — so what those would teach (" + "; ".join(
            entry["would_teach"] for entry in missing) + ") isn't here yet."

    by_state = Counter(s.state for s in structures)
    draft = any(s.state in {"candidate", "proposed"} for s in visible)
    if not visible:
        headline = (
            "So far I don't know enough to draw your life map. "
            "That's fine — I'll learn as things arrive.")
    elif draft:
        headline = "Your life, as I understand it so far — draft, correct anything"
    else:
        headline = "Your life, as I understand it so far"
    return {
        "title": headline,
        "draft": draft,
        "groups": groups,
        "coverage": {
            "line": coverage_line,
            "seen": seen,
            "missing": missing,
            "event_count": len(events),
            "distinct_days": distinct_days,
            "earliest_event_at": (
                min(e.start_time for e in events).isoformat() if events else None),
            "latest_event_at": (
                max(e.end_time or e.start_time for e in events).isoformat()
                if events else None),
        },
        "counts": {
            "structures": len(visible),
            "by_state": dict(by_state),
        },
    }
