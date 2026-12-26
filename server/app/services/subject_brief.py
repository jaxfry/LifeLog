"""Per-subject brief: the walled counterpart of the whole-life brief.

Used whenever a grant is subject-scoped, or walls are active and the
grant is not all-subjects (legacy self-only grants included). It reads
only partition-tagged captures/commitments through
``partition_condition`` -- never claims, threads, user context, or
connector sections, none of which are subject-tagged yet. Reading less
is the wall; the shape mirrors the whole-life brief's core keys so
clients do not need a second parser. Generated text renders in the
owner's language and slow cadences carry their cadence block +
highlight, exactly as the whole-life brief does (megaloop Z): putting
up a wall must not silently drop the owner's language or rhythms.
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
    open_commitments = []
    for row in commitments:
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
        "counts": {"open_commitments": len(open_commitments), "overdue": overdue},
        "open_commitments": open_commitments[:25],
        "recent_captures": recent,
        # Sections with no subject tagging yet are empty, never borrowed
        # from another partition.
        "calendar_today": [], "user_context": [], "needs_review": [],
        "active_threads": [], "open_loops": [], "structures": [],
        "connector_headlines": [],
        "walled_sections": ["calendar", "user_context", "threads",
                            "open_loops", "structures", "connectors"],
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
