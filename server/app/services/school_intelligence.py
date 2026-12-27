"""School tools registered only by the enabled domain's composition."""
import uuid
from datetime import datetime
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.tools import ToolDefinition

from app.core.config import settings
from app.services.intelligence import (
    IntelligenceDeps,
    _run_fact_tool,
    _run_read_tool,
)

DOMAIN = "school"


async def get_school_today(
    ctx: RunContext[IntelligenceDeps],
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read the exact School dashboard: next class, open work, and overdue state."""
    return await _run_read_tool(ctx, "school_today", {"now": now})


async def inspect_course_evidence(
    ctx: RunContext[IntelligenceDeps],
    course_name: str,
    query: str | None = None,
    limit: int = 12,
) -> dict[str, Any]:
    """Read exact cited class/document spans before explaining or creating study material."""
    return await _run_fact_tool(
        ctx,
        "inspect_course_evidence",
        {"course_name": course_name, "query": query, "limit": limit},
    )


async def inspect_schoolwork(
    ctx: RunContext[IntelligenceDeps],
    course_name: str | None = None,
    include_completed: bool = False,
    limit: int = 30,
) -> dict[str, Any]:
    """Read assignments, full instructions, deadlines and exact commitment state.

    course_name filters COURSE names, never assignment titles. If the course is
    unknown, omit it or call list_school_courses first. If a filtered result is
    empty, retry without the filter before asserting that an assignment is absent.
    Display due_at_local with its timezone; due_at is the UTC instant.
    """
    return await _run_read_tool(
        ctx,
        "inspect_schoolwork",
        {
            "course_name": course_name,
            "include_completed": include_completed,
            "limit": limit,
            "timezone": ctx.deps.timezone,
        },
    )


async def inspect_course_mastery(
    ctx: RunContext[IntelligenceDeps],
    course_name: str,
    limit: int = 30,
) -> dict[str, Any]:
    """Read evidence-backed learning objectives and mastery coverage, preserving unknowns."""
    return await _run_fact_tool(
        ctx,
        "inspect_mastery",
        {"course_name": course_name, "limit": limit},
    )


async def list_school_courses(
    ctx: RunContext[IntelligenceDeps],
    include_inactive: bool = False,
) -> dict[str, Any]:
    """List the user's exact current School course sections."""
    return await _run_read_tool(ctx, "list_courses", {"include_inactive": include_inactive})


async def inspect_class_meeting(
    ctx: RunContext[IntelligenceDeps],
    meeting_id: uuid.UUID,
) -> dict[str, Any]:
    """Inspect a class and its timestamped/page-addressable evidence."""
    return await _run_fact_tool(ctx, "inspect_class_meeting", {"meeting_id": meeting_id})


async def calculate_school_workload(
    ctx: RunContext[IntelligenceDeps],
    due_until: datetime | None = None,
) -> dict[str, Any]:
    """Calculate exact remaining known effort, preserving unknown estimates."""
    return await _run_read_tool(ctx, "calculate_school_workload", {"due_until": due_until})


async def simulate_school_plan(
    ctx: RunContext[IntelligenceDeps],
    horizon_days: int = 7,
    daily_capacity_minutes: int | None = None,
    block_minutes: int | None = None,
) -> dict[str, Any]:
    """Simulate a deterministic plan without changing saved planning state."""
    return await _run_read_tool(
        ctx,
        "simulate_school_plan",
        {
            "horizon_days": horizon_days,
            "daily_capacity_minutes": daily_capacity_minutes,
            "block_minutes": block_minutes,
        },
    )


async def inspect_school_progress_candidates(
    ctx: RunContext[IntelligenceDeps],
    commitment_title: str | None = None,
    limit: int = 30,
) -> dict[str, Any]:
    """Inspect unconfirmed passive progress without treating it as completed work."""
    return await _run_fact_tool(
        ctx,
        "inspect_progress_candidates",
        {"commitment_title": commitment_title, "limit": limit},
    )


async def prepare_grounded_practice(
    ctx: RunContext[IntelligenceDeps],
    course_name: str,
    topic: str,
    question_count: int = 5,
) -> dict[str, Any]:
    """Load exact course evidence required to create cited practice questions."""
    return await _run_fact_tool(
        ctx,
        "generate_grounded_practice",
        {
            "course_name": course_name,
            "topic": topic,
            "question_count": question_count,
        },
    )



_registered = False


async def _prepare_school_tool(
    ctx: RunContext[IntelligenceDeps], tool: ToolDefinition,
) -> ToolDefinition | None:
    """Offer school tools only to owners whose school is active.

    Force-on keeps legacy behaviour; hard-off and auto-off (non-school
    life) never see them.
    """
    if settings.SCHOOL_ENABLED is False:
        return None
    if settings.SCHOOL_ENABLED is True:
        return tool
    deps = getattr(ctx, "deps", None)
    if deps is None:
        return None
    # prepare runs once per tool per run: cache the verdict on deps, and
    # fail closed -- a status lookup must never crash the assistant.
    cached = getattr(deps, "_school_visible", None)
    if cached is None:
        try:
            from app.services.school_activation import school_visible

            cached = await school_visible(deps.session, deps.user_id)
        except Exception:
            cached = False
        try:
            deps._school_visible = cached
        except Exception:
            pass
    return tool if cached else None


def register_tools(agent: Agent) -> None:
    global _registered
    if _registered:
        return
    _registered = True
    for tool in (
        get_school_today,
        inspect_course_evidence,
        inspect_schoolwork,
        inspect_course_mastery,
        list_school_courses,
        inspect_class_meeting,
        calculate_school_workload,
        simulate_school_plan,
        inspect_school_progress_candidates,
        prepare_grounded_practice,
    ):
        agent.tool(tool, prepare=_prepare_school_tool, metadata={"domain": DOMAIN})
