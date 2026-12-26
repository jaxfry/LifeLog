"""Replay real persistence/tools with scripted models; no semantic quality claim.

FunctionModel responses and their token counts are simulated. Tests exercise the
actual durable job, evidence, grounding, memory, timeline and commitment paths.
"""

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.auth import User
from app.models.captures import Capture, ProcessingJob
from app.models.claims import MemoryClaim
from app.models.ingest import Event, RawLog
from app.models.intelligence import DerivationRun, DirtyScope, MemoryReading
from app.models.processing import Session, TimelineEntry
from app.services.incremental import queue_mature_scopes, record_evidence_change, run_incremental_job
from app.services.memory_dependencies import invalidate
from app.services.sessionizer import run_sessionizer
from app.services.usage_accounting import capture_usage, restore_usage

pytestmark = pytest.mark.integration


def test_reader_tool_schema_asks_for_explicit_decisions_even_when_null() -> None:
    from app.services.incremental import Interpretation

    schema = Interpretation.model_json_schema()["$defs"]["ProposedObservation"]
    for field in ("action", "information_gap"):
        assert field in schema["required"]
        assert {"type": "null"} in schema["properties"][field]["anyOf"]


@pytest.mark.parametrize("kind", ["question", "information_gap", "commitment", "obligation", "open_loop"])
def test_reader_requires_the_details_for_each_proposed_meaning(kind: str) -> None:
    from app.services.incremental import ProposedObservation

    fields = {"statement": "A detail", "quote": "A detail", "confidence": 0.9}
    with pytest.raises(ValidationError, match="needs"):
        ProposedObservation.model_validate({"kind": kind, **fields})
    assert ProposedObservation.model_validate({"kind": "observation", **fields}).action is None


@pytest.fixture(autouse=True)
def incremental_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(settings, "INTELLIGENCE_QUIET_SECONDS", 0)
    monkeypatch.setattr(settings, "AI_DAILY_BUDGET_USD", None)
    monkeypatch.setattr("app.services.retrieval.embedding_with_fallback",
                        AsyncMock(side_effect=RuntimeError("Scripted evaluation uses lexical retrieval")))


async def event(
    session: AsyncSession, owner: User, when: datetime, kind: str, data: dict[str, Any],
    *, duration: int = 60,
) -> Event:
    session.add(owner)
    log = RawLog(owner_user_id=owner.id, device_id="replay", extension_id="com.lifelog.test",
                 payload=data, payload_hash=uuid.uuid4().hex, processing_status="done")
    session.add(log)
    await session.flush()
    row = Event(owner_user_id=owner.id, source_log_id=log.id, event_type=kind,
                start_time=when, end_time=when + timedelta(seconds=duration),
                logical_date=when.date().isoformat(), data=data)
    session.add(row)
    await session.flush()
    await record_evidence_change(session, owner=owner.id, kind="event", identifier=row.id, occurred_at=when)
    return row


async def process_pending(session: AsyncSession) -> list[ProcessingJob]:
    await queue_mature_scopes(session)
    jobs = list((await session.execute(select(ProcessingJob).where(
        ProcessingJob.stage == "incremental_interpretation", ProcessingJob.status == "pending",
    ).order_by(ProcessingJob.created_at))).scalars())
    for job in jobs:
        await run_incremental_job(session, job)
    await session.commit()
    return jobs


@pytest.mark.parametrize("abstains", [True, False])
async def test_skipped_note_gets_one_recheck_and_can_be_left_alone(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch, abstains: bool,
) -> None:
    from tests.reader_fixtures import observation

    session.add(mock_user)
    when = datetime.now(UTC).replace(tzinfo=None)
    for text in ("J'ai aimé les couleurs.", "また雨だ。"):
        note = Capture(user_id=mock_user.id, kind="note", status="ready", captured_at=when, text_content=text)
        session.add(note)
        await session.flush()
        await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=note.id,
                                     occurred_at=when)
    calls = []

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        first, second = json.loads(prompt)["evidence"]
        calls.append(second["span_id"])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "One passage retained",
            "proposals": [{"span_id": first["span_id"], "observation": observation(first["text"])}],
            "abstained_span_ids": [second["span_id"]] if abstains else [],
        })])

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "scripted"))
    job, = await process_pending(session)
    assert len(calls) == (1 if abstains else 2)
    assert job.output_refs["coverage"] == ("processed" if abstains else "incomplete")
    assert job.output_refs["rejections"] == ([] if abstains else [
        {"span_id": calls[0], "reason": "passage_not_considered"},
    ])


def scripted_model(monkeypatch: pytest.MonkeyPatch, *, investigate: bool = False) -> list[dict[str, Any]]:
    calls = []

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        payload = json.loads(prompt)
        calls.append(payload)
        tools = [part for message in messages for part in message.parts if isinstance(part, ToolReturnPart)]
        if investigate and not tools:
            return ModelResponse(parts=[ToolCallPart("search_memory", {"query": "Atlas programming problem"})],
                                 usage=RequestUsage(input_tokens=300, output_tokens=40))
        proposals, activities = [], []
        for item in payload["evidence"]:
            text = item["text"]
            if "I need to finish the Atlas parser" in text:
                quote = "I need to finish the Atlas parser"
                observation = {"kind": "open_loop", "statement": quote, "quote": quote, "confidence": 0.99,
                    "subject": {"name": "Atlas parser", "type": "project", "context": "Personal software",
                                "quote": "Atlas parser"},
                    "action": {"title": "Finish the Atlas parser", "intent": "obligation"}}
            elif "test_parser FAILED" in text:
                quote = "test_parser FAILED"
                observation = {"kind": "statement", "statement": "The parser test failed.", "quote": quote,
                               "confidence": 0.99, "modality": "asserted"}
            elif "Festival Saturday" in text:
                quote = "Festival Saturday"
                observation = {"kind": "event", "statement": "A festival is advertised for Saturday.",
                               "quote": quote, "confidence": 0.99, "modality": "reported",
                               # Deliberately hostile proposal: source authority must strip this.
                               "action": {"title": "Attend the festival", "intent": "obligation"}}
            else:
                continue
            proposals.append({"span_id": item["span_id"], "observation": observation})
            if "I also need to send a separate email." in text:
                quote = "I also need to send a separate email."
                proposals.append({"span_id": item["span_id"], "observation": {
                    "kind": "open_loop", "statement": quote, "quote": quote, "confidence": 0.99,
                    "action": {"title": "Send the separate email", "intent": "obligation"},
                }})
            if "test_parser FAILED" in text:
                activities.append({"anchor_span_id": item["span_id"], "evidence_span_ids": [item["span_id"]],
                    "title": "Investigating a parser test failure", "confidence": 0.9})
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "Scripted replay", "proposals": proposals, "activities": activities,
        })], usage=RequestUsage(input_tokens=600, output_tokens=120))

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "scripted"))
    return calls


@pytest.mark.parametrize("arrival", ["bulk", "individual", "late", "interleaved"])
async def test_multisource_replay(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch, arrival: str,
) -> None:
    from app.models.files import Commitment
    from app.services.intake import ensure_capture_text_evidence

    calls = scripted_model(monkeypatch, investigate=True)
    # Identical event-time dataset across arrival schedules. Ingestion is now;
    # these observations occurred two days earlier.
    now = datetime.now(UTC).replace(tzinfo=None, minute=0, second=0, microsecond=0) - timedelta(days=2)
    session.add(mock_user)
    await session.flush()
    existing = Commitment(owner_user_id=mock_user.id, title="Finish the Atlas parser", status="planned",
                          data={"context": "Personal software"})
    distractor = Commitment(owner_user_id=mock_user.id, title="Atlas geography worksheet", status="planned",
                            data={"context": "Geography"})
    session.add_all([existing, distractor])
    await session.flush()
    for index in range(100):
        await event(session, mock_user, now + timedelta(seconds=index * 5), "app_usage",
                    {"source": "activitywatch", "app": "Code", "title": "Atlas parser"}, duration=5)
        if arrival == "individual" and index % 20 == 19:
            await process_pending(session)
    capture = Capture(user_id=mock_user.id, kind="note", status="ready", captured_at=now + timedelta(minutes=9),
                      text_content="I need to finish the Atlas parser. I also need to send a separate email.")
    session.add(capture)
    await session.flush()
    await ensure_capture_text_evidence(session, capture, capture.text_content)
    await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=capture.id,
                                 occurred_at=capture.captured_at)
    if arrival in {"individual", "late"}:
        await process_pending(session)
    if arrival == "interleaved":
        await event(session, mock_user, now + timedelta(minutes=10), "gps", {"lat": 49.2, "lon": -123.1})
    failure_time = now + timedelta(minutes=8)
    failed = await event(session, mock_user, failure_time, "accessibility",
                         {"text": "test_parser FAILED", "source": "terminal"})
    await event(session, mock_user, now + timedelta(minutes=12), "photo_ocr", {"text": "Festival Saturday"})
    if arrival != "interleaved":
        await event(session, mock_user, now + timedelta(minutes=10), "gps", {"lat": 49.2, "lon": -123.1})
    jobs = await process_pending(session)
    assert jobs and all(job.status == "completed" for job in jobs)
    authorship = {(item["source_type"], item["user_authored"]) for call in calls for item in call["evidence"]}
    assert authorship == {("capture", True), ("event", False)}
    commitments = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id,
    ))).scalars())
    assert {row.title for row in commitments} == {
        "Finish the Atlas parser", "Atlas geography worksheet", "Send the separate email",
    }
    claims = list((await session.execute(select(MemoryClaim))).scalars())
    assert any(row.canonical_target_id == existing.id for row in claims)
    assert any("test failed" in row.data["statement"] for row in claims)
    assert not any(row.data.get("action", {}).get("title") == "Attend the festival"
                   for row in claims if row.data.get("action"))
    timeline = (await session.execute(select(TimelineEntry))).scalars().one()
    assert timeline.start_time == failed.start_time
    assert timeline.activity == "Investigating a parser test failure"
    usages = list((await session.execute(select(AIUsage).where(
        AIUsage.operation == "incremental_interpretation",
    ))).scalars())
    assert len(usages) == len(calls)  # Every actual scripted model request counted.
    assert all(row.data["simulated"] and row.data["request_count"] == 1 for row in usages)
    assert all(row.cost == 0 for row in usages)
    runs = (await session.execute(select(DerivationRun).where(
        DerivationRun.purpose == "incremental_interpretation",
    ))).scalars().all()
    assert all(run.output_refs["trace"] for run in runs)
    if directory := os.environ.get("LIFELOG_REPLAY_TRACE_DIR"):
        path = Path(directory)
        path.mkdir(parents=True, exist_ok=True)
        (path / f"{arrival}.json").write_text(json.dumps({
            "simulated_model": True, "arrival": arrival,
            "raw_logs": [row.model_dump(mode="json")
                         for row in (await session.execute(select(RawLog))).scalars()],
            "events": [row.model_dump(mode="json")
                       for row in (await session.execute(select(Event))).scalars()],
            "captures": [row.model_dump(mode="json")
                         for row in (await session.execute(select(Capture))).scalars()],
            "scopes": [row.model_dump(mode="json")
                       for row in (await session.execute(select(DirtyScope))).scalars()],
            "jobs": [row.model_dump(mode="json")
                     for row in (await session.execute(select(ProcessingJob))).scalars()],
            "runs": [run.model_dump(mode="json") for run in runs],
            "usage": [row.model_dump(mode="json") for row in usages],
            "claims": [row.model_dump(mode="json") for row in claims],
            "commitments": [row.model_dump(mode="json") for row in commitments],
            "timeline": timeline.model_dump(mode="json"),
        }, indent=2))
    if arrival == "bulk":
        assert len(calls) == 2  # 100 watcher records share one bounded interpretation.
        assert runs[0].output_refs["mechanical_groups"] == 5


async def test_excluded_evidence_and_trace_withdrawal(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = scripted_model(monkeypatch)
    when = datetime.now(UTC).replace(tzinfo=None)
    row = await event(session, mock_user, when, "accessibility", {"text": "test_parser FAILED"})
    await process_pending(session)
    assert calls
    await invalidate(session, mock_user.id, {("event", row.id)})
    await session.commit()
    runs = (await session.execute(select(DerivationRun))).scalars().all()
    assert all(not run.output_refs for run in runs)
    readings = (await session.execute(select(MemoryReading))).scalars().all()
    assert all(reading.is_superseded and not reading.observations for reading in readings)
    assert (await session.execute(select(TimelineEntry))).scalars().one().activity == "Source changed"
    excluded = Capture(user_id=mock_user.id, kind="note", captured_at=when, privacy={"excluded": True},
                       text_content="Private words")
    session.add(excluded)
    await session.flush()
    assert await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=excluded.id,
                                        occurred_at=when) is None


async def test_budget_defers_without_losing_work_or_consuming_retries(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = scripted_model(monkeypatch)
    when = datetime.now(UTC).replace(tzinfo=None)
    await event(session, mock_user, when, "accessibility", {"text": "test_parser FAILED"})
    session.add(AIUsage(owner_user_id=mock_user.id, provider="test", model="test", cost=50))
    await session.commit()
    jobs = await process_pending(session)
    assert len(jobs) == 1
    assert jobs[0].status == "pending" and jobs[0].output_refs["coverage"] == "deferred"
    assert not calls
    assert jobs[0].attempts == 0
    # Operator ratifies raising every nested cap layer (monthly ceiling,
    # background daily, purpose daily); only then may the deferred job run.
    monkeypatch.setattr(settings, "AI_MONTHLY_OPTIONAL_CEILING_CAD", None)
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", None)
    monkeypatch.setattr(settings, "AI_PURPOSE_DAILY_CAP_INTERPRET_USD", None)
    await run_incremental_job(session, jobs[0])
    assert calls and jobs[0].status == "completed"


async def test_usage_survives_processing_rollback(session: AsyncSession, mock_user: User) -> None:
    from app.services.usage_accounting import record_usage

    session.add(mock_user)
    await session.commit()
    with capture_usage() as records:
        await record_usage(session, AIUsage(owner_user_id=mock_user.id, provider="test", model="test",
                                           input_tokens=123, output_tokens=45, cost=0.001))
        await session.rollback()
        await restore_usage(session, records)
        await session.commit()
    usage = (await session.execute(select(AIUsage))).scalars().one()
    assert usage.input_tokens == 123 and usage.cost == 0.001


async def test_session_boundaries_converge_after_late_afk(session: AsyncSession, mock_user: User) -> None:
    when = datetime(2026, 10, 20, 10)
    first = await event(session, mock_user, when, "app_usage", {"title": "Editor"}, duration=600)
    await run_sessionizer(session)
    second = await event(session, mock_user, when + timedelta(minutes=25), "app_usage",
                         {"title": "Terminal"}, duration=300)
    await run_sessionizer(session)
    assert first.session_id == second.session_id
    await event(session, mock_user, when + timedelta(minutes=10), "device_status", {"status": "afk"}, duration=900)
    await run_sessionizer(session)
    assert first.session_id != second.session_id
    active = (await session.execute(select(Session).where(
        Session.kind == "activity", Session.status != "superseded",
    ))).scalars().all()
    assert len(active) == 2
    await run_sessionizer(session)
    assert len((await session.execute(select(Session))).scalars().all()) == 3


async def test_replayed_source_creates_no_second_intent(session: AsyncSession, mock_user: User) -> None:
    when = datetime.now(UTC).replace(tzinfo=None)
    row = await event(session, mock_user, when, "app_usage", {"title": "Editor"})
    first = await record_evidence_change(session, owner=mock_user.id, kind="event", identifier=row.id, occurred_at=when)
    second = await record_evidence_change(session, owner=mock_user.id, kind="event", identifier=row.id,
                                          occurred_at=when)
    assert first.id == second.id
    assert len(first.source_refs) == 1
    assert len((await session.execute(select(DirtyScope))).scalars().all()) == 1


async def test_concurrent_scopes_use_one_commitment_identity_on_postgresql(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from app.models.files import Commitment
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.workflows import claim_processing_job
    from tests.conftest import TestAsyncSessionLocal

    if session.bind.dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL transaction advisory locks")
    scripted_model(monkeypatch)
    session.add(mock_user)
    await session.flush()
    when = datetime.now(UTC).replace(tzinfo=None)
    for index in range(2):
        capture = Capture(user_id=mock_user.id, kind="note", status="ready", captured_at=when,
                          text_content="I need to finish the Atlas parser.")
        session.add(capture)
        await session.flush()
        from app.services.incremental import request_reconsideration

        await request_reconsideration(session, owner=mock_user.id, area=None, sources=[("capture", capture.id)],
                                      mode="incremental", request_key=f"concurrent-{index}")
    await queue_mature_scopes(session)
    identifiers = list((await session.execute(select(ProcessingJob.id).where(
        ProcessingJob.stage == "incremental_interpretation",
    ))).scalars())
    await session.commit()

    async def execute(identifier: uuid.UUID) -> None:
        async with TestAsyncSessionLocal() as worker:
            claimed = await claim_processing_job(worker, identifier)
            await worker.commit()
            assert claimed is not None
            await run_artifact_workflow_job(worker, claimed[0])
            await worker.commit()

    await asyncio.wait_for(asyncio.gather(*(execute(identifier) for identifier in identifiers)), timeout=30)
    assert len((await session.execute(select(Commitment))).scalars().all()) == 1


async def test_trace_endpoints_and_idempotent_reflection(
    async_client: Any, session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripted_model(monkeypatch)
    row = await event(session, mock_user, datetime.now(UTC).replace(tzinfo=None),
                      "accessibility", {"text": "test_parser FAILED"})
    await session.commit()
    body = {"sources": [{"type": "event", "id": str(row.id)}], "mode": "reflection",
            "idempotency_key": "reflection-1"}
    response = await async_client.post("/api/v1/intelligence/reconsider", json=body)
    assert response.status_code == 202, response.text
    repeated = await async_client.post("/api/v1/intelligence/reconsider", json=body)
    assert repeated.json()["scope_id"] == response.json()["scope_id"]
    await process_pending(session)
    runs = (await session.execute(select(DerivationRun))).scalars().all()
    run = runs[0]
    detail = await async_client.get(f"/api/v1/intelligence/runs/{run.id}")
    assert detail.status_code == 200 and detail.json()["result"]["trace"]
    status = await async_client.get("/api/v1/intelligence/status")
    assert status.status_code == 200 and status.json()["usage"]["usage_records"] > 0
    other = User(username="another-owner", hashed_password="x")
    session.add(other)
    await session.flush()
    foreign = DerivationRun(owner_user_id=other.id, purpose="private", target_type="event", target_id=uuid.uuid4(),
                            derivation_key=uuid.uuid4().hex, input_fingerprint="x", processor="test",
                            processor_version="1")
    session.add(foreign)
    await session.commit()
    denied = await async_client.get(f"/api/v1/intelligence/runs/{foreign.id}")
    assert denied.status_code == 404


async def test_source_obligation_requires_confirmation_and_survives_source_withdrawal(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.context import ReviewItem
    from app.models.files import Commitment
    from app.services.inbox import decide_review_item

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        span = json.loads(prompt)["evidence"][0]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"summary": "Requested delivery",
            "proposals": [{"span_id": span["span_id"], "observation": {
                "kind": "commitment", "statement": "An email asks the user to send the draft.",
                "quote": "Please send the Atlas draft.", "confidence": 0.99,
                "action": {"title": "Send the Atlas draft", "intent": "obligation"},
            }}]})])

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "test"))
    row = await event(session, mock_user, datetime.now(UTC).replace(tzinfo=None), "email",
                      {"text": "Please send the Atlas draft."})
    await process_pending(session)
    assert not (await session.execute(select(Commitment))).scalars().all()
    item = (await session.execute(select(ReviewItem).where(ReviewItem.kind == "source_obligation"))).scalars().one()
    await decide_review_item(session, item, "accept")
    await session.commit()
    task = (await session.execute(select(Commitment))).scalars().one()
    assert task.title == "Send the Atlas draft" and task.status == "planned"
    await invalidate(session, mock_user.id, {("event", row.id)})
    await session.commit()
    # B11 delete-photo guard semantics: a user-confirmed commitment is an
    # independent user record, so withdrawing its source evidence must not
    # cancel or rename accepted work. Only the derived review item is
    # withdrawn (dismissed, payload scrubbed).
    assert task.status == "planned" and task.title == "Send the Atlas draft"
    assert item.status == "dismissed" and not item.payload


async def test_long_note_is_read_as_a_whole_document(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = scripted_model(monkeypatch)
    session.add(mock_user)
    capture = Capture(user_id=mock_user.id, kind="note", status="ready",
                      captured_at=datetime.now(UTC).replace(tzinfo=None), text_content="a" * 32500)
    session.add(capture)
    await session.flush()
    await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=capture.id,
                                 occurred_at=capture.captured_at)
    first = await process_pending(session)
    assert first[0].output_refs["coverage"] == "processed"
    assert first[0].output_refs["deferred"] == []
    assert len(calls[0]["evidence"]) == 1
    assert calls[0]["evidence"][0]["text"] == capture.text_content
    second = await process_pending(session)
    assert not second
    texts = [item["text"] for call in calls for item in call["evidence"]]
    assert sum(map(len, texts)) == len(capture.text_content)
    assert capture.text_content == "a" * 32500


async def test_withdrawn_batch_does_not_drop_unrelated_pending_sources(
    session: AsyncSession, mock_user: User,
) -> None:
    when = datetime.now(UTC).replace(tzinfo=None)
    withdrawn = await event(session, mock_user, when, "app_usage", {"title": "Private"})
    retained = await event(session, mock_user, when, "app_usage", {"title": "Public"})
    await invalidate(session, mock_user.id, {("event", withdrawn.id)})
    scopes = (await session.execute(select(DirtyScope).where(DirtyScope.status == "pending"))).scalars().all()
    assert len(scopes) == 1
    assert scopes[0].source_refs[0]["id"] == str(retained.id)


async def test_equivalent_watcher_pulses_reuse_gate_but_changed_evidence_runs(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = scripted_model(monkeypatch)
    when = datetime.now(UTC).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    await event(session, mock_user, when, "app_usage", {"source": "activitywatch", "title": "Atlas parser"})
    await process_pending(session)
    count = len(calls)
    await event(session, mock_user, when + timedelta(minutes=1), "app_usage",
                {"source": "activitywatch", "title": "Atlas parser"})
    repeated = await process_pending(session)
    assert len(calls) == count
    assert repeated[0].output_refs["reason"] == "equivalent_normalized_signals"
    await event(session, mock_user, when + timedelta(minutes=2), "accessibility", {"text": "test_parser FAILED"})
    await process_pending(session)
    assert len(calls) > count


async def test_repeated_non_watcher_events_keep_their_own_occurrence(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = scripted_model(monkeypatch)
    when = datetime(2026, 10, 25, 12)
    for minute in (0, 1):
        await event(session, mock_user, when + timedelta(minutes=minute), "accessibility",
                    {"text": "test_parser FAILED"})
    jobs = await process_pending(session)
    assert jobs[0].output_refs["mechanical_groups"] == 2
    assert len((await session.execute(select(TimelineEntry))).scalars().all()) == 2
    count = len(calls)
    await event(session, mock_user, when + timedelta(minutes=2), "accessibility",
                {"text": "test_parser FAILED"})
    await process_pending(session)
    assert len(calls) > count


async def test_privacy_scopes_do_not_mix_model_inputs(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.context import ContextLink, LifeArea, MemoryPolicy

    calls = scripted_model(monkeypatch)
    session.add(mock_user)
    area = LifeArea(user_id=mock_user.id, slug="health", name="Health")
    session.add(area)
    await session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    capture = Capture(user_id=mock_user.id, kind="note", status="ready", captured_at=now,
                      text_content="Restricted health evidence")
    session.add(capture)
    await session.flush()
    session.add_all([
        ContextLink(life_area_id=area.id, target_type="capture", target_id=capture.id),
        MemoryPolicy(user_id=mock_user.id, target_type="capture", target_id=capture.id,
                     visibility="selected_areas", allowed_area_ids=[str(area.id)]),
    ])
    await session.flush()
    await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=capture.id, occurred_at=now)
    await event(session, mock_user, now, "app_usage", {"title": "Public editor"})
    await process_pending(session)
    assert len(calls) == 2
    assert all(not ("Restricted health" in json.dumps(call) and "Public editor" in json.dumps(call)) for call in calls)


async def test_capture_can_arrive_during_model_wait_and_revocation_blocks_publication(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from app.models.files import Commitment
    from app.services.workflows import claim_processing_job
    from tests.conftest import TestAsyncSessionLocal

    if session.bind.dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL transaction advisory locks")
    started, release = asyncio.Event(), asyncio.Event()

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        span = json.loads(prompt)["evidence"][0]
        started.set()
        await release.wait()
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "Withdrawn input", "proposals": [{"span_id": span["span_id"], "observation": {
                "kind": "open_loop", "statement": "Finish the parser", "quote": "I need to finish the Atlas parser.",
                "confidence": 0.99, "action": {"title": "Finish the Atlas parser", "intent": "obligation"},
            }}],
        })])

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "test"))
    session.add(mock_user)
    when = datetime.now(UTC).replace(tzinfo=None)
    original = Capture(user_id=mock_user.id, kind="note", captured_at=when,
                       text_content="I need to finish the Atlas parser.")
    session.add(original)
    await session.flush()
    await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=original.id, occurred_at=when)
    await queue_mature_scopes(session)
    job_id = await session.scalar(select(ProcessingJob.id).where(ProcessingJob.stage == "incremental_interpretation"))
    owner_id, capture_id = mock_user.id, original.id
    await session.commit()

    async def execute() -> None:
        async with TestAsyncSessionLocal() as worker:
            job, _token = await claim_processing_job(worker, job_id)
            await worker.commit()
            await run_incremental_job(worker, job)
            await worker.commit()

    task = asyncio.create_task(execute())
    try:
        await asyncio.wait_for(started.wait(), timeout=10)
        async with TestAsyncSessionLocal() as writer:
            fresh = Capture(user_id=owner_id, kind="note", captured_at=when, text_content="An unrelated new capture.")
            writer.add(fresh)
            await writer.flush()
            await asyncio.wait_for(record_evidence_change(writer, owner=owner_id, kind="capture",
                identifier=fresh.id, occurred_at=when), timeout=2)
            withdrawn = await writer.get(Capture, capture_id)
            withdrawn.privacy = {"excluded": True}
            writer.add(withdrawn)
            await invalidate(writer, owner_id, {("capture", capture_id)})
            await writer.commit()
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=10)
    assert not (await session.execute(select(Commitment))).scalars().all()
    run = (await session.execute(select(DerivationRun))).scalars().one()
    assert run.status == "cancelled" and not run.output_refs
    assert (await session.execute(select(AIUsage))).scalars().all()  # Charged work remains accounted.


def test_activitywatch_adapter_preserves_short_samples_and_source_identity() -> None:
    import importlib.util

    path = Path(__file__).parents[2] / "lifelog_client/extensions/com.lifelog.aw/processor.py"
    spec = importlib.util.spec_from_file_location("activitywatch_processor", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.normalize({"events": [{"id": 123, "duration": 1, "timestamp": "2026-10-20T10:00:00Z",
        "bucket_id": "window-desktop", "bucket_type": "window", "data": {"app": "Terminal", "title": "FAILED"}}]})
    assert len(result) == 1 and result[0]["data"]["duration"] == 1
    assert result[0]["data"]["source_event_id"] == 123


async def test_voice_note_reuses_extraction_and_shared_actions(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from app.models.captures import CaptureArtifact
    from app.models.evidence import EvidenceDocument
    from app.models.files import Commitment, FileAttachment
    from app.services.artifact_workflow import run_artifact_workflow_job

    scripted_model(monkeypatch)
    monkeypatch.setattr("app.services.artifact_workflow.UPLOAD_DIR", tmp_path)
    monkeypatch.setattr("app.services.artifact_workflow.extract_content", AsyncMock(return_value=[
        ("I need to finish the Atlas parser.", "transcript", {"start_seconds": 0.0, "parser": "scripted_transcript"}),
    ]))
    session.add(mock_user)
    capture = Capture(user_id=mock_user.id, kind="audio", intent="voice_note",
                      captured_at=datetime.now(UTC).replace(tzinfo=None), timezone="America/Vancouver")
    attachment = FileAttachment(owner_user_id=mock_user.id, filename="voice.wav", stored_path="voice.wav",
                                mime_type="audio/wav", content_hash="synthetic-voice")
    session.add_all([capture, attachment])
    await session.flush()
    (tmp_path / "voice.wav").write_bytes(b"synthetic audio; transcription is scripted")
    session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id))
    stages = [ProcessingJob(capture_id=capture.id, target_type="file_attachment", target_id=attachment.id,
                            stage=stage, processor="core.artifact")
              for stage in ("content_extraction", "classification", "memory_enrichment")]
    session.add_all(stages)
    await session.flush()
    await run_artifact_workflow_job(session, stages[0])
    await run_artifact_workflow_job(session, stages[1])
    child = (await session.execute(select(ProcessingJob).where(
        ProcessingJob.stage == "span_enrichment",
    ))).scalars().one()
    await run_artifact_workflow_job(session, child)
    await process_pending(session)
    record = (await session.execute(select(Commitment))).scalars().one()
    assert record.title == "Finish the Atlas parser" and record.status == "planned"
    document = (await session.execute(select(EvidenceDocument))).scalars().one()
    assert document.structure["authorship"] == "user"
    assert document.full_text == "I need to finish the Atlas parser."
    assert (tmp_path / "voice.wav").read_bytes() == b"synthetic audio; transcription is scripted"


async def test_cross_source_contradiction_preserves_prior_history_for_review(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.context import ReviewItem

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        payload = json.loads(prompt)
        span = payload["evidence"][0]
        failed = "FAILED" in span["text"]
        observation = {"kind": "statement", "statement": "The Atlas parser test failed." if failed
                       else "The Atlas parser test passed.",
                       "quote": "Atlas parser test_parser FAILED" if failed else "The Atlas parser test passed.",
                       "confidence": 0.99, "subject": {"name": "Atlas parser", "type": "project",
                           "context": "Personal software", "quote": "Atlas parser"}}
        if failed:
            prior = payload["known_context"][0]
            observation.update(relation="contradicts", related_reading_id=prior["reading_id"],
                               related_observation_index=prior["observation_index"])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "Conflicting test evidence", "proposals": [{"span_id": span["span_id"],
                                                                   "observation": observation}],
        })])

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "test"))
    session.add(mock_user)
    when = datetime.now(UTC).replace(tzinfo=None)
    capture = Capture(user_id=mock_user.id, kind="note", captured_at=when,
                      text_content="The Atlas parser test passed.")
    session.add(capture)
    await session.flush()
    await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=capture.id, occurred_at=when)
    await process_pending(session)
    await event(session, mock_user, when, "accessibility", {"text": "Atlas parser test_parser FAILED"})
    await process_pending(session)
    claims = list((await session.execute(select(MemoryClaim))).scalars())
    assert len(claims) == 2
    assert {claim.data["statement"] for claim in claims} == {
        "The Atlas parser test passed.", "The Atlas parser test failed.",
    }
    assert any(claim.reconciliation_status in {"conflicting", "review"} for claim in claims)
    assert (await session.execute(select(ReviewItem))).scalars().all()


async def test_ingestion_normalization_shared_interpretation_and_duplicate_retry(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.auth import Device
    from app.models.evidence import EvidenceDocument
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.ingestion import ingest_log

    scripted_model(monkeypatch)
    session.add(mock_user)
    await session.flush()
    device = Device(id="incremental-ingestion", user_id=mock_user.id, api_key_hash="synthetic")
    session.add(device)
    await session.commit()
    payload = {"text": "test_parser FAILED", "timestamp": datetime.now(UTC).isoformat()}
    monkeypatch.setattr("app.workers.process.run_normalization", lambda *_args: [
        {"type": "accessibility", "data": payload},
    ])
    raw, created = await ingest_log(session, device.id, "com.lifelog.test", payload)
    assert created
    normalization = (await session.execute(select(ProcessingJob).where(
        ProcessingJob.stage == "normalization", ProcessingJob.target_id == raw.id,
    ))).scalars().one()
    await run_artifact_workflow_job(session, normalization)
    await session.commit()
    assert raw.processing_status == "done"
    await process_pending(session)
    observation = (await session.execute(select(Event))).scalars().one()
    assert (await session.execute(select(EvidenceDocument))).scalars().one().source_event_id == observation.id
    assert (await session.execute(select(MemoryClaim))).scalars().one().data["statement"] == "The parser test failed."
    assert (await session.execute(select(TimelineEntry))).scalars().one().evidence_event_ids == [str(observation.id)]
    replay, created = await ingest_log(session, device.id, "com.lifelog.test", payload)
    assert not created and replay.id == raw.id
    assert len((await session.execute(select(DirtyScope).where(
        DirtyScope.reason.startswith("incremental:"),
    ))).scalars().all()) == 1


@pytest.mark.asyncio
async def test_explicit_note_capture_matures_immediately_while_background_events_coalesce(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.note_reading import ensure_note_reading_job

    monkeypatch.setattr(settings, "INTELLIGENCE_QUIET_SECONDS", 60)
    when = datetime.now(UTC).replace(tzinfo=None, microsecond=0)

    # Background watcher event respects the 60s coalescing quiet period.
    await event(session, mock_user, when, "desktop_context", {"app": "Terminal", "text": "ls -la"})
    await session.flush()
    assert await queue_mature_scopes(session) == 0

    # Explicit user note capture accelerates the pending scope immediately.
    capture = Capture(user_id=mock_user.id, kind="note", text_content="Physics lab report due Friday", captured_at=when)
    session.add(capture)
    await session.flush()
    await ensure_note_reading_job(session, capture)
    await session.flush()
    assert await queue_mature_scopes(session) == 1
