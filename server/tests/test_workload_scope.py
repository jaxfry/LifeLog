from datetime import date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.files import PlanBlock
from app.models.planning import PlanningProfile
from app.services.context import set_policy
from app.services.school import create_academic_work, create_course_section, create_term
from app.services.tools import execute_tool


@pytest.mark.integration
async def test_school_tools_and_simulated_plan_respect_scope_and_current_block_preference(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 9, 3, 15)
    monkeypatch.setattr("app.services.tools._now", lambda: now)
    owner_id = mock_user.id
    term = await create_term(session, owner_user_id=owner_id, name="Current term",
                             starts_on=date(2026, 9, 1), ends_on=date(2027, 6, 30), timezone="UTC")
    area_id = term.life_area_id
    course = await create_course_section(session, owner_user_id=owner_id, term_id=term.id,
                                         display_name="English 12")
    for title in ("Public reading", "Private school item"):
        _, commitment = await create_academic_work(
            session, owner_user_id=owner_id, course_section_id=course.id, title=title,
            due_at=now + timedelta(days=2), estimate_min_minutes=30,
        )
        if title.startswith("Private"):
            await set_policy(session, owner_id, "commitment", commitment.id, visibility="private")
    session.add(PlanningProfile(owner_user_id=owner_id, timezone="UTC", preferred_block_minutes=[15], buffer_days=0))
    await session.commit()
    for name, arguments in (
        ("school_today", {"now": now.isoformat()}),
        ("inspect_schoolwork", {}),
        ("calculate_school_workload", {}),
        ("simulate_school_plan", {"horizon_days": 3}),
    ):
        result = await execute_tool(session, user_id=owner_id, area_id=area_id, name=name, arguments=arguments)
        assert "error" not in result, result
        assert "Private school item" not in str(result)
        assert "Public reading" in str(result)
        if name == "simulate_school_plan":
            assert len(result["blocks"]) == 2
            assert all(datetime.fromisoformat(block["end_at"]) - datetime.fromisoformat(block["start_at"])
                       == timedelta(minutes=15) for block in result["blocks"])
    assert not (await session.execute(select(PlanBlock))).scalars().all()


@pytest.mark.integration
async def test_workload_prioritizes_a_startable_task_not_only_the_nearest_deadline(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.models.files import Commitment
    from app.services.workload import current_workload

    now = datetime(2026, 9, 3, 15)
    urgent = Commitment(
        owner_user_id=mock_user.id,
        title="Large assignment due first",
        status="planned",
        due_at=now + timedelta(days=2),
        data={"estimate_minutes": 120},
    )
    startable = Commitment(
        owner_user_id=mock_user.id,
        title="Smaller assignment already started",
        status="in_progress",
        due_at=now + timedelta(days=3),
        data={"estimate_minutes": 10},
    )
    session.add_all([urgent, startable])
    await session.commit()

    workload = await current_workload(
        session,
        owner_user_id=mock_user.id,
        now=now,
        available_minutes=15,
    )
    assert workload["next_action"]["commitment_id"] == str(startable.id)
    assert "Fits the available window" in workload["next_action"]["reason"]
    by_id = {item["id"]: item for item in workload["items"]}
    assert by_id[str(startable.id)]["remaining_minutes"] == 10
    assert by_id[str(urgent.id)]["remaining_minutes"] == 120
    assert by_id[str(startable.id)]["priority_score"] > by_id[str(urgent.id)]["priority_score"]


@pytest.mark.integration
async def test_workload_counts_pending_and_missed_reminders(
    session: AsyncSession, mock_user: User,
) -> None:
    """Dashboard honesty: pending total, missed-reminder count, decision kind."""
    import uuid

    from app.models.context import ReviewItem
    from app.services.workload import current_workload

    session.add_all([
        ReviewItem(
            user_id=mock_user.id, kind="missed_reminder",
            source_type="missed_reminder", source_id=uuid.uuid4(),
            title="Missed reminder: Math quiz", status="pending",
            consequential=True, priority="high",
            choices=[{"id": "accept", "label": "Got it"}],
        ),
        ReviewItem(
            user_id=mock_user.id, kind="capture_processing_failure",
            source_type="capture_failure", source_id=uuid.uuid4(),
            title="Couldn't read this photo", status="pending",
            consequential=True, priority="high",
            choices=[{"id": "retry", "label": "Retry reading it"}],
        ),
        ReviewItem(
            user_id=mock_user.id, kind="missed_reminder",
            source_type="missed_reminder", source_id=uuid.uuid4(),
            title="Missed reminder: already decided", status="accepted",
        ),
    ])
    await session.commit()

    workload = await current_workload(session, owner_user_id=mock_user.id)
    assert workload["pending_decisions"] == 2
    assert workload["missed_reminders"] == 1
    assert {decision["kind"] for decision in workload["decisions"]} == {
        "missed_reminder", "capture_processing_failure",
    }
