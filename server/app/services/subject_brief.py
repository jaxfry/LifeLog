"""Per-subject brief: the walled counterpart of the whole-life brief.

Used whenever a grant is subject-scoped, or walls are active and the
grant is not all-subjects (legacy self-only grants included). It reads
only partition-tagged rows through ``partition_condition`` --
captures/commitments plus derived open-loops (subject-tagged, AY);
never user context or connector sections, which are not tagged yet.
Reading less
is the wall; the shape mirrors the whole-life brief's core keys so
clients do not need a second parser. Generated text renders in the
owner's language and slow cadences carry their cadence block +
highlight, exactly as the whole-life brief does (megaloop Z): putting
up a wall must not silently drop the owner's language or rhythms.
Provisional (unaccepted, hedged) obligations scoped to this partition
ride here too (megaloop AB); other partitions' never do.
"""

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ContextLink
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.services.subjects import SubjectScope, partition_condition


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def compile_subject_brief(
    session: AsyncSession,
    grant: ClientAccessGrant,
    scope: SubjectScope,
    *,
    areas: list[uuid.UUID] | None,
    moment: str = "general",
    max_chars: int = 6000,
    now: datetime | None = None,
) -> dict:
    moment_now = now or _utcnow()
    owner = grant.owner_user_id

    from app.services.language import msg, resolve_language

    profile_data = await session.scalar(select(PlanningProfile.data).where(
        PlanningProfile.owner_user_id == owner))
    language, language_source = resolve_language(profile_data)

    async def area_ok(target_type: str, target_id: uuid.UUID) -> bool:
        if areas is None:
            return True
        found = await session.scalar(select(ContextLink.id).where(
            ContextLink.target_type == target_type,
            ContextLink.target_id == target_id,
            col(ContextLink.life_area_id).in_(areas),
        ).limit(1))
        return found is not None

    commitments = list((await session.execute(
        select(Commitment).where(
            Commitment.owner_user_id == owner,
            partition_condition(Commitment, scope),
            col(Commitment.status).in_(["planned", "in_progress", "suggested"]),
        ).order_by(col(Commitment.due_at).asc().nulls_last(),
                   col(Commitment.created_at).desc())
        .limit(100))).scalars())
    # FI x FM: closure-tombstoned subjects never name/count in
    # the walled brief either (new-cycle evidence still names).
    from app.services.inbox import closure_suppressed_commitment_ids

    _closure_suppressed = await closure_suppressed_commitment_ids(
        session, owner, commitments)
    open_commitments = []
    for row in commitments:
        from app.services.shared_device import commitment_link_quarantined

        if str(row.id) in _closure_suppressed:
            continue
        if await commitment_link_quarantined(
                session, owner, row.data, row.mapping_key,
                title=row.title):
            continue
        if grant.window_start and row.created_at < grant.window_start:
            continue
        if grant.window_end and row.created_at >= grant.window_end:
            continue
        if not await area_ok("commitment", row.id):
            continue
        entry = {
            "id": str(row.id), "title": row.title, "status": row.status,
            "due_at": row.due_at.replace(tzinfo=UTC).isoformat() if row.due_at else None,
            "subject_id": str(row.subject_id) if row.subject_id else None,
        }
        from app.services.commitment_shapes import shape_state

        shaped = shape_state(row.data, due_at=row.due_at,
                             not_before=row.not_before, now=moment_now)
        if shaped is not None and shaped.get("cadence"):
            entry["cadence"] = shaped["cadence"]
        open_commitments.append(entry)

    captures = list((await session.execute(
        select(Capture).where(
            Capture.user_id == owner,
            partition_condition(Capture, scope),
            col(Capture.status) != "cancelled",
        ).order_by(col(Capture.captured_at).desc()).limit(50))).scalars())
    recent = []
    for row in captures:
        if (row.privacy or {}).get("excluded"):
            continue
        # BX: unknown-actor quarantine never rides a brief, even when
        # subject_kind still reads self (AZ x AY shape).
        if row.actor_kind == "unknown":
            continue
        if grant.window_start and row.captured_at < grant.window_start:
            continue
        if grant.window_end and row.captured_at >= grant.window_end:
            continue
        if not await area_ok("capture", row.id):
            continue
        recent.append({
            "id": str(row.id), "kind": row.kind,
            "captured_at": row.captured_at.replace(tzinfo=UTC).isoformat(),
            "intent": row.intent,
            "text": (row.text_content or "")[:500],
            "subject_id": str(row.subject_id) if row.subject_id else None,
        })
        if len(recent) >= 20:
            break

    # FM brief cleanliness: walled brief inherits the closed gate
    # (cancelled/completed/ended/title-announced never named/counted).
    # FP: completed-recurrence identity inside this partition too --
    # closed siblings here suppress the completed instance and
    # disambiguate an evidenced next instance; other partitions'
    # closures are never consulted across the wall.
    from app.services.brief_quality import (
        apply_series_identity,
        scrub_closed_entries,
    )

    open_commitments = scrub_closed_entries(open_commitments)
    _closed_rows = list((await session.execute(
        select(Commitment).where(
            Commitment.owner_user_id == owner,
            partition_condition(Commitment, scope),
            col(Commitment.status).in_(
                ["completed", "cancelled", "dismissed", "superseded"]),
        ))).scalars())

    def _closed_due(row: Commitment) -> str | None:
        data = row.data or {}
        raw = data.get("due_local_date") or data.get("due_date")
        if raw:
            return str(raw)[:10]
        return row.due_at.date().isoformat() if row.due_at else None

    closed_instances = [
        (str(row.title), _closed_due(row)) for row in _closed_rows]
    open_commitments = apply_series_identity(
        open_commitments, closed_instances)
    overdue = sum(1 for c in open_commitments
                  if c["due_at"] and datetime.fromisoformat(c["due_at"]).replace(tzinfo=None) < moment_now)
    # Slow cadences approaching their next occurrence surface by name
    # (max 2, dormant ones silent), in the owner's language; titles are
    # the owner's own words and pass through verbatim.
    highlights: list[str] = []
    for entry in open_commitments:
        cadence = entry.get("cadence") or {}
        if cadence.get("phase") not in {"approaching", "due"}:
            continue
        days = max(0, round(float(cadence.get("days_until_next") or 0)))
        cadence_name = msg(language, f"cadence_{cadence.get('kind')}")
        highlights.append(
            msg(language, "cadence_today", title=entry["title"],
                cadence=cadence_name)
            if days == 0 else
            msg(language, "cadence_coming", n=days, title=entry["title"],
                cadence=cadence_name))
        if len(highlights) >= 2:
            break

    # Provisional obligations (AB) inside this wall: an ignorer with a
    # partition must not lose hedged deadline value by putting the
    # wall up (integration-6 rule for language/cadence, applied to
    # AB), and another partition's provisional items must never
    # borrow into this brief. Ancient provisional is counted, not
    # named (AD lemons rule).
    from app.models.context import ReviewItem
    from app.services.brief_quality import (
        load_suppression_patterns,
        matches_suppression,
    )
    from app.services.escalation import (
        PROVISIONAL_KINDS,
        provisional_entries_for_items,
    )
    from app.services.personal_day import (
        owner_anchor,
        resolve_personal_day,
    )

    anchor, anchor_tz = await owner_anchor(session, owner)
    today = resolve_personal_day(moment_now, anchor_tz, anchor).label
    pending_items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner,
        col(ReviewItem.kind).in_(list(PROVISIONAL_KINDS)),
        ReviewItem.status == "pending",
    ))).scalars())
    provisional_all = await provisional_entries_for_items(
        session, pending_items, now=moment_now, today=today,
    ) if pending_items else []
    patterns = await load_suppression_patterns(session, owner)
    provisional = []
    for entry in provisional_all:
        # DL: scoped-grant payloads never name sensitive entries.
        if entry.get("owner_only"):
            continue
        from app.services.brief_quality import is_closed_entry

        if is_closed_entry(entry):
            continue
        if matches_suppression(entry["title"], patterns):
            continue
        if not entry.get("subject_open", True):
            continue
        entry_subject = (
            uuid.UUID(entry["subject_id"]) if entry.get("subject_id")
            else None)
        if not scope.allows_row(entry_subject, entry.get("subject_kind")):
            continue
        provisional.append(entry)
    provisional = apply_series_identity(provisional, closed_instances)
    # GG: same admission as the whole-life brief -- due
    # today/tomorrow provisionals always name, cap bounds rest.
    from app.services.brief_quality import select_unaccepted_shown

    provisional_shown = select_unaccepted_shown(provisional)
    for entry in provisional_shown[:2]:
        highlights.append(msg(
            language, "not_accepted", title=entry["title"],
            when=msg(language, "when_overdue"
                     if entry["bucket"] == "overdue" else "when_due"),
            due=entry["due_date"],
        ))

    # Derived open-loops are subject-tagged (AY): this partition's
    # threads ride the brief, other partitions' never borrow in.
    from app.models.open_loops import OpenLoop

    loop_rows = list((await session.execute(
        select(OpenLoop).where(
            OpenLoop.owner_user_id == owner,
            partition_condition(OpenLoop, scope),
            col(OpenLoop.state).in_(["proposed", "ratified"]),
        ).order_by(col(OpenLoop.due_at).asc().nulls_last(),
                   col(OpenLoop.created_at).desc()).limit(10))).scalars())
    open_loops = [{
        "id": str(row.id), "kind": row.kind, "state": row.state,
        "title": row.title,
        "due_at": row.due_at.replace(tzinfo=UTC).isoformat() if row.due_at else None,
        "subject_id": str(row.subject_id) if row.subject_id else None,
    } for row in loop_rows
        if not (grant.window_start and row.created_at < grant.window_start)
        and not (grant.window_end and row.created_at >= grant.window_end)]

    result: dict = {
        "moment": moment,
        "language": language,
        "language_source": language_source,
        "scope": "all_subjects" if scope.all_subjects else "subject_partition",
        "subject_ids": sorted(str(v) for v in scope.allowed_ids),
        "include_self": scope.include_self_null,
        "silent": False,
        "headline": None,
        "highlights": highlights,
        "summary": {
            "overdue_count": overdue,
            "total_open_commitments": len(open_commitments),
            "recent_captures_count": len(recent),
        },
        "counts": {"open_commitments": len(open_commitments), "overdue": overdue,
                   "unaccepted_due": len(provisional)},
        "unaccepted_due": provisional_shown,
        "unaccepted_due_count": len(provisional),
        "provisional_obligation_count": len(provisional),
        "open_commitments": open_commitments[:25],
        "recent_captures": recent,
        # Sections with no subject tagging yet are empty, never borrowed
        # from another partition.
        "calendar_today": [], "user_context": [], "needs_review": [],
        "active_threads": [], "open_loops": open_loops, "structures": [],
        "connector_headlines": [],
        "walled_sections": ["calendar", "user_context", "threads",
                            "structures", "connectors"],
    }
    # Budget: shed capture text first, then capture rows; commitments last.
    while len(json.dumps(result, default=str)) > max_chars and result["recent_captures"]:
        result["recent_captures"].pop()
    while len(json.dumps(result, default=str)) > max_chars and len(result["open_commitments"]) > 1:
        result["open_commitments"].pop()
    result["truncated"] = (
        len(result["recent_captures"]) < len(recent)
        or len(result["open_commitments"]) < len(open_commitments))
    raw = json.dumps(result, ensure_ascii=False, default=str).encode()
    result["budget"] = {"bytes": len(raw), "approx_tokens": max(1, len(raw) // 4),
                        "max_chars": max_chars}
    return result
