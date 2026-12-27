"""An ordinary day, a delayed import and an interrupted project."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.captures import ProcessingJob
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification, PlanBlock
from app.models.ingest import Event, RawLog
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.artifacts import ExtractedMemory
from app.services.context import set_policy
from tests.reader_fixtures import obligation, read_batch
from tests.test_assignment_loop import SchoolSource
from tests.test_continuity_experience import CORPUS, contribute, scripted_reader
from tests.test_incremental_intelligence import process_pending

pytestmark = pytest.mark.integration


async def note(client: AsyncClient, text: str) -> str:
    response = await client.post("/api/v1/input", json={"text": text, "timezone": "America/Vancouver"})
    assert response.status_code == 201, response.text
    return response.json()["capture"]["id"]


async def receipt(client: AsyncClient, identifier: str) -> dict:
    response = await client.get(f"/api/v1/experience/captures/{identifier}/understanding")
    assert response.status_code == 200, response.text
    return response.json()


async def test_plain_memories_stay_quiet_through_interpretation(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        proposals = [{"span_id": item["span_id"], "observation": {
            "kind": "event", "statement": item["text"], "quote": item["text"],
            "modality": "reported", "confidence": 0.99,
        }} for item in json.loads(prompt)["evidence"]]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "Information only", "proposals": proposals, "activities": [],
        })])

    monkeypatch.setattr("app.services.intelligence._configured_model", lambda *args: (
        FunctionModel(model), "test", "scripted",
    ))
    for text in (
        "My brother has a driving test tomorrow.", "I saw an ad for a free study group on Friday.",
        "Call with Jordan tomorrow.", "Read chapter five last night.",
        "What did I decide about the lab?", "The new camera arrives by Monday.",
        "Is the lab due tomorrow?", "Her report is due Monday.", "Call with Jordan was fun.",
    ):
        await note(async_client, text)
    jobs = await process_pending(session)
    assert jobs and all(job.status == "completed" for job in jobs)
    assert (await async_client.get("/api/v1/experience/threads")).json()["items"]
    assert not await session.scalar(select(Commitment))
    assert not await session.scalar(select(ReviewItem))
    assert not await session.scalar(select(Notification))


@pytest.mark.parametrize("finish", [False, True])
async def test_resolved_work_leaves_no_live_reminder_or_obsolete_decision(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, finish: bool,
) -> None:
    words = "Remind me to renew passport due Friday"
    original = await note(async_client, words)
    assert not (await receipt(async_client, original))["work"]
    await read_batch(session, obligation(words, "Renew passport", "Friday", remind=True))
    task, = (await receipt(async_client, original))["work"]
    assert task["due_date"] and task["reminder_at"] and task["can_keep_as_memory"]
    revised = await note(async_client, "Renew passport due Monday")
    await read_batch(session, obligation("Renew passport due Monday", "Renew passport", "Monday"))
    decision, = (await receipt(async_client, revised))["reviews"]
    assert (await async_client.get("/api/v1/inbox")).json()[0]["payload"]["previous_due_date"] == task["due_date"]
    start = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=2)
    block = PlanBlock(owner_user_id=mock_user.id, commitment_id=uuid.UUID(task["id"]),
                      start_at=start, end_at=start + timedelta(minutes=15), status="accepted")
    session.add(block)
    await session.commit()
    if finish:
        finished = await note(async_client, "Finished Renew passport")
        await read_batch(session, obligation("Finished Renew passport", "Renew passport", finished=True))
        review, = (await receipt(async_client, finished))["reviews"]
        result = await async_client.post(f"/api/v1/inbox/{review}/decision", json={"decision": "accept"})
        assert result.status_code == 200, result.text
    else:
        for _ in range(2):
            result = await async_client.post(f"/api/v1/commitments/{task['id']}/keep-memory")
            assert result.status_code == 200, result.text
    assert not (await receipt(async_client, revised))["reviews"]
    closed, = (await receipt(async_client, original))["work"]
    assert closed["status"] == ("completed" if finish else "cancelled")
    assert closed["kept_as_memory"] is (not finish)
    assert not closed["reminder_at"]
    stale = await async_client.post(f"/api/v1/inbox/{decision}/decision", json={"decision": "accept"})
    # ED idempotent decide: auto-retired stale card re-post is a
    # no-op 200 (was 409 pre-int29); safety is no pending reminder.
    assert stale.status_code == 200
    assert not await session.scalar(select(Notification).where(Notification.status == "pending"))
    await session.refresh(block)
    assert block.status == "cancelled"
    assert (await async_client.get(f"/api/v1/captures/{original}")).json()["capture"]["text_content"]


async def test_authority_and_order_of_text_with_a_file(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    for module in ["app.core.files", "app.services.artifacts", "app.services.artifact_workflow", "app.api.captures"]:
        monkeypatch.setattr(module + ".UPLOAD_DIR", tmp_path, raising=False)
    monkeypatch.setattr("app.services.artifacts.extract_memory", AsyncMock(return_value=ExtractedMemory()))
    words = "Remember to call Marigoldxylophone tomorrow"
    response = await async_client.post("/api/v1/captures", data={
        "kind": "file", "captured_at": datetime.now(UTC).isoformat(), "timezone": "America/Vancouver",
        "caption": words, "context_hints": json.dumps({"context": "Call a stranger due tomorrow"}),
    }, files=[("files", ("brief.txt", b"Studio location for the meeting.", "text/plain"))])
    assert response.status_code == 201, response.text
    capture = response.json()["capture"]
    assert capture["text_content"] == words
    for stage in ["content_extraction", "classification", "span_enrichment"]:
        job = (await session.execute(select(ProcessingJob).where(ProcessingJob.stage == stage))).scalars().one()
        await run_artifact_workflow_job(session, job)
    calls = await read_batch(session, obligation(words, "call Marigoldxylophone", "tomorrow", remind=True))
    evidence = [row["text"] for call in calls for row in call["evidence"]]
    assert evidence == [words, "Studio location for the meeting."]
    task, = (await receipt(async_client, capture["id"]))["work"]
    assert task["title"] == "call Marigoldxylophone"
    assert (await async_client.get("/api/v1/search", params={"q": "Marigoldxylophone", "include_graph": False})
            ).json()["hits"]


async def test_resumption_after_late_unrelated_import(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = CORPUS["personal_project"]
    monkeypatch.setattr("app.services.note_reading.call_llm", scripted_reader(case))
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    opening = await contribute(session, mock_user, case["opening"], case["start"])
    await contribute(session, mock_user, case["later"], case["later_at"])
    for _ in range(7):
        await contribute(session, mock_user, case["distractor"], "2026-10-19T12:00:00")
    url = "/api/v1/experience/threads"
    cards = (await async_client.get(url, params={"highlights": True})).json()["items"]
    assert cards[0]["quote"] == case["later"] and cards[0]["previous"]["quote"] == case["opening"]
    assert cards[0]["change"] == {"property": "progress", "before": "not_started", "after": "half_complete"}
    assert sum(item["title"] == "Unrelated package" for item in cards) == 1
    detail = (await async_client.get(url + "/" + cards[0]["thread_id"])).json()
    assert detail["subjects"][0]["current_state"]["progress"]["value"] == "half_complete"
    assert case["event"] in {item["title"] for item in detail["related"]}
    first_id = uuid.UUID(opening.observations[0]["claim_id"])
    await set_policy(session, mock_user.id, "memory_claim", first_id, visibility="private")
    await session.commit()
    redacted = (await async_client.get(url, params={"highlights": True})).json()
    assert all("previous" not in item and "change" not in item for item in redacted["items"])
    restricted = (await async_client.get(url + "/" + cards[0]["thread_id"])).json()
    assert not restricted["observations"][0]["continuity"].get("statement")
    hidden = await async_client.post(f"/api/v1/experience/observations/{first_id}/separate")
    assert hidden.status_code == 404
    later_id = cards[0]["claim_id"]
    result = await async_client.post(f"/api/v1/experience/observations/{later_id}/separate")
    assert result.status_code == 200, result.text
    separated = (await async_client.get(url + "/" + result.json()["thread_id"])).json()
    assert not separated["identity_established"] and len(separated["observations"]) == 1
    assert separated["observations"][0]["continuity"] is None


async def test_home_protects_private_conversation_titles(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    chat = Conversation(owner_user_id=mock_user.id, memory_mode="private")
    session.add(chat)
    await session.flush()
    session.add(ConversationTurn(conversation_id=chat.id, role="user", content="Surprise", request_id="fixture"))
    await session.commit()
    url = "/api/v1/experience/conversations"
    assert (await async_client.get(url)).json()["items"][0]["title"] == "Surprise"
    assert not (await async_client.get(url, params={"home": True})).json()["items"]


async def test_revision_compares_effective_dates(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    source = SchoolSource(session, mock_user, trusted=False)
    await source.initialize()
    await source.assignment()
    first = (await async_client.get("/api/v1/inbox")).json()[0]
    assert (await async_client.post(f"/api/v1/inbox/{first['id']}/decision", json={"decision": "accept"})
            ).status_code == 200
    await source.assignment("2", due_days=4, at=source.now + timedelta(minutes=10))
    pending = (await async_client.get("/api/v1/inbox")).json()[0]["payload"]
    work = (await async_client.get("/api/v1/workload")).json()
    assert pending["previous_due_at"] == work["items"][0]["due_at"] != pending["changes"]["due_at"]


async def test_rewind_preserves_deliberate_capture_under_telemetry(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    saved = await async_client.post("/api/v1/input", json={
        "text": "We discussed the greenhouse pump with Mira.", "captured_at": (now - timedelta(hours=2)).isoformat(),
    })
    for index in range(105):
        observed = now - timedelta(hours=1) + timedelta(seconds=15 * index)
        payload = {"app": "TextEdit", "title": "Design document"}
        raw = RawLog(owner_user_id=mock_user.id, device_id="fixture", extension_id="com.lifelog.macos",
                     payload=payload, payload_hash=uuid.uuid4().hex, processing_status="done")
        session.add(raw)
        await session.flush()
        session.add(Event(owner_user_id=mock_user.id, source_log_id=raw.id, event_type="app_usage",
                          start_time=observed, end_time=observed + timedelta(seconds=15),
                          logical_date=observed.date().isoformat(), data=payload))
    await session.commit()
    filters = {"start_at": (now - timedelta(hours=3)).isoformat(), "end_at": now.isoformat(), "limit": 100}
    full = (await async_client.get("/api/v1/history", params=filters)).json()
    assert len(full["items"]) == 100 and full["next_cursor"]
    compact = (await async_client.get("/api/v1/history", params={**filters, "moments_only": True})).json()
    assert [item["id"] for item in compact["items"]] == [saved.json()["capture"]["id"]]

async def test_selected_memory_is_scoped_cited_and_not_copied_into_the_question(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = CORPUS["personal_project"]
    monkeypatch.setattr("app.services.note_reading.call_llm", scripted_reader(case))
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    opening = await contribute(session, mock_user, case["opening"], case["start"])
    latest = await contribute(session, mock_user, case["later"], case["later_at"])
    await contribute(session, mock_user, case["distractor"], "2026-10-19T12:00:00")
    calls = []

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        calls.append(prompt)
        return ModelResponse(parts=[TextPart("Your latest report says half complete [S1].")])

    monkeypatch.setattr("app.services.intelligence._configured_model", lambda: (
        FunctionModel(model), "test", "scripted",
    ))
    identifier = latest.observations[0]["claim_id"]
    for private in (True, False):
        words = "Private reflection" if private else "Sunlight lasts until three."
        saved = await async_client.post("/api/v1/input", json={
            "text": words, "context_hints": {"subject_claim_id": identifier},
            "privacy": {"visibility": "private" if private else "global"},
        })
        assert saved.json()["capture"]["text_content"] == words
    thread = (await async_client.get(f"/api/v1/experience/threads/claim:{identifier}")).json()
    assert [item["text"] for item in thread["updates"]] == ["Sunlight lasts until three."]
    question = {"message": "Where did I leave off?", "anchor_id": identifier, "request_id": "stable"}
    url = "/api/v1/ai/chat"
    result = await async_client.post(url, json=question)
    assert result.status_code == 200, result.text
    assert result.json()["citations"][0]["source_id"] == identifier
    assert case["later"] in calls[0] and case["opening"] in calls[0] and case["distractor"] not in calls[0]
    assert "Sunlight lasts until three." in calls[0] and "Private reflection" not in calls[0]
    turn = await session.scalar(select(ConversationTurn).where(
        ConversationTurn.request_id == "stable", ConversationTurn.role == "user",
    ))
    assert turn.content == question["message"]
    assert (await async_client.post(url, json=question)).json() == result.json()
    replaced = {**question, "anchor_id": opening.observations[0]["claim_id"]}
    assert (await async_client.post(url, json=replaced)).status_code == 409
    await set_policy(session, mock_user.id, "memory_claim", uuid.UUID(identifier), visibility="private")
    await session.commit()
    assert (await async_client.post(url, json={**question, "request_id": "new"})).status_code == 404
    assert len(calls) == 1

async def test_correction_is_unavailable_for_manual_or_confirmed_tasks(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    manual = Commitment(title="Drive to the lake", owner_user_id=mock_user.id, status="planned")
    session.add(manual)
    await session.commit()
    url = f"/api/v1/commitments/{manual.id}/keep-memory"
    assert (await async_client.post(url)).status_code == 409
    original = await note(async_client, "Reserve campsite due Friday")
    await read_batch(session, obligation("Reserve campsite due Friday", "Reserve campsite", "Friday"))
    update = await note(async_client, "Reserve campsite due Monday")
    await read_batch(session, obligation("Reserve campsite due Monday", "Reserve campsite", "Monday"))
    decision, = (await receipt(async_client, update))["reviews"]
    response = await async_client.post(f"/api/v1/inbox/{decision}/decision", json={"decision": "accept"})
    assert response.status_code == 200
    task, = (await receipt(async_client, update))["work"]
    assert not task["can_keep_as_memory"]
    assert (await receipt(async_client, original))["work"] == [task]
    assert (await async_client.post(f"/api/v1/commitments/{task['id']}/keep-memory")).status_code == 409


async def test_exact_capture_selection_survives_identical_titles_and_rechecks_privacy(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    identifier = await note(async_client, "The key fits the blue box.")
    await note(async_client, "The key fits the green box.")
    calls = []

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        calls.append(next(part.content for message in messages if isinstance(message, ModelRequest)
                          for part in message.parts if isinstance(part, UserPromptPart)))
        return ModelResponse(parts=[TextPart("You said the blue box [S1].")])

    monkeypatch.setattr("app.services.intelligence._configured_model", lambda: (
        FunctionModel(model), "test", "scripted",
    ))
    preview = f"/api/v1/experience/selection/capture/{identifier}"
    assert (await async_client.get(preview)).json()["content"] == "The key fits the blue box."
    question = {"message": "Which box?", "anchor_id": identifier, "anchor_type": "capture", "request_id": "selected"}
    result = await async_client.post("/api/v1/ai/chat", json=question)
    assert result.status_code == 200, result.text
    assert result.json()["citations"][0]["source_id"] == identifier
    assert "blue box" in calls[0] and "green box" not in calls[0]
    modified = await async_client.post("/api/v1/ai/chat", json={**question, "anchor_type": "event"})
    assert modified.status_code == 409
    await set_policy(session, mock_user.id, "capture", uuid.UUID(identifier), visibility="private")
    await session.commit()
    assert (await async_client.get(preview)).status_code == 404
    assert (await async_client.post("/api/v1/ai/chat", json=question)).status_code == 409
    retry = await async_client.post("/api/v1/ai/chat", json={**question, "request_id": "second"})
    assert retry.status_code == 404
    assert len(calls) == 1


async def test_reader_can_prioritize_a_personal_memory_over_routine_activity(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    from tests.reader_fixtures import observation

    chosen = "I heard the call of the birds we used to listen to together."
    mundane = "I restocked the printer."
    await note(async_client, chosen)
    await note(async_client, mundane)
    await read_batch(session, observation(chosen, "event", worth_revisiting=True), observation(mundane, "event"))
    cards = (await async_client.get("/api/v1/experience/threads", params={"highlights": True})).json()["items"]
    assert [card["quote"] for card in cards] == [chosen, mundane]
    assert not await session.scalar(select(Commitment))
    assert not await session.scalar(select(Notification))
