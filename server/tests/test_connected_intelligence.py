"""Practical isolated replays through storage, policy, tools and model harnesses."""

import json
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.accounting import AIUsage
from app.models.auth import User
from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.context import MemoryPolicy, ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.intelligence import DirtyScope, MemorySummary
from app.models.processing import TimelineEntry
from app.services.tools import execute_tool

pytestmark = pytest.mark.integration


async def evidence_claim(
    session: AsyncSession, owner: User, text: str, at: str, **overrides: Any,
) -> MemoryClaim:
    document = EvidenceDocument(owner_user_id=owner.id, kind="document", full_text=text,
        parser="practical_replay", parser_version="1", source_content_hash=uuid.uuid4().hex,
        derivation_key=uuid.uuid4().hex)
    session.add(document)
    await session.flush()
    span = EvidenceSpan(document_id=document.id, sequence=0, text=text, content_hash=uuid.uuid4().hex)
    session.add(span)
    await session.flush()
    claim = MemoryClaim(owner_user_id=owner.id, kind="classification", predicate="reading.preference",
        value={"statement": text}, reconciliation_status="accepted", authority_class="direct_user",
        extractor="practical_replay", extraction_version=1, ontology_version="1",
        derivation_key=uuid.uuid4().hex,
        data={"statement": text, "quote": text, "observed_at": at, "timezone": "UTC",
              "source_type": "evidence_document", "source_id": str(document.id),
              "observation_kind": "preference", **overrides})
    session.add(claim)
    await session.flush()
    session.add(ClaimEvidence(claim_id=claim.id, span_id=span.id))
    await session.flush()
    return claim


async def test_different_assignment_names_can_be_reviewed_and_connected(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.inbox import decide_review_item
    from tests.test_continuity_experience import CORPUS, scripted_reader
    from tests.test_situational_memory import note

    case = CORPUS["school"]
    base = scripted_reader(case)

    async def reader(**kwargs: Any) -> str:
        output = json.loads(await base(**kwargs))
        if json.loads(kwargs["user_prompt"])["text"] == case["later"]:
            output["observations"][0].update(continuity_basis="contextual", continuity_quote=case["later"])
            output["observations"][0]["subject"]["name"] = "Reaction rates write-up"
            output["observations"][0]["subject"]["context"] = "Chemistry class"
        return json.dumps(output)

    monkeypatch.setattr("app.services.note_reading.call_llm", reader)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    first = await note(session, mock_user, case["opening"], captured_at=datetime.fromisoformat(case["start"]))
    later = await note(session, mock_user, case["later"], captured_at=datetime.fromisoformat(case["later_at"]))
    original = await session.get(MemoryClaim, uuid.UUID(first.observations[0]["claim_id"]))
    update = await session.get(MemoryClaim, uuid.UUID(later.observations[0]["claim_id"]))
    assert original.subject_entity_id is None and update.subject_entity_id is None
    review = (await session.execute(select(ReviewItem).where(ReviewItem.kind == "subject_continuity"))).scalars().one()
    assert review.payload["prior_quote"] == case["opening"]
    await decide_review_item(session, review, "accept")
    await session.commit()
    assert update.subject_entity_id == original.subject_entity_id is not None
    assert review.status == "accepted"


async def test_rubric_lookup_retains_inspectable_evidence_without_creating_work(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.files import Commitment
    from app.services.investigation import investigate_information_gap
    from tests.test_continuity_experience import authorize_source

    gap = await evidence_claim(session, mock_user, "I don't know what the lab rubric requires.",
        "2026-10-20T09:00:00", subject={"name": "Reaction rates lab", "context": "Chemistry 12"},
        information_gap={"question": "What does the rubric require?", "answer_kind": "text",
                         "resolution_mode": "authorized_records"})
    await authorize_source(session, mock_user, {"context": "Chemistry 12"})
    calls = []

    async def lookup(extension_id: str, config: dict, request: dict) -> list[dict]:
        calls.append(request)
        return [{"external_key": "rubric-4", "text": "Reaction rates lab: include a graph with error bars.",
                 "quote": "include a graph with error bars", "subject_name": request["subject_name"],
                 "context": request["context"], "locator": "https://teams.example/rubric/4"}]

    monkeypatch.setattr("app.loader.runner.run_lookup", lookup)
    result = await investigate_information_gap(session, user_id=mock_user.id, area_id=None, claim_id=gap.id)
    assert result["status"] == "evidence_found"
    assert calls[0]["answer_kind"] == "text"
    inspected = await execute_tool(session, user_id=mock_user.id, area_id=None, name="inspect_evidence",
        arguments={"source_id": result["answer_claim_ids"][0]})
    assert inspected["spans"][0]["text"] == "include a graph with error bars"
    repeated = await investigate_information_gap(session, user_id=mock_user.id, area_id=None, claim_id=gap.id)
    assert repeated["status"] == "evidence_found" and len(calls) == 1
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.parametrize("withdraw_during_run", [False, True])
async def test_longitudinal_synthesis_is_grounded_and_rechecks_privacy(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch, withdraw_during_run: bool,
) -> None:
    from app.services.consolidation import consolidate_dirty_scopes

    first = await evidence_claim(session, mock_user, "I prefer doing difficult writing in the morning.",
                                 "2026-10-19T09:00:00")
    second = await evidence_claim(session, mock_user, "Morning writing worked better for me again.",
                                  "2026-10-20T09:00:00")
    scope = DirtyScope(owner_user_id=mock_user.id, reason="practical_synthesis", dependency_hash=uuid.uuid4().hex,
                       quiet_until=datetime(2026, 1, 1))
    session.add(scope)
    await session.commit()

    async def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if withdraw_during_run:
            session.add(MemoryPolicy(user_id=mock_user.id, target_type="memory_claim", target_id=first.id,
                                     visibility="private"))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"insights": [{
            "kind": "hypothesis", "text": "Morning writing may suit you; this remains tentative.",
            "support": [{"claim_id": str(claim.id), "quote": claim.data["quote"]} for claim in (first, second)],
        }]})])

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "practical"))
    completed = await consolidate_dirty_scopes(session, allow_llm_synthesis=True)  # DQ: mechanics test; gating in test_dq_model_on
    summaries = (await session.execute(select(MemorySummary))).scalars().all()
    assert len((await session.execute(select(AIUsage))).scalars().all()) == 1
    if withdraw_during_run:
        assert completed == 0 and not summaries and scope.status == "pending"
    else:
        assert completed == 1 and len(summaries) == 1
        assert summaries[0].observations[0]["kind"] == "hypothesis"
        inspected = await execute_tool(session, user_id=mock_user.id, area_id=None, name="inspect_evidence",
                                       arguments={"source_id": str(summaries[0].id)})
        assert {item["text"] for item in inspected["spans"]} == {first.data["quote"], second.data["quote"]}


async def test_day_story_connects_batches_and_includes_source_observations(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.retrieval import SearchDocument
    from app.services.summarizer import generate_daily_summary

    rows = [TimelineEntry(owner_user_id=mock_user.id, start_time=datetime(2026, 10, 20, 9, minute),
        end_time=datetime(2026, 10, 20, 9, minute) + timedelta(minutes=10), logical_date="2026-10-20",
        activity=title, timezone="UTC")
        for minute, title in [(0, "Writing the lab report"), (20, "Editing lab graphs")]]
    session.add_all(rows)
    await evidence_claim(session, mock_user, "The rubric requires error bars on the graph.", "2026-10-20T10:00:00")
    await session.commit()

    async def summarize(**kwargs: Any) -> str:
        assert "The rubric requires error bars" in kwargs["user_prompt"]
        return json.dumps({"summary": "Worked on the lab report and its graphs.", "key_activities": ["Lab report"],
            "open_loops": ["Check graph error bars"], "inferences": [], "episodes": [{
                "title": "Working on the lab report", "description": "Writing and graph edits.",
                "entry_ids": [str(row.id) for row in rows]}]})

    monkeypatch.setattr("app.services.summarizer.call_llm", summarize)
    story = await generate_daily_summary(session, "2026-10-20", owner_user_id=mock_user.id)
    assert story.status == "completed" and "completed" not in story.summary_text
    indexed = (await session.execute(select(SearchDocument).where(
        SearchDocument.source_type == "daily_summary", SearchDocument.source_id == story.id))).scalars().one()
    episode = indexed.metadata_["episodes"][0]
    assert set(episode["entry_ids"]) == {str(row.id) for row in rows}
    assert episode["start_time"] == "2026-10-20T09:00:00"
    assert episode["end_time"] == "2026-10-20T09:30:00"
    assert indexed.metadata_["coverage"]["observations"] == 1
