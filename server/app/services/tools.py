"""Deterministic assistant tools owned by the LifeLog base.

Every tool executes base services against durable data; the LLM only selects
tools and arguments and explains the results. Calculations are never
approximated inside a prompt window.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.captures import Capture
from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, CommitmentProgress, PlanBlock
from app.models.ingest import Event, RawLog
from app.models.kernel import Entity
from app.models.planning import PlannerRun
from app.models.sources import SourceConnection, SourceRecord
from app.services.context import scoped_target_ids, target_visible
from app.services.inbox import upsert_review_item
from app.services.kernel import aggregate_duration, get_current_entity_by_name, get_entity_graph
from app.services.measurements import aggregate_measurements
from app.services.planning import generate_plan
from app.services.query_planning import QueryIntent, plan_query
from app.services.retrieval import retrieve

MAX_TOOLS_PER_CHAT = 3


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    # Database timestamps are naive UTC, not local wall times.
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value).isoformat()


class SearchMemoriesArgs(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=10, ge=1, le=30)
    occurred_from: datetime | None = None
    occurred_until: datetime | None = None
    allow_semantic: bool = True
    exclude_source_ids: list[uuid.UUID] = Field(default_factory=list, max_length=4096)


class InvestigateInformationGapArgs(BaseModel):
    claim_id: uuid.UUID


class TraverseGraphArgs(BaseModel):
    entity_name: str = Field(min_length=1, max_length=500)
    entity_type: str | None = Field(default=None, max_length=100)
    depth: int = Field(default=2, ge=1, le=3)
    limit: int = Field(default=25, ge=1, le=200)


class CalculateDurationArgs(BaseModel):
    predicate: str | None = Field(default=None, max_length=100)
    entity_type: str | None = Field(default=None, max_length=100)
    entity_name: str | None = Field(default=None, max_length=500)
    occurred_from: datetime | None = None
    occurred_until: datetime | None = None


class AggregateMeasurementsArgs(BaseModel):
    entity_type: str | None = Field(default=None, max_length=100)
    entity_name: str | None = Field(default=None, max_length=500)
    metric: str | None = Field(default=None, max_length=100)
    occurred_from: datetime | None = None
    occurred_until: datetime | None = None


class ListDeadlinesArgs(BaseModel):
    due_from: datetime | None = None
    due_until: datetime | None = None
    limit: int = Field(default=20, ge=1, le=100)


class InspectCommitmentProgressArgs(BaseModel):
    commitment_title: str = Field(min_length=1, max_length=500)


class FindConflictsArgs(BaseModel):
    occurred_from: datetime
    occurred_until: datetime


class GeneratePlanArgs(BaseModel):
    horizon_days: int = Field(default=7, ge=1, le=90)
    daily_capacity_minutes: int = Field(default=120, ge=15, le=1440)
    block_minutes: int | None = Field(default=None, ge=5, le=1440)


class CompareTimePeriodsArgs(BaseModel):
    entity_type: str | None = Field(default=None, max_length=100)
    entity_name: str | None = Field(default=None, max_length=500)
    predicate: str | None = Field(default=None, max_length=100)
    from_1: datetime
    until_1: datetime
    from_2: datetime
    until_2: datetime


class ResolveSourceHistoryArgs(BaseModel):
    external_key: str = Field(min_length=1, max_length=500)


class ProposeActionArgs(BaseModel):
    summary: str = Field(min_length=1, max_length=1000)
    action: dict = Field(default_factory=dict)
    consequential: bool = False
    proposed_by: str | None = Field(default=None, max_length=120)


class PlanQueryArgs(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    intents: list[QueryIntent] = Field(default_factory=list, max_length=len(QueryIntent))


class InspectEvidenceArgs(BaseModel):
    source_id: uuid.UUID
    limit: int = Field(default=12, ge=1, le=30)


class InspectClaimHistoryArgs(BaseModel):
    entity_name: str | None = Field(default=None, max_length=500)
    entity_type: str | None = Field(default=None, max_length=100)
    predicate: str | None = Field(default=None, max_length=100)
    known_at: datetime | None = None
    valid_at: datetime | None = None
    limit: int = Field(default=20, ge=1, le=100)


class InspectCoverageArgs(BaseModel):
    occurred_from: datetime
    occurred_until: datetime


class UserContextArgs(BaseModel):
    kind: str | None = None
    key: str | None = None


class ConversationSearchArgs(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    limit: int = Field(default=10, ge=1, le=20)


class CurrentWorkArgs(BaseModel):
    now: datetime | None = None
    available_minutes: int = Field(default=15, ge=1, le=240)


class SchoolTodayArgs(BaseModel):
    now: datetime | None = None


class InspectCourseEvidenceArgs(BaseModel):
    course_name: str = Field(min_length=1, max_length=300)
    query: str | None = Field(default=None, max_length=1000)
    limit: int = Field(default=12, ge=1, le=30)


class InspectSchoolworkArgs(BaseModel):
    course_name: str | None = Field(default=None, max_length=300)
    include_completed: bool = False
    limit: int = Field(default=30, ge=1, le=100)
    timezone: str = Field(default="UTC", min_length=1, max_length=100)


class InspectMasteryArgs(BaseModel):
    course_name: str = Field(min_length=1, max_length=300)
    limit: int = Field(default=30, ge=1, le=100)


class ListCoursesArgs(BaseModel):
    include_inactive: bool = False


class InspectClassMeetingArgs(BaseModel):
    meeting_id: uuid.UUID


class CalculateSchoolWorkloadArgs(BaseModel):
    due_until: datetime | None = None


class InspectProgressCandidatesArgs(BaseModel):
    commitment_title: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=30, ge=1, le=100)


class GroundedPracticeArgs(BaseModel):
    course_name: str = Field(min_length=1, max_length=300)
    topic: str = Field(min_length=1, max_length=1000)
    question_count: int = Field(default=5, ge=1, le=20)


TOOL_ARGS: dict[str, type[BaseModel]] = {
    "search_memories": SearchMemoriesArgs,
    "inspect_situation": SearchMemoriesArgs,
    "investigate_information_gap": InvestigateInformationGapArgs,
    "traverse_graph": TraverseGraphArgs,
    "calculate_duration": CalculateDurationArgs,
    "aggregate_measurements": AggregateMeasurementsArgs,
    "list_deadlines": ListDeadlinesArgs,
    "inspect_commitment_progress": InspectCommitmentProgressArgs,
    "find_scheduling_conflicts": FindConflictsArgs,
    "generate_plan": GeneratePlanArgs,
    "compare_time_periods": CompareTimePeriodsArgs,
    "resolve_source_history": ResolveSourceHistoryArgs,
    "propose_action": ProposeActionArgs,
    "plan_query": PlanQueryArgs,
    "inspect_evidence": InspectEvidenceArgs,
    "inspect_claim_history": InspectClaimHistoryArgs,
    "inspect_coverage": InspectCoverageArgs,
    "inspect_user_context": UserContextArgs,
    "search_conversations": ConversationSearchArgs,
    "current_workload": CurrentWorkArgs,
    "school_today": SchoolTodayArgs,
    "inspect_course_evidence": InspectCourseEvidenceArgs,
    "inspect_schoolwork": InspectSchoolworkArgs,
    "inspect_mastery": InspectMasteryArgs,
    "list_courses": ListCoursesArgs,
    "inspect_class_meeting": InspectClassMeetingArgs,
    "calculate_school_workload": CalculateSchoolWorkloadArgs,
    "simulate_school_plan": GeneratePlanArgs,
    "inspect_progress_candidates": InspectProgressCandidatesArgs,
    "generate_grounded_practice": GroundedPracticeArgs,
}

TOOL_DESCRIPTIONS: dict[str, str] = {
    "investigate_information_gap": (
        "Investigate a date or text question (requirements, instructions, related records) using authorized "
        "source lookups; retain quoted evidence, never change tasks. Text findings are evidence, not verified answers."
    ),
    "inspect_situation": "Inspect grounded observations, unresolved subjects and information gaps relevant to a query.",
    "search_memories": (
        "Search indexed memories (events, timeline entries, summaries, entities) "
        "relevant to a query."
    ),
    "traverse_graph": (
        "Return current facts around a named entity (its relations, neighbors, "
        "and events), up to depth 3."
    ),
    "calculate_duration": (
        "Total valid-time duration for relations (e.g. predicate 'studied_for'), "
        "optionally per entity, in a time window."
    ),
    "aggregate_measurements": (
        "Summary statistics (count, sum, average, min, max, latest) for numeric "
        "measurements per entity and metric."
    ),
    "list_deadlines": "Open commitments with due dates in an optional window.",
    "inspect_commitment_progress": "One commitment and its recorded progress entries.",
    "find_scheduling_conflicts": "Overlapping plan blocks within a time window.",
    "generate_plan": (
        "Generate deterministic suggested plan blocks from open commitments "
        "for a horizon."
    ),
    "compare_time_periods": (
        "Compare durations between two time periods (delta seconds and percent)."
    ),
    "resolve_source_history": (
        "The revision history of one external source record (external_key)."
    ),
    "propose_action": (
        "Propose a state change for the user's confirmation; nothing executes "
        "until accepted."
    ),
    "plan_query": "Map selected intents to bounded retrieval and computation steps.",
    "inspect_evidence": "Inspect exact spans and locators for one owner-scoped source.",
    "inspect_claim_history": "Inspect grounded accepted, conflicting, and historical claims.",
    "inspect_coverage": "Measure which owner-scoped sources have data in a period.",
    "inspect_user_context": (
        "Inspect user-declared background, goals, instructions, preferences, and decisions."
    ),
    "search_conversations": "Recall scoped past conversations; assistant text is continuity, not proof of life facts.",
    "current_workload": "Current shared obligations and a bounded feasible start; uncaptured work stays unknown.",
    "school_today": "Exact current School dashboard: next class, open work, and overdue count.",
    "inspect_course_evidence": (
        "Retrieve exact owner-scoped evidence spans for a course, suitable for grounded "
        "explanations, study guides, and practice questions."
    ),
    "inspect_schoolwork": "List canonical School work joined to exact commitment state.",
    "inspect_mastery": (
        "Inspect learning objectives and evidence-backed mastery observations without "
        "inventing mastery for uncovered topics."
    ),
    "list_courses": "List the owner's current School course sections.",
    "inspect_class_meeting": "Inspect one class meeting and its timestamped capture evidence.",
    "calculate_school_workload": (
        "Calculate remaining confirmed School effort and deadline coverage without model arithmetic."
    ),
    "simulate_school_plan": "Simulate a deterministic School plan without saving any blocks.",
    "inspect_progress_candidates": "Inspect pending, provenance-bearing School progress suggestions.",
    "generate_grounded_practice": (
        "Return the exact cited lesson evidence from which the assistant may create practice questions."
    ),
}


def tool_catalog() -> str:
    """Compact JSON catalog of tool names, descriptions, and argument schemas."""
    catalog = {}
    for name, args_model in TOOL_ARGS.items():
        if name not in _HANDLERS:
            continue
        schema = args_model.model_json_schema()
        catalog[name] = {
            "description": TOOL_DESCRIPTIONS[name],
            "parameters": {"properties": schema.get("properties", {}), "required": schema.get("required", [])},
        }
    return json.dumps(catalog)


async def _resolve_entity(
    session: AsyncSession,
    name: str | None,
    entity_type: str | None,
    user_id: uuid.UUID,
) -> Entity | None:
    if not name:
        return None
    if entity_type:
        return await get_current_entity_by_name(
            session, entity_type, name, owner_user_id=user_id
        )
    result = await session.execute(
        select(Entity)
        .where(
            Entity.is_superseded == False,
            Entity.owner_user_id == user_id,
            Entity.name == name,
        )
        .limit(1)
    )
    return result.scalars().first()


async def _inspect_situation(
    session: AsyncSession, args: SearchMemoriesArgs, *, user_id: uuid.UUID, area_id: uuid.UUID | None,
) -> dict:
    from app.services.situational_memory import inspect_situation

    return await inspect_situation(session, user_id=user_id, area_id=area_id,
                                   query=args.query, limit=args.limit, allow_semantic=args.allow_semantic)


async def _investigate_information_gap(
    session: AsyncSession, args: InvestigateInformationGapArgs, *, user_id: uuid.UUID, area_id: uuid.UUID | None,
) -> dict:
    from app.services.investigation import investigate_information_gap

    return await investigate_information_gap(session, user_id=user_id, area_id=area_id, claim_id=args.claim_id)


async def _search_memories(session, args: SearchMemoriesArgs, *, user_id, area_id) -> dict:
    hits = await retrieve(
        session,
        args.query,
        limit=args.limit,
        user_id=user_id,
        area_id=area_id,
        require_owner_metadata=True,
        occurred_from=args.occurred_from,
        occurred_until=args.occurred_until,
        allow_semantic=args.allow_semantic,
        exclude_source_ids=set(args.exclude_source_ids),
    )
    return {
        "hits": [
            {
                "source_type": hit.source_type,
                "source_id": str(hit.source_id),
                "title": hit.title,
                "content": (hit.content or "")[:1500],
                "occurred_at": _iso(hit.occurred_at),
                "score": round(hit.score, 4),
            }
            for hit in hits
        ]
    }


async def _traverse_graph(session, args: TraverseGraphArgs, *, user_id, area_id) -> dict:
    entity = await _resolve_entity(session, args.entity_name, args.entity_type, user_id)
    if entity is None:
        return {"error": f"no current entity named {args.entity_name!r}"}
    entities, events, relations, truncated = await get_entity_graph(
        session, entity.id, depth=args.depth, relation_limit=args.limit, user_id=user_id, area_id=area_id
    )
    names = {item.id: item.name for item in [entity, *entities]}
    return {
        "entity": {"id": str(entity.id), "name": entity.name, "entity_type": entity.entity_type},
        "neighbors": [names[item.id] for item in entities if item.id in names],
        "events": [str(item.id) for item in events],
        "relations": [
            {
                "subject": names.get(relation.subject_id, str(relation.subject_id)),
                "predicate": relation.predicate,
                "object": names.get(relation.object_id, str(relation.object_id)),
                "occurred_from": _iso(relation.occurred_from),
                "occurred_until": _iso(relation.occurred_until),
                "confidence": relation.confidence,
            }
            for relation in relations
        ],
        "truncated": truncated,
    }


async def _calculate_duration(session, args: CalculateDurationArgs, *, user_id, area_id) -> dict:
    entity = await _resolve_entity(session, args.entity_name, args.entity_type, user_id)
    if args.entity_name and entity is None:
        return {"error": f"no current entity named {args.entity_name!r}"}
    rows = await aggregate_duration(
        session,
        entity_id=entity.id if entity else None,
        entity_type=args.entity_type,
        predicate=args.predicate,
        occurred_from=args.occurred_from,
        occurred_until=args.occurred_until,
        area_id=area_id,
        user_id=user_id,
    )
    from app.core.utils.intervals import interval_seconds

    intervals = [
        (datetime.fromisoformat(value["start_at"]), datetime.fromisoformat(value["end_at"]))
        for row in rows for value in row["intervals"]
    ]
    return {
        "total_seconds": round(interval_seconds(intervals), 3),
        "per_entity": rows,
        "metric": "union of recorded matching intervals",
        "interpretation": (
            "Overlaps count once in the total. Categories may overlap; recorded time is not proof of attention."
        ),
    }


async def _aggregate_measurements(session, args: AggregateMeasurementsArgs, *, user_id, area_id) -> dict:
    entity = await _resolve_entity(session, args.entity_name, args.entity_type, user_id)
    if args.entity_name and entity is None:
        return {"error": f"no current entity named {args.entity_name!r}"}
    rows = await aggregate_measurements(
        session,
        entity_id=entity.id if entity else None,
        entity_type=args.entity_type,
        metric=args.metric,
        occurred_from=args.occurred_from,
        occurred_until=args.occurred_until,
        area_id=area_id,
        user_id=user_id,
    )
    return {"measurements": rows}


async def _list_deadlines(session, args: ListDeadlinesArgs, *, user_id, area_id) -> dict:
    from datetime import date as date_type
    from datetime import time as time_type
    from zoneinfo import ZoneInfo

    statement = select(Commitment).where(
        Commitment.owner_user_id == user_id,
        Commitment.status.in_(["suggested", "planned", "in_progress"]),
    )
    if area_id is not None:
        from app.services.context import scoped_target_ids

        scoped = await scoped_target_ids(
            session, area_id=area_id, user_id=user_id, target_type="commitment"
        )
        if not scoped:
            return {"deadlines": [], "truncated": False, "total_matching": 0}
        statement = statement.where(Commitment.id.in_(list(scoped)))
    # Never truncate date-only deadlines (due_at IS NULL) before evaluating the
    # requested window; filter and order by effective deadline before slicing.
    candidates = (
        await session.execute(
            statement.order_by(col(Commitment.due_at).asc().nulls_last(), col(Commitment.created_at).asc()).limit(2000)
        )
    ).scalars().all()
    from app.services.commitments import deadline_boundary

    def _window_bounds(item: Commitment) -> tuple[datetime | None, datetime | None]:
        if item.due_at is not None:
            return item.due_at, item.due_at
        due_date = (item.data or {}).get("due_date")
        if not due_date:
            return None, None
        tz = ZoneInfo((item.data or {}).get("deadline_timezone") or "UTC")
        day = date_type.fromisoformat(due_date)
        start = datetime.combine(day, time_type(), tz).astimezone(UTC).replace(tzinfo=None)
        end = deadline_boundary(item)
        return start, end

    matched: list[Commitment] = []
    for item in candidates:
        start, end = _window_bounds(item)
        if args.due_from and (end is None or end < args.due_from):
            continue
        if args.due_until and (start is None or start > args.due_until):
            continue
        matched.append(item)

    matched.sort(key=lambda item: deadline_boundary(item) or datetime(9999, 12, 31, 23, 59, 59))
    total_matching = len(matched)
    commitments = matched[: args.limit]
    return {
        "deadlines": [
            {
                "id": str(item.id),
                "title": item.title,
                "status": item.status,
                "due_at": _iso(item.due_at), "due_date": (item.data or {}).get("due_date"),
                "deadline_timezone": (item.data or {}).get("deadline_timezone"),
                "description": item.description,
            }
            for item in commitments
        ],
        "truncated": total_matching > len(commitments) or len(candidates) >= 2000,
        "total_matching": total_matching,
    }


async def _inspect_commitment_progress(
    session, args: InspectCommitmentProgressArgs, *, user_id, **_
) -> dict:
    commitment = (
        await session.execute(
            select(Commitment)
            .where(Commitment.owner_user_id == user_id)
            .where(Commitment.title.ilike(f"%{args.commitment_title}%"))
            .order_by(col(Commitment.created_at).desc())
            .limit(1)
        )
    ).scalars().first()
    if commitment is None:
        return {"error": f"no commitment matching {args.commitment_title!r}"}
    progress = (
        await session.execute(
            select(CommitmentProgress)
            .where(CommitmentProgress.commitment_id == commitment.id)
            .order_by(col(CommitmentProgress.observed_at).asc())
        )
    ).scalars().all()
    return {
        "commitment": {
            "id": str(commitment.id),
            "title": commitment.title,
            "status": commitment.status,
            "due_at": _iso(commitment.due_at),
        },
        "progress": [
            {
                "amount": entry.amount,
                "unit": entry.unit,
                "observed_at": _iso(entry.observed_at),
                "note": entry.note,
            }
            for entry in progress
        ],
    }


async def _find_conflicts(session, args: FindConflictsArgs, *, user_id, **_) -> dict:
    blocks = (
        await session.execute(
            select(PlanBlock)
            .where(PlanBlock.owner_user_id == user_id)
            .where(PlanBlock.status.in_(["suggested", "accepted", "completed"]))
            .where(PlanBlock.start_at < args.occurred_until)
            .where(PlanBlock.end_at > args.occurred_from)
            .order_by(col(PlanBlock.start_at).asc())
        )
    ).scalars().all()
    conflicts = []
    for index, first in enumerate(blocks):
        for second in blocks[index + 1 :]:
            overlap_start = max(first.start_at, second.start_at)
            overlap_end = min(first.end_at, second.end_at)
            if overlap_end > overlap_start:
                conflicts.append(
                    {
                        "block_a": {
                            "id": str(first.id),
                            "start_at": _iso(first.start_at),
                            "end_at": _iso(first.end_at),
                        },
                        "block_b": {
                            "id": str(second.id),
                            "start_at": _iso(second.start_at),
                            "end_at": _iso(second.end_at),
                        },
                        "overlap_minutes": int((overlap_end - overlap_start).total_seconds() // 60),
                    }
                )
    return {"conflicts": conflicts}


async def _generate_plan(session, args: GeneratePlanArgs, *, user_id, area_id=None) -> dict:
    start_at = _now()
    end_at = start_at + timedelta(days=args.horizon_days)
    savepoint = await session.begin_nested()
    try:
        blocks = await generate_plan(
            session,
            start_at,
            end_at,
            owner_user_id=user_id,
            daily_capacity_minutes=args.daily_capacity_minutes,
            block_minutes=args.block_minutes,
            area_id=area_id,
        )
        commitment_ids = {block.commitment_id for block in blocks}
        titles = {
            item.id: item.title
            for item in (
                await session.execute(
                    select(Commitment).where(
                        Commitment.owner_user_id == user_id,
                        Commitment.id.in_(list(commitment_ids)),
                    )
                )
            ).scalars().all()
        }
        result = {
            "blocks": [
                {
                    "commitment": titles.get(block.commitment_id, str(block.commitment_id)),
                    "start_at": _iso(block.start_at),
                    "end_at": _iso(block.end_at),
                    "rationale": block.rationale,
                }
                for block in blocks
            ],
            "infeasible": (
                await session.execute(
                    select(PlannerRun)
                    .where(
                        PlannerRun.owner_user_id == user_id,
                        PlannerRun.window_start_at == start_at,
                        PlannerRun.window_end_at == end_at,
                    )
                    .order_by(PlannerRun.created_at.desc())
                    .limit(1)
                )
            ).scalars().one().output.get("infeasible", []),
            "note": "Simulation only; no blocks or state changes were saved.",
        }
    finally:
        await savepoint.rollback()
    return result


async def _compare_periods(session, args: CompareTimePeriodsArgs, *, user_id, area_id) -> dict:
    entity = await _resolve_entity(session, args.entity_name, args.entity_type, user_id)
    if args.entity_name and entity is None:
        return {"error": f"no current entity named {args.entity_name!r}"}
    first = await aggregate_duration(
        session,
        entity_id=entity.id if entity else None,
        entity_type=args.entity_type,
        predicate=args.predicate,
        occurred_from=args.from_1,
        occurred_until=args.until_1,
        area_id=area_id,
        user_id=user_id,
    )
    second = await aggregate_duration(
        session,
        entity_id=entity.id if entity else None,
        entity_type=args.entity_type,
        predicate=args.predicate,
        occurred_from=args.from_2,
        occurred_until=args.until_2,
        area_id=area_id,
        user_id=user_id,
    )
    seconds_1 = sum(row["seconds"] for row in first)
    seconds_2 = sum(row["seconds"] for row in second)
    delta = seconds_2 - seconds_1
    return {
        "period_1_seconds": round(seconds_1, 3),
        "period_2_seconds": round(seconds_2, 3),
        "delta_seconds": round(delta, 3),
        "delta_percent": round(delta / seconds_1 * 100, 2) if seconds_1 else None,
    }


async def _resolve_source_history(
    session, args: ResolveSourceHistoryArgs, *, user_id, **_
) -> dict:
    record = (
        await session.execute(
            select(SourceRecord)
            .join(SourceConnection, SourceConnection.id == SourceRecord.connection_id)
            .where(
                SourceConnection.user_id == user_id,
                SourceRecord.external_key == args.external_key,
            )
            .limit(1)
        )
    ).scalars().first()
    if record is None:
        return {"error": f"no source record with external_key {args.external_key!r}"}
    logs = (
        await session.execute(
            select(RawLog)
            .where(RawLog.source_record_id == record.id)
            .order_by(col(RawLog.received_at).asc())
        )
    ).scalars().all()
    revisions = []
    for log in logs:
        events = (
            await session.execute(
                select(Event)
                .where(Event.source_log_id == log.id)
                .order_by(col(Event.created_at).asc())
            )
        ).scalars().all()
        revisions.append(
            {
                "raw_log_id": str(log.id),
                "received_at": _iso(log.received_at),
                "revision": log.external_revision,
                "source_updated_at": _iso(log.source_updated_at),
                "events": [
                    {
                        "event_id": str(event.id),
                        "event_type": event.event_type,
                        "is_superseded": event.is_superseded,
                        "superseded_by": str(event.superseded_by) if event.superseded_by else None,
                    }
                    for event in events
                ],
            }
        )
    return {
        "external_key": record.external_key,
        "connection_id": str(record.connection_id),
        "update_policy": record.update_policy,
        "current_revision": record.current_revision,
        "source_updated_at": _iso(record.source_updated_at),
        "revisions": revisions,
    }


async def _plan_query(_session, args: PlanQueryArgs, **_) -> dict:
    return plan_query(args.intents).model_dump(mode="json")


async def _inspect_evidence(
    session, args: InspectEvidenceArgs, *, user_id, area_id, **_
) -> dict:
    from app.models.intelligence import MemorySummary

    derived_claim_ids = []
    derived = await session.get(MemoryClaim, args.source_id)
    summary = await session.get(MemorySummary, args.source_id) if derived is None else None
    if derived is not None:
        if (derived.owner_user_id != user_id or derived.invalidated_at
                or derived.reconciliation_status in {"rejected", "superseded"}
                or not await target_visible(session, user_id=user_id, target_type="memory_claim",
                                            target_id=derived.id, area_id=area_id)):
            return {"error": "Claim unavailable in this scope."}
        derived_claim_ids.append(derived.id)
    elif summary is not None:
        if (summary.owner_user_id != user_id or summary.invalidated_at or summary.is_superseded
                or not await target_visible(session, user_id=user_id, target_type="memory_summary",
                                            target_id=summary.id, area_id=area_id)):
            return {"error": "Summary unavailable in this scope."}
        for ref in summary.evidence_refs[:100]:
            if ref.get("type") == "memory_claim":
                try:
                    derived_claim_ids.append(uuid.UUID(ref["id"]))
                except (ValueError, KeyError, TypeError):
                    continue
    derived_spans = select(ClaimEvidence.span_id).join(MemoryClaim).where(
        MemoryClaim.id.in_(derived_claim_ids), MemoryClaim.owner_user_id == user_id,
        MemoryClaim.invalidated_at.is_(None),
        MemoryClaim.reconciliation_status.notin_(["rejected", "superseded"]),
    )
    documents = (
        await session.execute(
            select(EvidenceDocument)
            .outerjoin(EvidenceSpan, EvidenceSpan.document_id == EvidenceDocument.id)
            .where(
                EvidenceDocument.owner_user_id == user_id,
                EvidenceDocument.is_superseded == False,
                (EvidenceDocument.id == args.source_id)
                | (EvidenceDocument.source_file_id == args.source_id)
                | (EvidenceDocument.source_event_id == args.source_id)
                | (EvidenceDocument.capture_id == args.source_id)
                | (EvidenceSpan.id == args.source_id)
                | (EvidenceSpan.id.in_(derived_spans))
                | (EvidenceSpan.source_chunk_id == args.source_id),
            )
            .distinct()
        )
    ).scalars().all()
    if not documents:
        return {"error": "No owner-scoped evidence found for that source."}
    document_ids = [document.id for document in documents]
    span_query = select(EvidenceSpan).where(EvidenceSpan.document_id.in_(document_ids))
    if derived is not None or summary is not None:
        # Return the cited spans, not unrelated pages from the same documents.
        span_query = span_query.where(EvidenceSpan.id.in_(derived_spans))
    spans = (
        await session.execute(
            span_query
            .order_by(EvidenceSpan.document_id, EvidenceSpan.sequence)
            .limit(args.limit)
        )
    ).scalars().all()
    if user_id is not None:
        spans = [
            span
            for span in spans
            if await target_visible(
                session,
                user_id=user_id,
                target_type="evidence_span",
                target_id=span.id,
                area_id=area_id,
            )
        ]
        visible_document_ids = {span.document_id for span in spans}
        documents = [document for document in documents if document.id in visible_document_ids]
        if not spans:
            return {"error": "No evidence is visible in the active Life Area."}
    return {
        "documents": [
            {
                "id": str(document.id),
                "kind": document.kind,
                "source_file_id": str(document.source_file_id) if document.source_file_id else None,
                "parser": document.parser,
                "parser_version": document.parser_version,
                "created_at": document.created_at.isoformat(),
            }
            for document in documents
        ],
        "spans": [
            {
                "id": str(span.id),
                "text": span.text[:3000],
                "page_number": span.page_number,
                "char_start": span.char_start,
                "char_end": span.char_end,
                "start_seconds": span.start_seconds,
                "end_seconds": span.end_seconds,
                "speaker": span.speaker_label,
                "locator": span.locator,
            }
            for span in spans
        ],
    }


async def _inspect_claim_history(
    session, args: InspectClaimHistoryArgs, *, user_id, area_id, **_
) -> dict:
    entity = await _resolve_entity(session, args.entity_name, args.entity_type, user_id)
    if args.entity_name and entity is None:
        return {"error": f"no current entity named {args.entity_name!r}"}
    statement = select(MemoryClaim).where(MemoryClaim.owner_user_id == user_id)
    if entity is not None:
        statement = statement.where(
            (MemoryClaim.subject_entity_id == entity.id)
            | (MemoryClaim.object_entity_id == entity.id)
        )
    if args.predicate:
        statement = statement.where(MemoryClaim.predicate == args.predicate)
    if args.known_at is not None:
        statement = statement.where(
            MemoryClaim.learned_at <= args.known_at,
            (MemoryClaim.invalidated_at.is_(None))
            | (MemoryClaim.invalidated_at > args.known_at),
        )
    if args.valid_at is not None:
        statement = statement.where(
            (MemoryClaim.valid_from.is_(None)) | (MemoryClaim.valid_from <= args.valid_at),
            (MemoryClaim.valid_until.is_(None)) | (MemoryClaim.valid_until > args.valid_at),
        )
    claims = (
        await session.execute(
            statement.order_by(col(MemoryClaim.learned_at).desc()).limit(args.limit)
        )
    ).scalars().all()
    if user_id is not None:
        claims = [
            claim
            for claim in claims
            if await target_visible(
                session,
                user_id=user_id,
                target_type="memory_claim",
                target_id=claim.id,
                area_id=area_id,
            )
        ]
    evidence_rows = (
        await session.execute(
            select(ClaimEvidence, EvidenceSpan)
            .outerjoin(EvidenceSpan, EvidenceSpan.id == ClaimEvidence.span_id)
            .where(ClaimEvidence.claim_id.in_([claim.id for claim in claims]))
        )
    ).all() if claims else []
    evidence_by_claim: dict[uuid.UUID, list[dict]] = {}
    for link, span in evidence_rows:
        evidence_by_claim.setdefault(link.claim_id, []).append(
            {
                "span_id": str(span.id) if span is not None else None,
                "quote": span.text[:1000] if span is not None else None,
                "role": link.role,
                "event_id": str(link.event_id) if link.event_id else None,
                "source_record_id": str(link.source_record_id) if link.source_record_id else None,
            }
        )
    return {
        "claims": [
            {
                "id": str(claim.id),
                "kind": claim.kind,
                "predicate": claim.predicate,
                "subject_entity_id": str(claim.subject_entity_id) if claim.subject_entity_id else None,
                "object_entity_id": str(claim.object_entity_id) if claim.object_entity_id else None,
                "value": claim.value,
                "polarity": claim.polarity,
                "modality": claim.modality,
                "valid_from": _iso(claim.valid_from),
                "valid_until": _iso(claim.valid_until),
                "learned_at": _iso(claim.learned_at),
                "status": claim.reconciliation_status,
                "canonical_target_type": claim.canonical_target_type,
                "canonical_target_id": (
                    str(claim.canonical_target_id) if claim.canonical_target_id else None
                ),
                "evidence": evidence_by_claim.get(claim.id, []),
            }
            for claim in claims
        ]
    }


async def _inspect_coverage(
    session, args: InspectCoverageArgs, *, user_id, area_id
) -> dict:
    if args.occurred_until <= args.occurred_from:
        return {"error": "occurred_until must be after occurred_from"}

    capture_ids = await scoped_target_ids(session, area_id=area_id, user_id=user_id, target_type="capture")
    event_ids = await scoped_target_ids(session, area_id=area_id, user_id=user_id, target_type="event")
    evidence_ids = await scoped_target_ids(
        session, area_id=area_id, user_id=user_id, target_type="evidence_document"
    )
    capture_rows = (
        await session.execute(
            select(Capture.kind, func.count(Capture.id))
            .where(
                Capture.user_id == user_id,
                Capture.id.in_(capture_ids) if area_id is not None else True,
                Capture.captured_at >= args.occurred_from,
                Capture.captured_at < args.occurred_until,
            )
            .group_by(Capture.kind)
        )
    ).all()
    event_rows = (
        await session.execute(
            select(Event.event_type, func.count(Event.id))
            .where(
                Event.owner_user_id == user_id,
                Event.id.in_(event_ids) if area_id is not None else True,
                Event.start_time >= args.occurred_from,
                Event.start_time < args.occurred_until,
                Event.is_superseded == False,
            )
            .group_by(Event.event_type)
        )
    ).all()
    evidence_count = await session.scalar(
        select(func.count(EvidenceDocument.id)).where(
            EvidenceDocument.owner_user_id == user_id,
            EvidenceDocument.id.in_(evidence_ids) if area_id is not None else True,
            EvidenceDocument.created_at >= args.occurred_from,
            EvidenceDocument.created_at < args.occurred_until,
            EvidenceDocument.is_superseded == False,
        )
    )
    return {
        "occurred_from": _iso(args.occurred_from),
        "occurred_until": _iso(args.occurred_until),
        "captures_by_kind": {kind: count for kind, count in capture_rows},
        "events_by_type": {event_type: count for event_type, count in event_rows},
        "evidence_documents_learned": int(evidence_count or 0),
        "has_any_data": bool(capture_rows or event_rows or evidence_count),
        "complete_coverage": False,
        "interpretation": (
            "These are visible observation counts, not continuous source coverage. "
            "Missing rows do not prove inactivity."
        ),
    }


async def _propose_action(session, args: ProposeActionArgs, *, user_id, area_id=None, **_kwargs) -> dict:
    from app.services.inbox import SUPPORTED_PROPOSED_ACTIONS

    action = dict(args.action or {})
    action_type = action.get("type")
    if action_type is not None and action_type not in SUPPORTED_PROPOSED_ACTIONS:
        supported = sorted(SUPPORTED_PROPOSED_ACTIONS)
        return {"error": f"unsupported proposed action type: {action_type!r}. Supported: {supported}"}
    if area_id is not None and action_type in {"create_commitment", "save_user_context"}:
        # Never allow a scoped caller to override its authorized Life Area.
        action["life_area_id"] = str(area_id)
    proposer = (args.proposed_by or "").strip()
    summary = (
        f"Suggested by {proposer}. Nothing changes until you confirm it."
        if proposer
        else "Suggested by LifeLog. Nothing changes until you confirm it."
    )
    payload: dict = {"action": action}
    if proposer:
        payload["proposed_by"] = proposer
    item = await upsert_review_item(
        session,
        user_id=user_id,
        kind="proposed_action",
        source_type="proposed_action",
        source_id=uuid.uuid4(),
        title=args.summary,
        summary=summary,
        payload=payload,
        consequential=args.consequential,
        confidence=0.9,
        priority="high" if args.consequential else "normal",
        life_area_id=area_id,
        choices=[
            {"id": "accept", "label": "Confirm"},
            {"id": "reject", "label": "Decline"},
            {"id": "dismiss", "label": "Ignore"},
        ],
    )
    return {
        "review_item_id": str(item.id),
        "status": item.status,
        "title": item.title,
        "action_type": action_type,
        "action": action,
        "proposed_by": proposer or None,
        "consequential": args.consequential,
        "explanation": "Staged for your confirmation. Nothing has changed until you confirm it.",
    }


async def _inspect_user_context(session, args: UserContextArgs, *, user_id, area_id) -> dict:
    from app.services.assistant_context import current_user_context

    records = await current_user_context(session, user_id, area_id=area_id, limit=100, kind=args.kind, key=args.key,
                                         enforce_policy=True)
    from app.services.context import disclosure_clause

    statement = select(MemoryClaim).where(
        MemoryClaim.owner_user_id == user_id, MemoryClaim.invalidated_at.is_(None),
        MemoryClaim.reconciliation_status.in_(["accepted", "corroborating"]),
        MemoryClaim.authority_class == "direct_user",
        MemoryClaim.predicate.in_(
            [f"reading.{kind}" for kind in ("background", "goal", "instruction", "preference", "decision")]
        ),
        disclosure_clause(user_id, "memory_claim", MemoryClaim.id, area_id),
    )
    if args.kind:
        statement = statement.where(MemoryClaim.predicate == f"reading.{args.kind}")
    # A declared-context key is an exact user-managed identity, never a fuzzy
    # keyword filter over observations.
    observations = [] if args.key else (await session.execute(statement.order_by(
        MemoryClaim.learned_at.desc()).limit(30))).scalars().all()
    return {"declarations": [{"id": str(record.id), "kind": record.kind, "key": record.key,
        "content": record.content[:2000], "content_truncated": len(record.content) > 2000,
        "revision": record.revision, "source_capture_id": str(record.source_capture_id),
        "declared_at": record.observed_at.isoformat(), "learned_at": record.created_at.isoformat()}
        for record in records],
        "observations": [{"claim_id": str(claim.id), "kind": claim.data.get("observation_kind"),
                          "statement": claim.data.get("statement"), "quote": claim.data.get("quote"),
                          "observed_at": claim.data.get("observed_at"), "polarity": claim.polarity,
                          "modality": claim.modality} for claim in observations if await target_visible(
                              session, user_id=user_id, target_type="memory_claim", target_id=claim.id,
                              area_id=area_id)],
        "interpretation": "Declarations are explicit profile records. Observations are grounded readings of "
                          "user statements. "
                          "Preserve temporal scope, negation and contradictions. Neither establishes external facts."}


async def _search_conversations(session, args: ConversationSearchArgs, *, user_id, area_id) -> dict:
    from app.models.assistant_context import Conversation, ConversationTurn

    query = args.query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    statement = select(ConversationTurn).join(Conversation).where(
        Conversation.owner_user_id == user_id,
        Conversation.memory_mode == "contribute",
        ConversationTurn.status == "completed",
        ConversationTurn.retracted_at.is_(None),
        ConversationTurn.content.ilike(f"%{query}%", escape="\\"),
    )
    if area_id is not None:
        statement = statement.where(Conversation.area_id == area_id)
    rows = (await session.execute(statement.order_by(ConversationTurn.created_at.desc()).limit(args.limit))).scalars()
    return {"turns": [{"conversation_id": str(row.conversation_id), "role": row.role,
        "content": row.content[:4000], "content_truncated": len(row.content) > 4000,
        "created_at": row.created_at.isoformat()} for row in rows],
        "interpretation": "Conversation continuity. Assistant text is not source evidence about the user's life."}


async def _current_workload(session, args: CurrentWorkArgs, *, user_id, area_id) -> dict:
    from app.services.workload import current_workload

    return await current_workload(session, owner_user_id=user_id, area_id=area_id,
                                  now=args.now, available_minutes=args.available_minutes)


_HANDLERS: dict[str, object] = {
    "investigate_information_gap": _investigate_information_gap,
    "inspect_situation": _inspect_situation,
    "search_memories": _search_memories,
    "traverse_graph": _traverse_graph,
    "calculate_duration": _calculate_duration,
    "aggregate_measurements": _aggregate_measurements,
    "list_deadlines": _list_deadlines,
    "inspect_commitment_progress": _inspect_commitment_progress,
    "find_scheduling_conflicts": _find_conflicts,
    "generate_plan": _generate_plan,
    "compare_time_periods": _compare_periods,
    "resolve_source_history": _resolve_source_history,
    "propose_action": _propose_action,
    "plan_query": _plan_query,
    "inspect_evidence": _inspect_evidence,
    "inspect_claim_history": _inspect_claim_history,
    "inspect_coverage": _inspect_coverage,
    "inspect_user_context": _inspect_user_context,
    "search_conversations": _search_conversations,
    "current_workload": _current_workload,
}

# Domain composition may add handlers; disabling a domain must restore exactly
# the base surface rather than leaving stale registrations behind.
BASE_HANDLERS = dict(_HANDLERS)


async def execute_tool(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    area_id: uuid.UUID | None,
    name: str,
    arguments: dict,
) -> dict:
    """Validate arguments and run one deterministic tool; never raises for tool errors."""
    from app.core import disclosure  # noqa: F401 -- registers the shared ORM read guard
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, user_id)
    handler = _HANDLERS.get(name)
    if handler is None:
        return {"error": f"unknown tool {name!r}"}
    args_model = TOOL_ARGS[name]
    try:
        args = args_model.model_validate(arguments or {})
    except ValidationError as exc:
        return {"error": f"invalid arguments: {exc.errors()}"}
    from app.core.utils.intervals import naive_utc

    args = args.model_copy(update={
        key: naive_utc(value) for key, value in args.__dict__.items() if isinstance(value, datetime)
    })
    prior_scope = session.info.get("assistant_disclosure")
    session.info["assistant_disclosure"] = (user_id, area_id)
    try:
        return await handler(session, args, user_id=user_id, area_id=area_id)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    finally:
        if prior_scope is None:
            session.info.pop("assistant_disclosure", None)
        else:
            session.info["assistant_disclosure"] = prior_scope
