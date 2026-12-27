"""Read-only, evidence-grounded starting suggestions over universal commitments."""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.files import Commitment
from app.models.planning import PlanningProfile, WorkBreakdownItem, WorkSession

# CO: a suggested start still needs a duration, but an unstated plan
# is unknown -- never recorded as planned_minutes. This value is only
# the labelled proposal when no estimate/preference evidence exists;
# it matches the old silent default so suggestions are unchanged.
PROPOSED_START_MINUTES = 25


class _PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


async def _resolve_start_minutes(
    session: AsyncSession, record: Commitment, minutes: int | None,
    minutes_source: str | None, breakdown: WorkBreakdownItem | None,
) -> tuple[int, str, str]:
    """(minutes, source, evidence): explicit > inferred > proposed.

    Inferred from a stated breakdown/commitment estimate (capped at
    the proposed start, so a long estimate does not become a long
    first step) or the planning profile's preferred blocks.
    """
    if minutes is not None:
        return minutes, minutes_source or "explicit", "caller"
    estimate = None
    evidence = None
    if breakdown is not None and breakdown.estimated_minutes:
        estimate, evidence = breakdown.estimated_minutes, "breakdown_estimate"
    else:
        raw = (record.data or {}).get("estimated_minutes")
        try:
            estimate = int(raw) if raw is not None else None
        except (TypeError, ValueError):
            estimate = None
        if estimate:
            evidence = "commitment_estimate"
    if estimate:
        return min(estimate, PROPOSED_START_MINUTES), "inferred", evidence
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == record.owner_user_id,
    ))).scalars().first()
    preferred = [value for value in (profile.preferred_block_minutes if profile else [])
                 if 5 <= value <= 720]
    if preferred:
        return max(preferred), "inferred", "planning_profile"
    return PROPOSED_START_MINUTES, "proposed", "unknown"


async def suggest_next_step(
    session: AsyncSession, record: Commitment, minutes: int | None = None,
    *, minutes_source: str | None = None,
) -> dict:
    """Suggest a bounded start, never a fabricated task requirement or effort estimate.

    ``minutes=None`` means the planned duration is unknown: the
    suggestion carries a labelled inferred/proposed start duration
    (``start_minutes_source``), and callers must not record it as the
    owner's ``planned_minutes`` unless the owner adopts it.
    """
    if (record.data or {}).get("fulfillment_pending"):
        action = record.data.get("fulfillment_action", "deliver")
        title = record.title if record.title.casefold().startswith(action + " ") else f"{action.title()} {record.title}"
        start_minutes, source_kind, evidence = await _resolve_start_minutes(
            session, record, minutes, minutes_source, None)
        return {"commitment_id": str(record.id), "title": title,
                "start_minutes": start_minutes,
                "start_minutes_source": source_kind,
                "start_minutes_evidence": evidence,
                "grounded": True, "is_completion_estimate": False,
                "source": {"type": "commitment", "id": str(record.id)},
                "token": hashlib.sha256(f"{record.id}:{record.updated_at}:{action}".encode()).hexdigest()}
    breakdown = (await session.execute(select(WorkBreakdownItem).where(
        WorkBreakdownItem.owner_user_id == record.owner_user_id, WorkBreakdownItem.commitment_id == record.id,
        WorkBreakdownItem.status.in_(["ready", "in_progress"]),
    ).order_by(WorkBreakdownItem.position, WorkBreakdownItem.created_at).limit(1))).scalars().first()
    source = (record.data or {}).get("instructions") or {}
    quote = None
    provenance = None
    if breakdown:
        title = breakdown.title
        provenance = {"type": "work_breakdown_item", "id": str(breakdown.id), "origin": breakdown.origin}
        support = next((step for step in (record.data or {}).get("action_steps", [])
                        if step.get("id") == str(breakdown.id)), None)
        quote = support.get("quote") if support else None
        if support:
            provenance = {**provenance, "claim_id": support["claim_id"], "capture_id": support["capture_id"]}
        uncertainty = "A short start, not an estimate of the remaining work." if support else None
    else:
        parser = _PlainText()
        parser.feed(str(source.get("text") or record.description or ""))
        plain = " ".join(parser.parts)
        sentences = re.split(r"(?<=[.!?])\s+|[\n\r]+", plain)
        quote = next((part.strip() for part in sentences if re.match(
            r"^(?:[-*•\d.)]+\s*)?(?:read|answer|write|solve|review|open|list|outline|complete|prepare|"
            r"collect|compare|calculate|practice|draft|check|upload|submit|call|book)\b", part.strip(), re.I,
        )), None)
        if quote:
            title = quote[:500]
            provenance = source.get("source") or {
                "type": "commitment_description",
                "id": str(record.id),
            }
            uncertainty = "This is a short start on a quoted instruction; remaining effort is unknown."
        else:
            title = f"Open the instructions for {record.title} and identify the first required action"
            uncertainty = "No actionable instructions were captured; this is a general starting suggestion."
    recent = (await session.execute(select(WorkSession).where(
        WorkSession.owner_user_id == record.owner_user_id, WorkSession.commitment_id == record.id,
    ).order_by(WorkSession.created_at.desc()).limit(1))).scalars().first()
    if (
        recent and recent.data.get("suggestion_helpful") is False
        and recent.ended_at and recent.ended_at > datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        and (recent.data.get("suggested_step") or {}).get("title") == title
    ):
        title = f"Identify what is blocking {record.title} and choose a smaller starting step"
        quote, provenance = None, None
        uncertainty = "The previous suggestion was marked unhelpful; this asks for the blocker instead of repeating it."
    start_minutes, source_kind, evidence = await _resolve_start_minutes(
        session, record, minutes, minutes_source, breakdown)
    payload = {"commitment_id": str(record.id), "title": title,
               "start_minutes": start_minutes,
               "start_minutes_source": source_kind,
               "start_minutes_evidence": evidence,
               "breakdown_item_id": str(breakdown.id) if breakdown else None,
               "grounded": provenance is not None, "evidence_quote": quote, "source": provenance,
               "uncertainty": uncertainty, "is_completion_estimate": False}
    # The token identifies the suggested step, not its duration: a
    # caller who adopts the step without stating planned minutes
    # (unknown) must still validate, and changing only the proposed
    # duration does not make the step itself stale.
    identity = {key: value for key, value in payload.items()
                if not key.startswith("start_minutes")}
    token = hashlib.sha256(json.dumps(
        {**identity, "updated_at": record.updated_at.isoformat()},
        sort_keys=True).encode()).hexdigest()
    return {**payload, "token": token}
