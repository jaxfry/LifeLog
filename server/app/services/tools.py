"""Deterministic assistant tools owned by the LifeLog base.

Every tool executes base services against durable data; the LLM only selects
tools and arguments and explains the results. Calculations are never
approximated inside a prompt window.
"""

import json
import uuid
from datetime import UTC, date, datetime, time, timedelta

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
from app.services.context import disclosure_clause, scope_coverage, scoped_target_ids, target_visible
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
    # Owner-local calendar window (inclusive): the exact way to ask
    # "due today/tomorrow/this week" without timezone arithmetic.
    due_date_from: date | None = None
    due_date_until: date | None = None
    timezone: str = Field(default="UTC", min_length=1, max_length=100)
    limit: int = Field(default=20, ge=1, le=100)


class InspectCommitmentProgressArgs(BaseModel):
    commitment_title: str = Field(min_length=1, max_length=500)


class FindConflictsArgs(BaseModel):
    occurred_from: datetime
    occurred_until: datetime


class GeneratePlanArgs(BaseModel):
    horizon_days: int = Field(default=7, ge=1, le=90)
    # None = unknown: planner infers from evidence or proposes.
    daily_capacity_minutes: int | None = Field(default=None, ge=15, le=1440)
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
    grant_id: str | None = Field(default=None, max_length=64)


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


class ListStructuresArgs(BaseModel):
    state: str | None = Field(default=None, max_length=50)
    kind: str | None = Field(default=None, max_length=100)
    limit: int = Field(default=20, ge=1, le=100)


class StructureTimeArgs(BaseModel):
    # Resolve by id, exact-ish label, or kind (job_hours defaults kind to
    # employment). Ambiguity is returned, never guessed.
    structure_id: uuid.UUID | None = None
    label: str | None = Field(default=None, max_length=500)
    kind: str | None = Field(default=None, max_length=100)
    occurred_from: datetime
    occurred_until: datetime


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
    "list_structures": ListStructuresArgs,
    "structure_time": StructureTimeArgs,
    "job_hours": StructureTimeArgs,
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
    "list_deadlines": "Open commitments sorted by due date; optional instant window "
    "(due_from/due_until) or owner-local date window (due_date_from/due_date_until + timezone). "
    "Dateless open commitments are counted in dateless_count, never silently omitted.",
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
    "list_structures": (
        "List inferred life structures (job, school, clients, projects, routines, places) "
        "with state and evidence summary. Proposed means inferred, not confirmed."
    ),
    "structure_time": (
        "Deterministic time in one inferred structure over a window: certain + ambiguous "
        "seconds, coverage, and session breakdown. Never estimate hours yourself; call this."
    ),
    "job_hours": (
        "Deterministic job hours over a window (employment structure; certain + ambiguous, "
        "coverage, breakdown). Use for 'how many hours did I work' questions."
    ),
}


_TOOL_CATALOG: str | None = None
_TOOL_CATALOG_KEY: frozenset | None = None


def tool_catalog() -> str:
    """Compact JSON catalog of tool names, descriptions, and argument schemas."""
    # DX perf: catalog is static per handler set; regenerating every
    # tool schema per call was pure repeat cost. EG: key the cache
    # by the handler set -- composition (school on/off) mutates
    # _HANDLERS, and a process-static cache leaked disabled-domain
    # tools into the catalog.
    global _TOOL_CATALOG, _TOOL_CATALOG_KEY
    key = frozenset(_HANDLERS)
    if _TOOL_CATALOG is not None and key == _TOOL_CATALOG_KEY:
        return _TOOL_CATALOG
    catalog = {}
    for name, args_model in TOOL_ARGS.items():
        if name not in _HANDLERS:
            continue
        schema = args_model.model_json_schema()
        catalog[name] = {
            "description": TOOL_DESCRIPTIONS[name],
            "parameters": {"properties": schema.get("properties", {}), "required": schema.get("required", [])},
        }
    _TOOL_CATALOG = json.dumps(catalog)
    _TOOL_CATALOG_KEY = key
    return _TOOL_CATALOG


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


async def _search_memories(session, args: SearchMemoriesArgs, *, user_id, area_id,
                           whole_life: bool = False) -> dict:
    from app.services.brief_quality import load_suppression_patterns, matches_suppression

    patterns = await load_suppression_patterns(session, user_id)
    retrieval_stats: dict = {}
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
        stats=retrieval_stats,
        # Whole life (owner / scope_all_areas grant) includes records
        # scoped to any selected Life Area; area scope stays scoped.
        include_selected_areas=whole_life and area_id is None,
    )
    import re as _re

    terms = {t for t in _re.findall(r"[\w'-]+", args.query.casefold()) if len(t) >= 3}

    def citation_line(content: str) -> str:
        lines = [line.strip() for line in (content or "").splitlines() if line.strip()]
        if not lines:
            return ""
        best = max(lines, key=lambda line: len(terms & set(_re.findall(r"[\w'-]+", line.casefold()))))
        return best[:300]

    # AS: sealed/unknown subject partitions are out of recall evidence
    # on every ask surface (voice already required this; chat search did
    # not). Filtered hits are indistinguishable from absent ones, so
    # abstention wording cannot become an oracle for sealed content.
    from app.services.recall_gate import partition_visible

    hits = [
        hit for hit in hits
        if await partition_visible(session, user_id, hit.source_type, hit.source_id)
    ]
    hits = [
        hit for hit in hits
        # Lemons guard: "stop mentioning X" binds agent recall too. The
        # memory is untouched; deleting the suppression restores it.
        if not (
            matches_suppression(hit.title, patterns)
            or matches_suppression(hit.content, patterns)
        )
    ]
    # FE (R09 obj.3/4): per-hit provenance/confidence/trust labels plus
    # a retrieval block naming which halves actually ran, so absence
    # is never mistaken for proof. Batch lookups only for shown hits;
    # labels describe shown rows, never widen scope.
    from app.services.epistemics import (
        capture_label,
        claim_label,
        commitment_label,
        generic_label,
    )

    now = _now()
    labels: dict[tuple[str, str], dict] = {}
    by_type: dict[str, list[uuid.UUID]] = {}
    for hit in hits:
        by_type.setdefault(hit.source_type, []).append(hit.source_id)
    if by_type.get("capture"):
        rows = (await session.execute(select(
            Capture.id, Capture.actor_kind, Capture.context_hints,
            Capture.source_connection_id,
            Capture.attribution_confidence, Capture.captured_at,
        ).where(Capture.id.in_(by_type["capture"])))).all()
        for row in rows:
            labels[("capture", str(row.id))] = capture_label(
                actor_kind=row.actor_kind,
                context_hints=row.context_hints,
                source_connection_id=row.source_connection_id,
                attribution_confidence=row.attribution_confidence,
                captured_at=row.captured_at, now=now)
    if by_type.get("commitment"):
        rows = (await session.execute(select(
            Commitment.id, Commitment.status, Commitment.confidence,
            Commitment.data, Commitment.created_at,
        ).where(Commitment.id.in_(by_type["commitment"])))).all()
        for row in rows:
            labels[("commitment", str(row.id))] = commitment_label(
                status=row.status, confidence=row.confidence,
                data=row.data, created_at=row.created_at, now=now)
    claim_ids = by_type.get("memory_claim", []) + by_type.get(
        "memory_reading", [])
    if claim_ids:
        rows = (await session.execute(select(
            MemoryClaim.id, MemoryClaim.reconciliation_status,
            MemoryClaim.authority_class,
            MemoryClaim.conclusion_confidence,
            MemoryClaim.extraction_confidence, MemoryClaim.learned_at,
        ).where(MemoryClaim.id.in_(claim_ids)))).all()
        for row in rows:
            label = claim_label(
                reconciliation_status=row.reconciliation_status,
                authority_class=row.authority_class,
                conclusion_confidence=row.conclusion_confidence,
                extraction_confidence=row.extraction_confidence,
                learned_at=row.learned_at, now=now)
            labels[("memory_claim", str(row.id))] = label
            labels[("memory_reading", str(row.id))] = label
    semantic_ran = bool(retrieval_stats.get("semantic_ran"))
    return {
        "scope_coverage": scope_coverage(None if whole_life and area_id is None
                                         else [area_id] if area_id else []),
        "truncated": bool(retrieval_stats.get("candidates_truncated")),
        "candidates_considered": retrieval_stats.get("candidates_considered", 0),
        "retrieval": {
            "lexical_ran": True,
            "semantic_ran": semantic_ran,
            "semantic_skip_reason": retrieval_stats.get(
                "semantic_skip_reason"),
            "candidates_truncated": bool(
                retrieval_stats.get("candidates_truncated")),
            "empty_meaning": (
                "no matching records in scope"
                if semantic_ran else
                "no lexical match in scope; semantic search did not "
                "run, so paraphrases may exist unmatched -- reformulate "
                "with other words before concluding absence"),
        },
        "hits": [
            {
                "source_type": hit.source_type,
                "source_id": str(hit.source_id),
                "title": hit.title,
                "content": (hit.content or "")[:1500],
                "citation_line": citation_line(hit.content or ""),
                "occurred_at": _iso(hit.occurred_at),
                "score": round(hit.score, 4),
                **labels.get(
                    (hit.source_type, str(hit.source_id)),
                    generic_label(hit.source_type)),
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


async def _list_deadlines(session, args: ListDeadlinesArgs, *, user_id, area_id,
                          whole_life: bool = False) -> dict:
    """All matching open commitments, sorted, with date honesty intact.

    Deadline questions ("what's due today") must be exact, so this never
    ranks-and-cuts before filtering: every open commitment in scope is
    considered, visibility/suppression are enforced in bulk, the local
    date window is inclusive in the owner's timezone, and dateless or
    needs-review obligations are counted/flagged instead of vanishing.
    """
    from zoneinfo import ZoneInfo

    from app.services.brief_quality import load_suppression_patterns, matches_suppression
    from app.services.context import visible_targets

    try:
        owner_tz = ZoneInfo(args.timezone)
    except Exception:
        owner_tz = ZoneInfo("UTC")
    include_selected = whole_life and area_id is None
    statement = select(Commitment).where(
        Commitment.owner_user_id == user_id,
        Commitment.status.in_(["suggested", "planned", "in_progress"]),
        disclosure_clause(user_id, "commitment", Commitment.id, area_id,
                          include_selected_areas=include_selected),
    )
    if area_id is not None:
        scoped = await scoped_target_ids(
            session, area_id=area_id, user_id=user_id, target_type="commitment"
        )
        if not scoped:
            return {"deadlines": [], "truncated": False, "total_matching": 0,
                    "dateless_count": 0, "needs_review_count": 0,
                    "scope_coverage": scope_coverage([area_id])}
        statement = statement.where(Commitment.id.in_(list(scoped)))
    rows = list((await session.execute(statement)).scalars())
    visible = await visible_targets(
        session, user_id=user_id,
        targets=[("commitment", row.id) for row in rows],
        area_ids=[area_id] if area_id is not None else None,
        include_selected_areas=include_selected,
    )
    patterns = await load_suppression_patterns(session, user_id)
    # ET (c31): held/quarantined/not-mine rows never enter a
    # due-date answer -- this tool had no quarantine wall at all,
    # so recall named Robin's held obligation after not-mine.
    # Excluded rows are indistinguishable from absent ones (no
    # count, no title); held accounting lives on the brief's
    # count-only held_due signal and the attribution card.
    from app.services.shared_device import held_commitment_ids

    held_ids = await held_commitment_ids(session, user_id, rows)
    rows = [row for row in rows if row.id not in held_ids]

    def local_due(item: Commitment) -> date | None:
        data = item.data or {}
        if data.get("due_local_date") or data.get("due_date"):
            try:
                return date.fromisoformat(
                    str(data.get("due_local_date") or data["due_date"])[:10])
            except ValueError:
                return None
        if item.due_at is not None:
            try:
                tz = ZoneInfo(str(data.get("deadline_timezone") or args.timezone))
            except Exception:
                tz = owner_tz
            return item.due_at.replace(tzinfo=UTC).astimezone(tz).date()
        return None

    def sort_boundary(item: Commitment, due: date | None) -> datetime:
        if item.due_at is not None:
            return item.due_at
        if due is None:
            return datetime(9999, 12, 31)
        data = item.data or {}
        try:
            tz = ZoneInfo(str(data.get("deadline_timezone") or args.timezone))
        except Exception:
            tz = owner_tz
        return datetime.combine(due, time(), tz).astimezone(UTC).replace(tzinfo=None)

    windowed = bool(args.due_from or args.due_until or args.due_date_from or args.due_date_until)
    matched: list[tuple[datetime, str, str, Commitment, date | None]] = []
    dateless_count = 0
    for item in rows:
        if ("commitment", item.id) not in visible:
            continue
        if (matches_suppression(item.title, patterns)
                or matches_suppression(item.description, patterns)
                or matches_suppression(str((item.data or {}).get("original_due_phrase") or ""), patterns)):
            continue
        due = local_due(item)
        if due is None and item.due_at is None:
            dateless_count += 1
            if windowed:
                continue
        if args.due_date_from and (due is None or due < args.due_date_from):
            continue
        if args.due_date_until and (due is None or due > args.due_date_until):
            continue
        if args.due_from or args.due_until:
            if item.due_at is not None:
                if args.due_from and item.due_at < args.due_from:
                    continue
                if args.due_until and item.due_at > args.due_until:
                    continue
            elif due is not None:
                # Date-only: the local day [start, end) must intersect the window.
                start = sort_boundary(item, due)
                end = start + timedelta(days=1)
                if args.due_from and end <= args.due_from:
                    continue
                if args.due_until and start > args.due_until:
                    continue
        matched.append((sort_boundary(item, due), item.title.casefold(), str(item.id), item, due))
    matched.sort(key=lambda entry: (entry[0], entry[1], entry[2]))

    def needs_review(item: Commitment) -> bool:
        data = item.data or {}
        return bool(
            data.get("date_needs_review") or data.get("requires_review")
            or str(data.get("date_status") or "") in {"ambiguous", "conflict", "past"}
        )

    from app.services.epistemics import commitment_label

    deadlines = []
    for _boundary, _title, _id, item, due in matched[:args.limit]:
        data = item.data or {}
        capture_ids = data.get("capture_ids") or []
        deadlines.append({
            "id": str(item.id),
            "title": item.title,
            "status": item.status,
            # FE: suggested rows are inferred, not owner-confirmed;
            # the label lets an agent hedge instead of asserting.
            **commitment_label(
                status=item.status, confidence=item.confidence,
                data=data, created_at=item.created_at, now=_now()),
            "due_at": _iso(item.due_at),
            "due_date": due.isoformat() if due else None,
            "deadline_timezone": data.get("deadline_timezone"),
            "description": item.description,
            "source_ref": str(capture_ids[0]) if capture_ids else str(item.id),
            "date_status": data.get("date_status"),
            "date_flags": data.get("date_flags") or [],
            "date_needs_review": needs_review(item),
            "original_due_phrase": data.get("original_due_phrase"),
        })
    return {
        "scope_coverage": scope_coverage(
            None if include_selected else [area_id] if area_id else []),
        "deadlines": deadlines,
        "truncated": len(matched) > len(deadlines),
        "total_matching": len(matched),
        "dateless_count": dateless_count,
        "needs_review_count": sum(1 for *_rest, item, _due in matched if needs_review(item)),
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
            .limit(20)
        )
    ).scalars().all()
    # ET: a held row matching the title query is indistinguishable
    # from absent; an own twin behind it still answers.
    from app.services.shared_device import held_commitment_ids

    held_ids = await held_commitment_ids(session, user_id, commitment)
    commitment = next(
        (row for row in commitment if row.id not in held_ids), None)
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
        planner_output = (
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
        ).scalars().one().output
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
            "infeasible": planner_output.get("infeasible", []),
            # Unknown capacity stays unknown: this says whether the
            # scheduling capacity was stated, inferred, or proposed.
            "daily_capacity": planner_output.get("daily_capacity"),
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
    session, args: InspectEvidenceArgs, *, user_id, area_id, whole_life: bool = False, **_
) -> dict:
    include_selected = whole_life and area_id is None
    from app.models.intelligence import MemorySummary

    derived_claim_ids = []
    derived = await session.get(MemoryClaim, args.source_id)
    summary = await session.get(MemorySummary, args.source_id) if derived is None else None
    if derived is not None:
        if (derived.owner_user_id != user_id or derived.invalidated_at
                or derived.reconciliation_status in {"rejected", "superseded"}
                or not await target_visible(session, user_id=user_id, target_type="memory_claim",
                                            target_id=derived.id, area_id=area_id,
                                            include_selected_areas=include_selected)):
            return {"error": "Claim unavailable in this scope."}
        derived_claim_ids.append(derived.id)
    elif summary is not None:
        if (summary.owner_user_id != user_id or summary.invalidated_at or summary.is_superseded
                or not await target_visible(session, user_id=user_id, target_type="memory_summary",
                                            target_id=summary.id, area_id=area_id,
                                            include_selected_areas=include_selected)):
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
        from app.services.context import visible_targets

        visible_spans = await visible_targets(
            session, user_id=user_id,
            targets=[("evidence_span", span.id) for span in spans],
            area_ids=[area_id] if area_id is not None else None,
            include_selected_areas=include_selected,
        )
        spans = [span for span in spans if ("evidence_span", span.id) in visible_spans]
        visible_document_ids = {span.document_id for span in spans}
        documents = [document for document in documents if document.id in visible_document_ids]
        if not spans:
            return {"error": "No evidence is visible in the active Life Area."}
    return {
        "scope_coverage": scope_coverage(
            None if include_selected else [area_id] if area_id else []),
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
        from app.services.context import visible_targets

        visible_claims = await visible_targets(
            session, user_id=user_id,
            targets=[("memory_claim", claim.id) for claim in claims],
            area_ids=[area_id] if area_id is not None else None,
        )
        claims = [claim for claim in claims if ("memory_claim", claim.id) in visible_claims]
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


# Actions that destroy/move work or write standing instructions are
# always consequential, whatever the proposer claims.
_ALWAYS_CONSEQUENTIAL = frozenset({
    "cancel_commitment", "reschedule_commitment", "save_user_context",
})


async def _render_proposed_action(
    session, action: dict, *, user_id,
) -> tuple[str, str, bool]:
    """Server-rendered confirmation text bound to the validated action.

    The proposer's ``summary`` is untrusted (a prompt-injected agent can
    label a cancellation "add homework reminder"), so the Inbox title
    and summary are generated here from the action itself — type,
    resolved target title, and new values. The proposer's wording is
    kept in the payload, clearly labelled as their claim.
    """
    action_type = str(action.get("type") or "")
    consequential = action_type in _ALWAYS_CONSEQUENTIAL

    async def target_title() -> str:
        commitment_id = action.get("commitment_id")
        if commitment_id:
            try:
                record = await session.get(Commitment, uuid.UUID(str(commitment_id)))
            except (ValueError, TypeError):
                record = None
            if record is not None and record.owner_user_id == user_id:
                return record.title
            return f"commitment {commitment_id}"
        return str(action.get("commitment_title") or "an unnamed commitment")

    def when(*keys: str) -> str:
        for key in keys:
            if action.get(key):
                return f" ({key.replace('_', ' ')}: {action[key]})"
        return ""

    if action_type == "create_commitment":
        title = f"Create commitment: {str(action.get('title') or 'Untitled').strip()}"
        detail = title + when("due_at", "due_date")
    elif action_type == "create_schoolwork":
        title = f"Create schoolwork: {str(action.get('title') or 'Untitled').strip()}"
        detail = title + when("due_at", "due_date")
    elif action_type == "set_reminder":
        title = f"Set reminder for: {await target_title()}"
        detail = title + when(
            "reminder_phrase", "reminder_at", "reminder_lead_days",
            "reminder_lead_minutes", "reminder_local_hour")
    elif action_type == "reschedule_commitment":
        title = f"Reschedule commitment: {await target_title()}"
        detail = title + when("new_due_at", "new_due_date")
    elif action_type == "cancel_commitment":
        title = f"Cancel commitment: {await target_title()}"
        detail = title + " — this removes it from your open work."
    elif action_type == "save_user_context":
        kind = str(action.get("kind") or "preference").strip()
        key = str(action.get("key") or "").strip()
        content = str(action.get("content") or "").strip()
        title = f"Save {kind} declaration" + (f" ({key})" if key else "")
        detail = f"{title}: {content[:500]}"
    else:
        title = f"Proposed action: {action_type or 'unknown'}"
        detail = title
    return title[:500], detail[:2000], consequential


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
    # Confirmation is bound to the action, not the proposer's summary.
    title, detail, forced_consequential = await _render_proposed_action(
        session, action, user_id=user_id)
    consequential = bool(args.consequential or forced_consequential)
    summary = (
        f"{detail} Suggested by {proposer}. Nothing changes until you confirm it."
        if proposer
        else f"{detail} Suggested by LifeLog. Nothing changes until you confirm it."
    )
    payload: dict = {
        "action": action,
        # Untrusted proposer wording, retained for audit only; the
        # confirmation title/summary above are server-rendered.
        "proposer_summary": args.summary,
        "confirmation": {
            "action_type": action_type,
            "title": title,
            "detail": detail,
            "consequential": consequential,
            "server_rendered": True,
        },
    }
    if proposer:
        payload["proposed_by"] = proposer
    if args.grant_id:
        # Provenance the owner can audit; revocation invalidates by id.
        payload["grant_id"] = args.grant_id
        payload["grant_name"] = proposer or None
    item = await upsert_review_item(
        session,
        user_id=user_id,
        kind="proposed_action",
        source_type="proposed_action",
        source_id=uuid.uuid4(),
        title=title,
        summary=summary,
        payload=payload,
        consequential=consequential,
        confidence=0.9,
        priority="high" if consequential else "normal",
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
        "confirmation_detail": detail,
        "action_type": action_type,
        "action": action,
        "proposed_by": proposer or None,
        "consequential": consequential,
        "explanation": "Staged for your confirmation. Nothing has changed until you confirm it.",
    }

async def _inspect_user_context(session, args: UserContextArgs, *, user_id, area_id) -> dict:
    from app.services.assistant_context import current_user_context

    records = await current_user_context(session, user_id, area_id=area_id, limit=100, kind=args.kind, key=args.key,
                                         enforce_policy=True)
    from app.services.brief_quality import load_suppression_patterns, matches_suppression

    _patterns = await load_suppression_patterns(session, user_id)
    records = [r for r in records if not (
        matches_suppression(r.content, _patterns) or matches_suppression(r.key, _patterns))]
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
    from app.services.context import visible_targets

    visible_observations = await visible_targets(
        session, user_id=user_id,
        targets=[("memory_claim", claim.id) for claim in observations],
        area_ids=[area_id] if area_id is not None else None,
    )
    from app.services.epistemics import claim_label, declaration_label

    return {"declarations": [{"id": str(record.id), "kind": record.kind, "key": record.key,
        "content": record.content[:2000], "content_truncated": len(record.content) > 2000,
        "revision": record.revision, "source_capture_id": str(record.source_capture_id),
        "declared_at": record.observed_at.isoformat(), "learned_at": record.created_at.isoformat(),
        **declaration_label(observed_at=record.observed_at, now=_now())}
        for record in records],
        "observations": [{"claim_id": str(claim.id), "kind": claim.data.get("observation_kind"),
                          "statement": claim.data.get("statement"), "quote": claim.data.get("quote"),
                          "observed_at": claim.data.get("observed_at"), "polarity": claim.polarity,
                          "modality": claim.modality,
                          **claim_label(
                              reconciliation_status=claim.reconciliation_status,
                              authority_class=claim.authority_class,
                              conclusion_confidence=claim.conclusion_confidence,
                              extraction_confidence=claim.extraction_confidence,
                              learned_at=claim.learned_at, now=_now())}
                         for claim in observations
                         if ("memory_claim", claim.id) in visible_observations
                         and not (matches_suppression(str(claim.data.get("statement") or ""), _patterns)
                                  or matches_suppression(str(claim.data.get("quote") or ""), _patterns))],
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


_STRUCTURE_TIME_STATES = ("ratified", "proposed", "candidate", "dormant", "ended")


async def _visible_structures(session, *, user_id, area_id, whole_life=False):
    """Owner structures visible in this scope; area scope fails closed."""
    from app.models.inference import InferredStructure

    statement = select(InferredStructure).where(
        InferredStructure.owner_user_id == user_id,
        col(InferredStructure.state).in_(_STRUCTURE_TIME_STATES),
    )
    if area_id is not None:
        statement = statement.where(InferredStructure.life_area_id == area_id)
    elif not whole_life:
        # No area and not whole-life: only structures ratified into an
        # area are in scope; unscoped inferred structure stays owner-only.
        statement = statement.where(
            col(InferredStructure.life_area_id).is_not(None))
    structures = list((await session.execute(statement)).scalars().all())
    # H walls: scoped (non-whole-life) reads see ratified, non-sensitive,
    # explicitly-ratified structure only; whole-life owner reads may see
    # proposed hedged, but sensitive categories need consent.
    from app.services.amendments import sensitive_category_for, sensitive_consent

    consent = await sensitive_consent(session, user_id)
    # Integration-38 (GP x GK): GP widened this read path into
    # chat recall evidence + inspect_life_structures, so the GK
    # held-pile facet wall applies here too -- a pre-wall ratified
    # pile facet (or one ratified while claimed, then undone) must
    # not egress named to the model before GK's demote sweep runs.
    # Same predicate as mint/accept/decide; strong own evidence
    # exempts the owner's facet, claiming the pile lifts it.
    from app.services.shared_device import held_pile_facet_wall

    visible = []
    for structure in structures:
        pattern = structure.pattern or {}
        if await held_pile_facet_wall(
                session, user_id, [structure.label],
                pattern=pattern):
            continue
        # Label fallback (RT-05/06): renamed-into-sensitive structures
        # carry no pattern flag but are still sensitive-tier.
        category = pattern.get("sensitive_category") or sensitive_category_for(
            structure.kind, structure.label)
        if category and not consent.get(str(category)):
            continue
        if not whole_life and (
            structure.state != "ratified"
            or category
            or pattern.get("auto_ratified")
        ):
            continue
        visible.append(structure)
    return visible


def _structure_summary(structure) -> dict:
    from app.services.inference import serialize_structure

    serialized = serialize_structure(structure)
    return {
        "structure_id": serialized["id"],
        "kind": serialized["kind"],
        "label": serialized["label"],
        "state": serialized["state"],
        "descriptive": serialized["descriptive"],
        "evidence_summary": serialized["evidence_summary"],
        "evidence_day_count": serialized["evidence_day_count"],
        "last_evidence_at": serialized["last_evidence_at"],
    }


async def _list_structures(session, args: ListStructuresArgs, *, user_id, area_id,
                           whole_life=False) -> dict:
    structures = await _visible_structures(
        session, user_id=user_id, area_id=area_id, whole_life=whole_life)
    if args.state:
        structures = [s for s in structures if s.state == args.state]
    if args.kind:
        structures = [s for s in structures if s.kind == args.kind]
    structures.sort(key=lambda s: (
        s.state != "ratified", -s.existence_confidence, s.created_at))
    return {
        "structures": [_structure_summary(s) for s in structures[:args.limit]],
        "total": len(structures),
        "note": "state=proposed/candidate is inferred, not confirmed by the owner",
    }


async def ratified_structure_evidence(
    session, *, user_id, area_id, whole_life: bool, question: str,
    limit: int = 4,
) -> list[dict]:
    """GP: ratified life structure as recall evidence for chat.

    Ratified structures were invisible to the recall path: search
    indexes captures/claims/entities but never inferred_structure,
    starting evidence is captures only, and the chat agent had no
    list_structures tool -- so "what is my current project
    involving coding?" could only be answered if a capture happened
    to state the label, however firmly the owner had ratified the
    structure (c37 facet 0/4 every cell, incl. adapter cells with
    brief 1.0). Only ratified structures enter gate evidence:
    proposed/candidate inference is not a confirmed fact and must
    not pass the gate as one (the model may still inspect it via
    list_structures, hedged). Visibility is _visible_structures'
    wall unchanged (sensitive consent; area scope ratified-only),
    so held/other-actor structure cannot leak through here.
    Matching is cue-term overlap with label/kind/descriptive; a
    structure with no overlap is not evidence for this question.
    """
    from app.services.recall_gate import anchor_terms, salient_terms
    from app.services.textnorm import tokens as text_tokens

    anchors = set(anchor_terms(question))

    # Cue terms only: answer-kind meta (current/role/project/name)
    # matches every structure of that kind and would pull unrelated
    # ratified structure into an unanswerable question's evidence.
    terms = set(salient_terms(question)) - {
        "current", "role", "project", "name"}
    if not terms:
        return []
    structures = await _visible_structures(
        session, user_id=user_id, area_id=area_id, whole_life=whole_life)
    evidence: list[dict] = []
    for structure in structures:
        if structure.state != "ratified":
            continue
        summary = _structure_summary(structure)
        text = " ".join(str(summary.get(key) or "") for key in
                        ("kind", "label", "descriptive",
                         "evidence_summary"))
        if not terms.intersection(text_tokens(text)):
            continue
        # A named-person question must not pull in a same-first-name
        # structure ("Ms. Maya Okafor" vs ratified "Maya Chen"):
        # every anchor must be in the label itself.
        if anchors and not anchors.issubset(
                set(text_tokens(structure.label))):
            continue
        evidence.append({
            "source_type": "inferred_structure",
            "source_id": str(structure.id),
            "title": structure.label,
            "content": (
                f"Ratified {structure.kind}: {structure.label}. "
                f"{summary.get('descriptive') or ''} "
                f"{summary.get('evidence_summary') or ''}").strip(),
            "occurred_at": summary.get("last_evidence_at"),
        })
        if len(evidence) >= limit:
            break
    return evidence


async def _structure_time_tool(session, args: StructureTimeArgs, *, user_id,
                               area_id, whole_life=False,
                               default_kind: str | None = None) -> dict:
    from app.services.inference_calc import structure_time

    if args.occurred_until <= args.occurred_from:
        return {"error": "occurred_until must be after occurred_from"}
    structures = await _visible_structures(
        session, user_id=user_id, area_id=area_id, whole_life=whole_life)
    if args.structure_id is not None:
        matches = [s for s in structures if s.id == args.structure_id]
    else:
        matches = structures
        kind = args.kind or default_kind
        if kind:
            matches = [s for s in matches if s.kind == kind]
        if args.label:
            needle = args.label.casefold().strip()
            exact = [s for s in matches if s.label.casefold() == needle]
            matches = exact or [
                s for s in matches if needle in s.label.casefold()]
        # A ratified structure beats an unratified guess of the same kind;
        # two ratified (or two unratified) matches are ambiguity, returned.
        ratified = [s for s in matches if s.state == "ratified"]
        if ratified:
            matches = ratified
    if not matches:
        return {
            "error": "no matching structure",
            "kind": args.kind or default_kind,
            "label": args.label,
            "note": "structure is inferred from data; none matched in scope",
        }
    if len(matches) > 1:
        return {
            "ambiguous": True,
            "candidates": [_structure_summary(s) for s in matches],
            "note": "more than one structure matches; ask which, do not guess",
        }
    structure = matches[0]
    result = await structure_time(
        session, owner_user_id=user_id, structure_id=structure.id,
        start=args.occurred_from, end=args.occurred_until,
    )
    if result is None:
        return {"error": "structure not found in scope"}
    result["descriptive"] = _structure_summary(structure)["descriptive"]
    result["hedge"] = (
        None if structure.state == "ratified"
        else f"inferred {structure.kind}, not yet confirmed by the owner")
    return result


async def _job_hours(session, args: StructureTimeArgs, *, user_id, area_id,
                     whole_life=False) -> dict:
    return await _structure_time_tool(
        session, args, user_id=user_id, area_id=area_id,
        whole_life=whole_life, default_kind="employment")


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
    "list_structures": _list_structures,
    "structure_time": _structure_time_tool,
    "job_hours": _job_hours,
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
    whole_life: bool = False,
) -> dict:
    """Validate arguments and run one deterministic tool; never raises for tool errors.

    ``whole_life`` marks an owner surface or ``scope_all_areas`` grant:
    with no single ``area_id`` it covers global plus selected-area
    records (private/excluded still hidden). Callers with a narrower
    scope (area grant, reader batch) must leave it False.
    """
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
    session.info["assistant_disclosure"] = (
        user_id, area_id, bool(whole_life and area_id is None))
    try:
        import inspect as _inspect

        params = _inspect.signature(handler).parameters
        extra = {"whole_life": whole_life} if (
            "whole_life" in params
            or any(p.kind is _inspect.Parameter.VAR_KEYWORD for p in params.values())
        ) else {}
        return await handler(session, args, user_id=user_id, area_id=area_id, **extra)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    finally:
        if prior_scope is None:
            session.info.pop("assistant_disclosure", None)
        else:
            session.info["assistant_disclosure"] = prior_scope
