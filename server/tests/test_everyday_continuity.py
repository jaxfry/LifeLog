"""One person's ordinary memories, changing deadlines and phone handoff."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.files import Commitment, Notification
from app.services import intelligence
from app.services.model_router import ModelConfigurationError
from app.services.tools import execute_tool
from tests.reader_fixtures import obligation, read_batch
from tests.test_return_experience import note

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("ack", [False, True])
async def test_phone_reconciles_retime_clear_and_rename(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, ack: bool,
) -> None:
    day = datetime.now(UTC).date() + timedelta(days=8)
    task = Commitment(owner_user_id=mock_user.id, title="Return recorder", status="planned",
                      data={"due_date": day.isoformat(), "deadline_timezone": "America/Vancouver"})
    session.add(task)
    await session.commit()
    url = f"/api/v1/commitments/{task.id}"
    alerts = "/api/v1/notifications"

    async def schedule() -> list[dict]:
        response = await async_client.get(alerts + "/schedule")
        assert response.status_code == 200
        return response.json()

    # Phone acks are device-bound: register the install first.
    await async_client.post("/api/v1/notifications/clients/register",
        json={"client_id": "ios-test", "client_kind": "phone"})
    async def confirm(identifier: str) -> None:
        if ack:
            assert (await async_client.post(f"{alerts}/{identifier}/delivered",
                json={"client_id": "ios-test", "client_kind": "phone"})).status_code == 200
            assert (await async_client.get(alerts)).json() == []
            assert (await schedule())[0]["id"] == identifier

    for hour in (9, 19):
        timing = {"reminder_lead_days": 1, "reminder_local_hour": hour}
        result = await async_client.patch(url + "/reminder", json=timing)
        assert result.status_code == 200
        item, = await schedule()
        assert item["scheduled_for"] == result.json()["scheduled_for"]
        await confirm(item["id"])
        work, = (await async_client.get("/api/v1/workload")).json()["items"]
        assert work["reminder_at"] == item["scheduled_for"] + "Z"

    assert (await async_client.patch(url + "/reminder", json={"clear": True})).status_code == 200
    assert not await schedule()
    assert (await async_client.patch(url, json={"title": "Return Rae's recorder"})).status_code == 200
    assert not await schedule()
    assert (await async_client.patch(url + "/reminder", json={"reminder_lead_days": 1})).status_code == 200
    item, = await schedule()
    await confirm(item["id"])
    assert (await async_client.patch(url, json={"status": "completed"})).status_code == 200
    assert not await schedule()


async def test_standing_schedule_without_model_timing_and_personal_memory_stays_quiet(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    policy = "/api/v1/commitments/reminder-default"
    assert (await async_client.get(policy)).json()["preset"] == "standard"
    response = await async_client.put(policy, json={"preset": "previous_evening", "timezone": "America/Vancouver"})
    assert response.status_code == 200
    assert (await async_client.get(policy)).json()["preset"] == "previous_evening"
    day = datetime.now(UTC).date() + timedelta(days=10)
    text = f"I promised to return a borrowed recorder to Rae by {day}."
    await note(async_client, text)
    await note(async_client, "Junebug and I spent the afternoon looking at family photos.")
    await read_batch(session, obligation(text, "Return the recorder", str(day)))
    row, = (await session.scalars(select(Notification))).all()
    expected = datetime.combine(day - timedelta(days=1), datetime.min.time(), ZoneInfo("America/Vancouver"))
    assert row.scheduled_for == expected.replace(hour=19).astimezone(UTC).replace(tzinfo=None)
    assert (await async_client.put(policy, json={"preset": "standard"})).status_code == 200
    second = f"I need to print the concert posters by {day}."
    await note(async_client, second)
    await read_batch(session, obligation(second, "Print concert posters", str(day)))
    assert len((await session.scalars(select(Commitment))).all()) == 2
    # Under the standard default the auto-tracked note obligation gets a
    # reminder too (cycle-1 lane B: it previously got none, silently) —
    # AJ lead+main pair, so 1 (previous-evening) + 2 = 3 rows.
    assert len((await session.scalars(select(Notification))).all()) == 3


async def test_exact_deadline_window_even_with_large_archive(session: AsyncSession, mock_user: User) -> None:
    start = datetime(2027, 2, 2)
    session.add(Commitment(owner_user_id=mock_user.id, title="Date only", status="planned",
                           data={"due_date": "2027-02-02", "deadline_timezone": "UTC"}))
    session.add(Commitment(owner_user_id=mock_user.id, title="Midnight", status="planned",
                           due_at=start + timedelta(days=1)))
    session.add_all(Commitment(owner_user_id=mock_user.id, title=f"Later {i}", status="planned",
                               due_at=start + timedelta(days=10 + i)) for i in range(2000))
    await session.commit()
    from app.services.workload import current_workload

    workload = await current_workload(session, owner_user_id=mock_user.id, now=start)
    assert "Date only" in {item["title"] for item in workload["items"]}
    assert len(workload["items"]) == 500
    for offset, title in enumerate(("Date only", "Midnight")):
        day = start + timedelta(days=offset)
        reply = await execute_tool(session, user_id=mock_user.id, area_id=None, name="list_deadlines",
                                   arguments={"due_from": day, "due_until": day + timedelta(hours=23)})
        assert [item["title"] for item in reply["deadlines"]] == [title]
        assert not reply["truncated"]


@pytest.mark.parametrize("limit", ["model_unavailable", "daily_budget"])
async def test_recall_without_provider_keeps_originals_and_private_notes_separate(
    async_client: AsyncClient, mock_user: User, monkeypatch: pytest.MonkeyPatch, limit: str,
) -> None:
    def unavailable() -> None:
        assert limit != "daily_budget"
        raise ModelConfigurationError("No assistant in this fixture")

    monkeypatch.setattr(intelligence, "_configured_model", unavailable)
    one = await note(async_client, "My sister calls me Pip. I call her Junebug.")
    two = await note(async_client, "Junebug said I never appear in the family album.")
    private = await async_client.post("/api/v1/input", json={
        "text": "Junebug secret surprise", "privacy": {"visibility": "private"},
    })
    assert private.status_code == 201
    if limit == "daily_budget":
        monkeypatch.setattr(intelligence.settings, "AI_DAILY_BUDGET_USD", 0.0)
    response = await async_client.post("/api/v1/ai/chat", json={
        "message": "What did my sister say about taking pictures?", "request_id": "family",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["retrieval"]["limitation"] == limit
    assert body["retrieval"]["usage"]["requests"] == 0
    assert {item["source_id"] for item in body["citations"]} == {one, two}
    assert "family album" in body["response"] and "secret surprise" not in response.text
    assert not (await async_client.get("/api/v1/workload")).json()["items"]


@pytest.mark.parametrize("case", ["enabled", "disabled", "retired", "private", "wrong_kind", "negation"])
async def test_rule_is_opt_in_and_revalidated(
    session: AsyncSession, mock_user: User, async_client: AsyncClient, case: str,
) -> None:
    from app.services.assistant_context import declare_user_context, retire_user_context

    rule = await declare_user_context(
        session, owner_user_id=mock_user.id, kind="preference" if case == "wrong_kind" else "instruction",
        key="loans", visibility="private" if case == "private" else "global",
        content=("Never remind me the day before." if case == "negation"
                 else "Whenever I borrow something, remind me the evening before."),
    )
    if case == "retired":
        await retire_user_context(session, rule)
    await session.commit()
    if case != "disabled":
        result = await async_client.put("/api/v1/commitments/reminder-default", json={"preset": "instructions"})
        assert result.status_code == 200
    day = datetime.now(UTC).date() + timedelta(days=6)
    text = f"I need to return the borrowed camera by {day}."
    await note(async_client, text)
    proposed = obligation(text, "Return camera", str(day))
    proposed["action"]["reminder_instruction_id"] = str(rule.id)
    proposed["action"]["reminder_lead_days"] = 5
    calls = await read_batch(session, proposed)
    assert await session.scalar(select(Commitment))
    notices = list(await session.scalars(select(Notification)))
    if case == "enabled":
        assert str(rule.id) in {row["id"] for row in calls[0]["user_context"]}
        item, = notices
        local = item.scheduled_for.replace(tzinfo=UTC).astimezone(ZoneInfo("America/Vancouver"))
        assert local.date() == day - timedelta(days=1) and local.hour == 19
    else:
        assert notices == []


async def test_project_recall_brings_back_a_correction_and_entry(
    async_client: AsyncClient, mock_user: User, session: AsyncSession,
) -> None:
    from app.services.context_assembly import starting_evidence

    first = await note(async_client, "I use the projector Firefly with Ivo for the shadow show. The fan rattles.")
    update = await note(async_client, "Firefly is quiet now. The mask still leaks light on the left.")
    entrance = await note(async_client, "Ivo says to use the orchard gate. The north doors are locked.")
    await note(async_client, "We made posters for Mara's show.")
    await note(async_client, "We talked about a new woodworking project.")
    records = await starting_evidence(session, owner=mock_user.id, area=None,
                                      question="What still needs fixing for the shadow show and how do I get in?")
    assert {first, update, entrance} <= {r["source_id"] for r in records}
    assert len(records) <= 4


async def test_shared_ancestors_and_cycles_preserve_current_privacy(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    from uuid import UUID, uuid4

    from app.services.context import lineage_permits, set_policy
    from app.services.memory_dependencies import depend

    source = UUID(await note(async_client, "My private studio appointment."))
    owner = mock_user.id
    a, b, c = uuid4(), uuid4(), uuid4()
    for child in (a, b):
        await depend(session, owner, "capture", source, "memory_reading", child)
        await depend(session, owner, "memory_reading", child, "memory_summary", c)
    await depend(session, owner, "memory_summary", c, "memory_reading", a)
    assert await lineage_permits(session, owner, "memory_summary", c, None)
    await set_policy(session, owner, "capture", source, visibility="private")
    await session.flush()
    assert not await lineage_permits(session, owner, "memory_summary", c, None)
    assert not await lineage_permits(session, owner, "memory_summary", c, None, processing=True)
