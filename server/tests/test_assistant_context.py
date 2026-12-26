from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn, UserContext
from app.models.auth import User
from app.models.context import LifeArea
from app.models.files import Commitment, PlanBlock
from app.models.planning import PlanningProfile
from app.services.assistant_context import begin_turn, declare_user_context, finish_turn, retire_user_context
from app.services.intelligence import IntelligenceResult
from app.services.tools import execute_tool
from app.services.workload import current_workload
from tests.reader_fixtures import observation, read_batch


@pytest.fixture(autouse=True)
def freeze_intake_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.intake._utcnow", lambda: datetime(2026, 10, 11))


@pytest.mark.integration
async def test_conversations_survive_restart_and_retry_without_duplicate_model_calls(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    result = IntelligenceResult(response="A remembered discussion", citations=[], tools_used=[], usage={"requests": 1})
    assistant = AsyncMock(return_value=result)
    with patch("app.api.ai_chat.run_interactive_assistant", assistant):
        first = await async_client.post("/api/v1/ai/chat", json={"message": "Discuss LifeLog", "request_id": "one"})
        assert first.status_code == 200, first.text
        conversation_id = first.json()["conversation_id"]
        replay_first = await async_client.post(
            "/api/v1/ai/chat", json={"message": "Discuss LifeLog", "request_id": "one"},
        )
        assert replay_first.status_code == 200, replay_first.text
        assert replay_first.json()["conversation_id"] == conversation_id
        assert assistant.await_count == 1
        request = {"message": "Continue that discussion", "conversation_id": conversation_id, "request_id": "two"}
        second = await async_client.post("/api/v1/ai/chat", json=request)
        assert second.status_code == 200, second.text
        assert assistant.await_args.kwargs["history"] == [
            ("user", "Discuss LifeLog"), ("assistant", "A remembered discussion"),
        ]
        repeated = await async_client.post("/api/v1/ai/chat", json=request)
        assert repeated.status_code == 200, repeated.text
        assert assistant.await_count == 2
    saved = await async_client.get(f"/api/v1/assistant/conversations/{conversation_id}")
    assert len(saved.json()) == 4
    assert len((await session.execute(select(Conversation))).scalars().all()) == 1
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.integration
async def test_failed_provider_preserves_question_and_can_retry(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    async def unavailable_run(**kwargs: object) -> None:
        # An actual assistant opens a DB transaction before a provider fails.
        # Rollback expires ORM objects; failure persistence must use saved ids.
        from sqlalchemy import text

        await kwargs["session"].execute(text("SELECT 1"))
        raise RuntimeError("provider unavailable")

    unavailable = AsyncMock(side_effect=unavailable_run)
    with patch("app.api.ai_chat.run_interactive_assistant", unavailable):
        response = await async_client.post(
            "/api/v1/ai/chat", json={"message": "Keep my question", "request_id": "retry"},
        )
    assert response.status_code == 503
    turn = (await session.execute(select(ConversationTurn))).scalars().one()
    assert turn.content == "Keep my question"
    assert turn.status == "failed"
    with patch("app.api.ai_chat.run_interactive_assistant", AsyncMock(return_value=IntelligenceResult(
        response="Recovered", citations=[], tools_used=[], usage={},
    ))):
        response = await async_client.post("/api/v1/ai/chat", json={
            "message": turn.content, "request_id": "retry", "conversation_id": str(turn.conversation_id),
        })
    assert response.status_code == 200, response.text
    assert len((await session.execute(select(ConversationTurn))).scalars().all()) == 2


@pytest.mark.integration
async def test_context_is_versioned_private_and_owner_scoped(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    area = LifeArea(user_id=mock_user.id, slug="school-context", name="School")
    session.add(area)
    await session.commit()
    for content in ("I prefer 25-minute study blocks", "I prefer 15-minute study blocks"):
        response = await async_client.post("/api/v1/assistant/context", json={
            "kind": "preference", "key": "study", "content": content,
        })
        assert response.status_code == 201, response.text
    await async_client.post("/api/v1/assistant/context", json={
        "kind": "decision", "key": "private", "content": "Private personal decision", "visibility": "private",
    })
    # Area-scoped disclosure includes only declarations linked to that
    # area; unassigned global declarations are whole-life material and
    # must not leak to an area grant (scope_coverage contract).
    scoped = await execute_tool(session, user_id=mock_user.id, area_id=area.id,
                                name="inspect_user_context", arguments={})
    assert scoped["declarations"] == []
    whole = await execute_tool(session, user_id=mock_user.id, area_id=None,
                               name="inspect_user_context", arguments={})
    assert [record["content"] for record in whole["declarations"]] == ["I prefer 15-minute study blocks"]
    history = await async_client.get("/api/v1/assistant/context", params={"include_history": True})
    assert len(history.json()) == 3
    conflict = await async_client.post("/api/v1/assistant/context", json={
        "kind": "preference", "key": "study", "content": "Stale update", "expected_revision": 1,
    })
    assert conflict.status_code == 409
    other = User(username="other-context-owner", hashed_password="x")
    session.add(other)
    await session.commit()
    isolated = await execute_tool(session, user_id=other.id, area_id=None,
                                  name="inspect_user_context", arguments={})
    assert isolated["declarations"] == []
    records = (await session.execute(select(UserContext).where(UserContext.is_current == True))).scalars().all()
    public = next(record for record in records if record.key == "study")
    deleted = await async_client.delete(f"/api/v1/captures/{public.source_capture_id}")
    assert deleted.status_code == 200, deleted.text
    active = await async_client.get("/api/v1/assistant/context")
    assert all(record["key"] != "study" for record in active.json())


@pytest.mark.integration
async def test_universal_input_remembers_explicit_preference_without_creating_a_task(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    for minutes in (25, 15):
        response = await async_client.post("/api/v1/captures/notes", json={
            "text": f"I prefer {minutes}-minute study blocks", "timezone": "America/Vancouver",
        })
        assert response.status_code == 201, response.text
        await read_batch(session, observation(f"I prefer {minutes}-minute study blocks", "preference",
                                               preferred_block_minutes=minutes))
    active = await async_client.get("/api/v1/assistant/context")
    assert len(active.json()) == 1
    assert active.json()[0]["revision"] == 2
    assert "15-minute" in active.json()[0]["content"]
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.integration
async def test_next_action_respects_dependencies_and_fixed_commitments(
    session: AsyncSession, mock_user: User,
) -> None:
    now = datetime(2026, 9, 3, 15)
    prerequisite = Commitment(owner_user_id=mock_user.id, title="Read instructions", status="planned")
    session.add(prerequisite)
    await session.flush()
    blocked = Commitment(owner_user_id=mock_user.id, title="Worksheet", status="planned", due_at=now,
                         data={"depends_on_commitment_ids": [str(prerequisite.id)]})
    session.add(blocked)
    await session.commit()
    result = await current_workload(session, owner_user_id=mock_user.id, now=now)
    assert result["next_action"]["commitment_id"] == str(prerequisite.id)
    assert result["complete_coverage"] is False
    session.add(PlanBlock(owner_user_id=mock_user.id, commitment_id=prerequisite.id,
                         start_at=now - timedelta(minutes=1), end_at=now + timedelta(minutes=20), status="accepted"))
    await session.commit()
    result = await current_workload(session, owner_user_id=mock_user.id, now=now)
    assert result["next_action"] is None
    assert result["availability_warning"]


@pytest.mark.integration
async def test_late_context_never_overwrites_new_preference_and_withdrawal_resets_planning(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    for minutes, day in ((15, "2026-09-04"), (25, "2026-09-03")):
        response = await async_client.post("/api/v1/input", json={
            "text": f"I prefer {minutes}-minute study blocks", "captured_at": f"{day}T15:30:00Z",
        })
        assert response.status_code == 201, response.text
        await read_batch(session, observation(f"I prefer {minutes}-minute study blocks", "preference",
                                               preferred_block_minutes=minutes))
    active = (await session.execute(select(UserContext).where(UserContext.is_current == True))).scalars().one()
    assert "15-minute" in active.content
    profile = (await session.execute(select(PlanningProfile))).scalars().one()
    assert profile.preferred_block_minutes == [15]
    await retire_user_context(session, active)
    assert profile.preferred_block_minutes == [5, 15, 25]
    late = await declare_user_context(session, owner_user_id=mock_user.id, kind="preference",
                                     key="study_block_minutes", content="An older preference",
                                     observed_at=datetime(2026, 9, 2))
    assert late.is_current is False


@pytest.mark.integration
async def test_finished_terms_keep_unfinished_work_and_preserve_history(
    session: AsyncSession, mock_user: User,
) -> None:
    from datetime import date

    from app.services.notifications import schedule_school_notifications
    from app.services.planning import generate_plan
    from app.services.school import create_academic_work, create_course_section, create_term, dashboard

    term = await create_term(session, owner_user_id=mock_user.id, name="Past semester",
                             starts_on=date(2025, 9, 1), ends_on=date(2026, 6, 30), timezone="America/Vancouver")
    course = await create_course_section(session, owner_user_id=mock_user.id, term_id=term.id,
                                         display_name="Past Mathematics")
    _, commitment = await create_academic_work(session, owner_user_id=mock_user.id, course_section_id=course.id,
                                               title="Old worksheet", due_at=datetime(2026, 6, 1))
    await session.commit()
    workload = await current_workload(session, owner_user_id=mock_user.id, now=datetime(2026, 9, 1))
    assert [item["id"] for item in workload["items"]] == [str(commitment.id)]
    assert workload["items"][0]["is_overdue"] is True
    assert await session.get(Commitment, commitment.id) is not None
    assert await schedule_school_notifications(session, now=datetime(2026, 9, 1)) == 1
    _, future = await create_academic_work(session, owner_user_id=mock_user.id, course_section_id=course.id,
                                          title="Carried forward project", due_at=datetime(2026, 9, 5),
                                          data={"estimated_minutes": 30})
    workload = await current_workload(session, owner_user_id=mock_user.id, now=datetime(2026, 9, 1))
    assert {item["id"] for item in workload["items"]} == {str(commitment.id), str(future.id)}
    today = await dashboard(session, owner_user_id=mock_user.id, now=datetime(2026, 9, 1))
    assert {item["commitment"].id for item in today["open_work"]} == {commitment.id, future.id}
    blocks = await generate_plan(session, datetime(2026, 9, 1, 9), datetime(2026, 9, 2, 18),
                                 owner_user_id=mock_user.id)
    assert blocks and all(block.commitment_id == future.id for block in blocks)


@pytest.mark.integration
async def test_interrupted_chat_can_retry_but_old_attempt_cannot_overwrite_new_one(
    session: AsyncSession, mock_user: User,
) -> None:
    conversation, turn, _ = await begin_turn(session, owner_user_id=mock_user.id, area_id=None,
                                            conversation_id=None, request_id="interrupted", message="Remember this")
    old_token = turn.result["attempt_token"]
    turn.result = {**turn.result, "started_at": "2020-01-01T00:00:00"}
    await session.commit()
    retried, updated, cached = await begin_turn(session, owner_user_id=mock_user.id, area_id=None,
                                               conversation_id=None, request_id="interrupted", message="Remember this")
    assert retried.id == conversation.id
    assert cached is None
    new_token = updated.result["attempt_token"]
    updated_id, conversation_id = updated.id, retried.id
    assert new_token != old_token
    await session.commit()
    with pytest.raises(ValueError, match="replaced"):
        await finish_turn(session, retried, updated, {"response": "Stale result"}, attempt_token=old_token)
    await session.rollback()
    updated = await session.get(ConversationTurn, updated_id)
    retried = await session.get(Conversation, conversation_id)
    await finish_turn(session, retried, updated, {"response": "Recovered"}, attempt_token=new_token)
    await session.commit()
    assistants = (await session.execute(select(ConversationTurn).where(ConversationTurn.role == "assistant"))).scalars()
    assert [record.content for record in assistants] == ["Recovered"]


@pytest.mark.integration
async def test_a_still_current_preference_is_found_after_more_than_a_prompt_window_of_new_goals(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    owner_id = mock_user.id
    original = await declare_user_context(session, owner_user_id=owner_id, kind="preference",
                                          key="study", content="I prefer 15-minute study blocks")
    for index in range(105):
        await declare_user_context(session, owner_user_id=owner_id, kind="goal",
                                   key=f"goal-{index}", content=f"My explicit goal number {index}")
    await session.commit()
    result = await execute_tool(session, user_id=owner_id, area_id=None,
                                name="inspect_user_context", arguments={"kind": "preference", "key": "study"})
    assert [record["id"] for record in result["declarations"]] == [str(original.id)]
    response = await async_client.get("/api/v1/assistant/context", params={"kind": "preference", "key": "study"})
    assert response.status_code == 200, response.text
    assert [record["content"] for record in response.json()] == ["I prefer 15-minute study blocks"]
