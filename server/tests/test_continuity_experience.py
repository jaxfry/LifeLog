"""Experience contract through real services; only model/provider boundaries are simulated.

The live companion replays the same situations and the same opening, distractor,
later, and assist transcripts. Its investigation step uses an explicit
context-review instruction rather than this test's scripted gap-driven prompt, so
a real model has to choose to look up the answer. This deterministic test
establishes orchestration and invariants, not model accuracy.
"""

import json
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.claims import MemoryClaim
from app.models.config import Extension
from app.models.files import Commitment, Notification
from app.models.sources import SourceConnection
from app.services.conversation_memory import read_conversation_turn
from app.services.tools import execute_tool

CORPUS = json.loads((Path(__file__).parents[1] / "evaluations/situations/continuity.json").read_text())


async def contribute(session: AsyncSession, user: User, text: str, at: str) -> object:
    conversation = Conversation(owner_user_id=user.id, memory_mode="contribute", timezone="UTC")
    session.add(conversation)
    await session.flush()
    turn = ConversationTurn(conversation_id=conversation.id, request_id=uuid.uuid4().hex,
                            role="user", content=text, status="completed", created_at=datetime.fromisoformat(at))
    session.add(turn)
    await session.flush()
    reading = await read_conversation_turn(session, conversation, turn)
    await session.commit()
    return reading


def scripted_reader(case: dict):
    async def read(**kwargs: object) -> str:
        prompt = json.loads(kwargs["user_prompt"])
        text = prompt["text"]

        def item(name: str, *, context: str | None = None, **extra: object) -> dict:
            return {"kind": "state", "statement": f"{name}: {text}", "quote": text, "confidence": 0.98,
                    "subject": {"name": name, "type": "document", "context": context or case["context"],
                                "quote": text}, **extra}

        if text == case["opening"]:
            observations = [item(case["subject"], states=[
                {"property": "progress", "value": "not_started", "quote": text, "temporal_scope": "at_observation"}
            ])]
            observations.append(item(case["event"], information_gap={
                "question": f"When is the {case['event']}?", "quote": text,
                "resolution_mode": "authorized_records", "answer_kind": "date", "affects": case["work"],
            }))
            for title in case["work"]:
                observations.append(item(title, kind="commitment", action={
                    "title": title, "intent": "obligation", "context": case["context"], "steps": []},
                    deadline_dependency={"subject_name": case["event"], "context": case["context"], "quote": text}))
        elif text == case["distractor"]:
            observations = [item("Unrelated package", context="Other context")]
        else:
            prior = next(entry for entry in prompt["known_context"]
                         if (entry.get("subject") or {}).get("name") == case["subject"])
            observations = [item(case["later_subject"], relation="continues", continuity_basis="explicit_reference",
                                 continuity_quote=text, related_reading_id=prior["reading_id"],
                                 related_observation_index=prior["observation_index"], states=[
                                     {"property": "progress", "value": "half_complete", "quote": text,
                                      "temporal_scope": "at_observation"}])]
        return json.dumps({"observations": observations})
    return read


async def authorize_source(session: AsyncSession, user: User, case: dict) -> SourceConnection:
    extension = Extension(id="com.example.records", version="1", config={})
    session.add(extension)
    await session.flush()
    connection = SourceConnection(user_id=user.id, extension_id=extension.id, name="Authorized records",
                                  config={"investigation": {"enabled": True, "contexts": [case["context"]],
                                                            "authority": "official"}})
    session.add(connection)
    await session.commit()
    return connection


async def ask(
    session: AsyncSession, user: User, case: dict, stage: str, monkeypatch: pytest.MonkeyPatch,
) -> object:
    from app.services.intelligence import run_interactive_assistant

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        returned = [part for message in messages for part in message.parts if isinstance(part, ToolReturnPart)]
        if not returned:
            return ModelResponse(parts=[ToolCallPart("inspect_situation", {"query": case["context"], "limit": 30})])
        payload = returned[-1].content
        if stage == "investigate" and returned[-1].tool_name == "inspect_situation":
            gap = next(item for item in payload["information_gaps"] if item["status"] == "unresolved")
            return ModelResponse(parts=[ToolCallPart("investigate_information_gap", {"claim_id": gap["claim_id"]})])
        citation = payload["citation"]
        if stage == "investigate":
            answer = f"The authorized source reports {payload['date']} {citation}."
        else:
            action = payload["next_action"]
            answer = (f"Suggested next action: {action['title']} {citation}. "
                      f"Its deadline depends on the event dated {action['due_date']} {citation}.")
        return ModelResponse(parts=[TextPart(answer)])

    monkeypatch.setattr("app.services.intelligence._configured_model", lambda: (FunctionModel(model), "test", "test"))
    return await run_interactive_assistant(
        session=session, user_id=user.id, area_id=None, scope_name="Whole life", timezone="UTC",
        history=[], message=case[stage],
    )


@pytest.mark.integration
@pytest.mark.parametrize("scenario", CORPUS)
async def test_complete_continuity_experience(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch, scenario: str,
) -> None:
    case = CORPUS[scenario]
    monkeypatch.setattr("app.services.note_reading.call_llm", scripted_reader(case))
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    opening = await contribute(session, mock_user, case["opening"], case["start"])
    unrelated = await contribute(session, mock_user, case["distractor"], "2026-10-19T12:00:00")
    later = await contribute(session, mock_user, case["later"], case["later_at"])
    first = await session.get(MemoryClaim, uuid.UUID(opening.observations[0]["claim_id"]))
    newest = await session.get(MemoryClaim, uuid.UUID(later.observations[0]["claim_id"]))
    different = await session.get(MemoryClaim, uuid.UUID(unrelated.observations[0]["claim_id"]))
    assert first.subject_entity_id is not None
    assert newest.subject_entity_id == first.subject_entity_id
    assert different.subject_entity_id != first.subject_entity_id
    assert first.data["states"][0]["value"] == "not_started"

    await authorize_source(session, mock_user, case)
    calls = []

    async def lookup(extension_id: str, config: dict, request: dict) -> list[dict]:
        calls.append(request)
        return [{"external_key": "event-date", "text": case["source_text"], "quote": case["source_text"],
                 "date": case["date"], "subject_name": case["event"], "context": case["context"],
                 "locator": "https://records.example/announcement/1"}]

    monkeypatch.setattr("app.loader.runner.run_lookup", lookup)
    gap_id = opening.observations[1]["claim_id"]
    researched = await ask(session, mock_user, case, "investigate", monkeypatch)
    assert case["date"] in researched.response
    assert "investigate_information_gap" in researched.tools_used
    assert len(calls) == 1
    repeated = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                  name="investigate_information_gap", arguments={"claim_id": gap_id})
    assert repeated["status"] == "resolved" and len(calls) == 1
    situation = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                   name="inspect_situation", arguments={"query": case["context"], "limit": 30})
    thread = next(item for item in situation["subjects"] if item["entity_id"] == str(first.subject_entity_id))
    assert thread["current_state"]["progress"]["value"] == "half_complete"
    assert len(thread["history"]) == 2
    assert situation["next_action"]["title"] in case["work"]
    assert situation["next_action"]["due_date"] == case["date"]
    assert situation["next_action"]["evidence_claim_ids"]
    assistance = await ask(session, mock_user, case, "assist", monkeypatch)
    assert any(title in assistance.response for title in case["work"])
    assert case["date"] in assistance.response
    assert assistance.citations
    assert not (await session.execute(select(Commitment))).scalars().all()
    assert not (await session.execute(select(Notification))).scalars().all()


@pytest.mark.integration
@pytest.mark.parametrize("outcome", ["empty", "conflicting", "wrong_context", "ungrounded", "timeout"])
async def test_investigation_never_guesses_or_repeats_failed_lookup(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    case = CORPUS["school"]
    monkeypatch.setattr("app.services.note_reading.call_llm", scripted_reader(case))
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    reading = await contribute(session, mock_user, case["opening"], case["start"])
    gap_id = reading.observations[1]["claim_id"]
    connection = await authorize_source(session, mock_user, case)
    calls = []

    async def lookup(*args: object) -> list[dict]:
        calls.append(args)
        if outcome == "timeout":
            raise TimeoutError()
        if outcome == "empty":
            return []
        base = {"external_key": "date", "text": case["source_text"], "quote": case["source_text"],
                "date": case["date"], "subject_name": case["event"], "context": case["context"],
                "locator": "https://records.example/1"}
        if outcome == "wrong_context":
            return [{**base, "context": "Chemistry"}]
        if outcome == "ungrounded":
            return [{**base, "date": "2026-11-01"}]
        return [base, {**base, "external_key": "second", "date": "2026-11-01",
                       "text": case["source_text"].replace(case["date"], "2026-11-01"),
                       "quote": case["source_text"].replace(case["date"], "2026-11-01")}]

    monkeypatch.setattr("app.loader.runner.run_lookup", lookup)
    result = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                name="investigate_information_gap", arguments={"claim_id": gap_id})
    assert result["status"] == ("conflicting" if outcome == "conflicting" else "no_reliable_answer")
    assert not result.get("date")
    await execute_tool(session, user_id=mock_user.id, area_id=None,
                       name="investigate_information_gap", arguments={"claim_id": gap_id})
    assert len(calls) == 1
    connection.config = {"investigation": {"enabled": False}}
    session.add(connection)
    await session.flush()
    revoked = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                 name="investigate_information_gap", arguments={"claim_id": gap_id})
    assert revoked["status"] == "unavailable"
    assert len(calls) == 1


@pytest.mark.integration
async def test_explicit_reference_must_match_context_and_can_be_reversed(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.subject_continuity import reject_subject_continuity

    case = CORPUS["school"]
    original_reader = scripted_reader(case)
    monkeypatch.setattr("app.services.note_reading.call_llm", original_reader)
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    first = await contribute(session, mock_user, case["opening"], case["start"])

    async def wrong_context(**kwargs: object) -> str:
        output = json.loads(await original_reader(**kwargs))
        output["observations"][0]["subject"]["context"] = "Chemistry"
        return json.dumps(output)

    monkeypatch.setattr("app.services.note_reading.call_llm", wrong_context)
    unrelated = await contribute(session, mock_user, case["later"], case["later_at"])
    wrong_claim = await session.get(MemoryClaim, uuid.UUID(unrelated.observations[0]["claim_id"]))
    assert wrong_claim.subject_entity_id is None
    monkeypatch.setattr("app.services.note_reading.call_llm", original_reader)
    later = await contribute(session, mock_user, case["later"], case["later_at"])
    claim = await session.get(MemoryClaim, uuid.UUID(later.observations[0]["claim_id"]))
    assert claim.subject_entity_id is not None
    original_quote = claim.data["quote"]
    assert await reject_subject_continuity(session, owner_user_id=mock_user.id, claim_id=claim.id)
    assert claim.subject_entity_id is None
    assert claim.data["quote"] == original_quote
    prior = await session.get(MemoryClaim, uuid.UUID(first.observations[0]["claim_id"]))
    assert prior.data["states"][0]["value"] == "not_started"


@pytest.mark.integration
async def test_personal_choice_and_other_owner_never_call_source(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = CORPUS["school"]
    monkeypatch.setattr("app.services.note_reading.call_llm", scripted_reader(case))
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    reading = await contribute(session, mock_user, case["opening"], case["start"])
    await authorize_source(session, mock_user, case)
    gap = await session.get(MemoryClaim, uuid.UUID(reading.observations[1]["claim_id"]))
    calls = []

    async def lookup(*args: object) -> list:
        calls.append(args)
        return []

    monkeypatch.setattr("app.loader.runner.run_lookup", lookup)
    result = await execute_tool(session, user_id=uuid.uuid4(), area_id=None,
                                name="investigate_information_gap", arguments={"claim_id": str(gap.id)})
    assert result["status"] == "unavailable"
    gap.data = {**gap.data, "information_gap": {**gap.data["information_gap"], "resolution_mode": "user_decision"}}
    session.add(gap)
    await session.flush()
    result = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                name="investigate_information_gap", arguments={"claim_id": str(gap.id)})
    assert result["status"] == "not_investigated"
    assert not calls


@pytest.mark.integration
async def test_withdrawn_reference_erases_derived_identity_and_retains_original(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.kernel import Entity
    from app.services.conversation_memory import set_conversation_memory_mode

    case = CORPUS["school"]
    monkeypatch.setattr("app.services.note_reading.call_llm", scripted_reader(case))
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    first = await contribute(session, mock_user, case["opening"], case["start"])
    later = await contribute(session, mock_user, case["later"], case["later_at"])
    earlier = await session.get(MemoryClaim, uuid.UUID(first.observations[0]["claim_id"]))
    entity_id = earlier.subject_entity_id
    turn = await session.get(ConversationTurn, later.source_id)
    conversation = await session.get(Conversation, turn.conversation_id)
    await set_conversation_memory_mode(session, conversation, "private")
    await session.commit()
    await session.refresh(earlier)
    entity = await session.get(Entity, entity_id)
    assert earlier.subject_entity_id is None
    assert earlier.data["quote"] == case["opening"]
    assert entity.is_superseded and entity.name is None


@pytest.mark.integration
async def test_late_arrival_does_not_regress_current_state(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = CORPUS["school"]
    original_reader = scripted_reader(case)
    monkeypatch.setattr("app.services.note_reading.call_llm", original_reader)
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    await contribute(session, mock_user, case["opening"], case["start"])
    await contribute(session, mock_user, case["later"], case["later_at"])

    async def delayed_reader(**kwargs: object) -> str:
        result = json.loads(await original_reader(**kwargs))
        result["observations"][0]["states"][0]["value"] = "not_started"
        return json.dumps(result)

    monkeypatch.setattr("app.services.note_reading.call_llm", delayed_reader)
    await contribute(session, mock_user, case["later"], "2026-10-18T12:00:00")
    result = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                name="inspect_situation", arguments={"query": case["context"], "limit": 30})
    state = next(subject["current_state"] for subject in result["subjects"] if len(subject["history"]) == 3)
    assert state["progress"]["value"] == "half_complete"
