"""Deterministic time calculations over inferred membership sets.

The only place structure numbers come from. The assistant/brief may phrase
the result; it may never compute it. Headline is always
``certain + ambiguous``, never a blended point estimate, with coverage and
a session drill-down. AFK intervals are subtracted; overlaps never
double-count within a structure.
"""

import uuid
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.utils.intervals import (
    interval_seconds,
    naive_utc,
    subtract_intervals,
    union_intervals,
)
from app.models.inference import InferredStructure, MembershipAssignment
from app.models.ingest import Event
from app.services.inference_signals import facets_for_event


def _clip(
    start: datetime, end: datetime, window_start: datetime, window_end: datetime
) -> tuple[datetime, datetime] | None:
    clipped = (max(naive_utc(start), window_start), min(naive_utc(end), window_end))
    return clipped if clipped[1] > clipped[0] else None


async def _afk_and_observed(
    session: AsyncSession, owner_user_id: uuid.UUID,
    window_start: datetime, window_end: datetime,
) -> tuple[list[tuple[datetime, datetime]], float]:
    events = list((
        await session.execute(
            select(Event).where(
                Event.owner_user_id == owner_user_id,
                col(Event.is_superseded).is_(False),
                col(Event.start_time) < window_end,
            )
        )
    ).scalars().all())
    afk: list[tuple[datetime, datetime]] = []
    observed: list[tuple[datetime, datetime]] = []
    for event in events:
        facet = facets_for_event(event)
        clipped = _clip(facet.start, facet.end, window_start, window_end)
        if clipped is None or facet.cancelled:
            continue
        if facet.is_afk:
            afk.append(clipped)
        elif not facet.is_all_day:
            observed.append(clipped)
    observed_active = interval_seconds(subtract_intervals(observed, afk))
    return afk, observed_active


async def structure_time(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    structure_id: uuid.UUID,
    start: datetime,
    end: datetime,
) -> dict | None:
    structure = await session.get(InferredStructure, structure_id)
    if structure is None or structure.owner_user_id != owner_user_id:
        return None
    window_start, window_end = naive_utc(start), naive_utc(end)
    if window_end <= window_start:
        raise ValueError("end must be after start")
    memberships = list((
        await session.execute(
            select(MembershipAssignment).where(
                MembershipAssignment.owner_user_id == owner_user_id,
                MembershipAssignment.structure_id == structure_id,
                col(MembershipAssignment.band) != "excluded",
                col(MembershipAssignment.start_time) < window_end,
                col(MembershipAssignment.end_time) > window_start,
            ).order_by(col(MembershipAssignment.start_time).asc())
        )
    ).scalars().all())
    afk, observed_active = await _afk_and_observed(
        session, owner_user_id, window_start, window_end)
    window_seconds = (window_end - window_start).total_seconds()
    coverage = min(1.0, observed_active / window_seconds) if window_seconds else 0.0

    certain_intervals: list[tuple[datetime, datetime]] = []
    ambiguous_intervals: list[tuple[datetime, datetime]] = []
    scheduled_intervals: list[tuple[datetime, datetime]] = []
    breakdown = []
    expected_seconds = 0.0
    seen_targets: dict[uuid.UUID, float] = {}
    for membership in memberships:
        clipped = _clip(
            membership.start_time, membership.end_time, window_start, window_end)
        if clipped is None:
            continue
        active = subtract_intervals([clipped], afk)
        active_seconds = interval_seconds(active)
        if membership.band == "certain" or membership.origin == "user_pin":
            certain_intervals.extend(active)
        elif membership.band == "ambiguous":
            ambiguous_intervals.extend(active)
        if (membership.components or {}).get("is_calendar"):
            scheduled_intervals.append(clipped)
        # Expected value: per-target max-p dedupe so overlapping rows for the
        # same session never double-count.
        prior_p = seen_targets.get(membership.target_id, 0.0)
        if membership.p > prior_p:
            expected_seconds += (membership.p - prior_p) * active_seconds
            seen_targets[membership.target_id] = membership.p
        breakdown.append({
            "target_type": membership.target_type,
            "target_id": str(membership.target_id),
            "start_time": membership.start_time.isoformat(),
            "end_time": membership.end_time.isoformat(),
            "p": membership.p,
            "band": membership.band,
            "origin": membership.origin,
            "active_seconds": active_seconds,
            "components": membership.components,
        })
    certain_seconds = interval_seconds(certain_intervals)
    # Ambiguous never double-counts time already certain.
    ambiguous_seconds = interval_seconds(
        subtract_intervals(ambiguous_intervals, union_intervals(certain_intervals))
    )
    scheduled_seconds = interval_seconds(scheduled_intervals)
    display = (
        f"{certain_seconds / 3600:.1f}h + {ambiguous_seconds / 3600:.1f}h ambiguous"
    )
    if coverage < 0.5:
        display += f" (based on partial data, coverage {coverage:.0%})"
    return {
        "structure_id": str(structure.id),
        "kind": structure.kind,
        "label": structure.label,
        "state": structure.state,
        "ratified": structure.state == "ratified",
        # Owner recall-on-ask may show tentative totals, hedged (§2);
        # they are never brief/grant facts before ratification.
        "hedge": (
            None if structure.state == "ratified"
            else "forming/inferred — not confirmed"
        ),
        "from": window_start.isoformat(),
        "to": window_end.isoformat(),
        "certain_seconds": certain_seconds,
        "ambiguous_seconds": ambiguous_seconds,
        "expected_seconds": round(expected_seconds, 3),
        "scheduled_seconds": scheduled_seconds,
        "observed_seconds": certain_seconds + ambiguous_seconds,
        "coverage": round(coverage, 4),
        "display": display,
        "breakdown": breakdown,
    }


async def all_structures_time(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    start: datetime,
    end: datetime,
    allocation: str = "multi",
) -> dict:
    """Week view. ``multi`` is honest per-structure totals (a session can be
    both work and Project X); ``primary`` allocates each target to its
    highest-p competing structure, ties staying ambiguous, and is labeled
    as allocated."""
    structures = list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_user_id,
                col(InferredStructure.state).in_(
                    ("candidate", "proposed", "ratified", "dormant", "ended")),
            )
        )
    ).scalars().all())
    results = []
    for structure in structures:
        result = await structure_time(
            session, owner_user_id=owner_user_id, structure_id=structure.id,
            start=start, end=end,
        )
        if result and (result["certain_seconds"] or result["ambiguous_seconds"]):
            results.append(result)
    if allocation == "primary":
        # Recompute certain totals with each target allocated once.
        window_start, window_end = naive_utc(start), naive_utc(end)
        memberships = list((
            await session.execute(
                select(MembershipAssignment).where(
                    MembershipAssignment.owner_user_id == owner_user_id,
                    col(MembershipAssignment.band) != "excluded",
                    col(MembershipAssignment.start_time) < window_end,
                    col(MembershipAssignment.end_time) > window_start,
                )
            )
        ).scalars().all())
        by_target: dict[uuid.UUID, list[MembershipAssignment]] = {}
        for membership in memberships:
            by_target.setdefault(membership.target_id, []).append(membership)
        allocated: dict[uuid.UUID, float] = {}
        for group in by_target.values():
            group.sort(key=lambda m: -m.p)
            top = group[0]
            tied = len(group) > 1 and group[0].p - group[1].p < 0.15
            clipped = _clip(top.start_time, top.end_time, window_start, window_end)
            if clipped is None:
                continue
            seconds = (clipped[1] - clipped[0]).total_seconds()
            if not tied and top.band == "certain":
                allocated[top.structure_id] = (
                    allocated.get(top.structure_id, 0.0) + seconds)
        for result in results:
            result["allocated_certain_seconds"] = allocated.get(
                uuid.UUID(result["structure_id"]), 0.0)
    return {
        "from": naive_utc(start).isoformat(),
        "to": naive_utc(end).isoformat(),
        "allocation": allocation,
        "structures": results,
    }
