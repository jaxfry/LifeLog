"""DY interpret call-count: batch/cache/dedupe, mock-only.

Scripted FunctionModel responses; nothing egresses. Walls asserted:
privacy scopes never merge, sensitive items withheld per capture and
never in the prompt, caps bind before the call, egress ledger rows
are per capture with a shared packet hash.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.auth import User
from app.models.captures import Capture, ProcessingJob
from app.models.intelligence import DirtyScope, MemoryReading
from app.models.ownership import AgentAuditEvent
from app.services.incremental import queue_mature_scopes, record_evidence_change, run_incremental_job

pytestmark = pytest.mark.integration

BASE = datetime(2027, 1, 4, 9, 0)


@pytest.fixture(autouse=True)
def dy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(settings, "INTELLIGENCE_QUIET_SECONDS", 0)
    monkeypatch.setattr(settings, "AI_DAILY_BUDGET_USD", None)
    monkeypatch.setattr(settings, "AI_MONTHLY_OPTIONAL_CEILING_CAD", None)
    monkeypatch.setattr(settings, "AI_BACKGROUND_DAILY_CAP_USD", None)
    monkeypatch.setattr(settings, "AI_PURPOSE_DAILY_CAP_INTERPRET_USD", None)
    monkeypatch.setattr("app.services.retrieval.embedding_with_fallback",
                        AsyncMock(side_effect=RuntimeError("lexical only")))


def scripted(monkeypatch: pytest.MonkeyPatch, provider: str = "test") -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages
                      if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        payload = json.loads(prompt)
        calls.append(payload)
        proposals = [{
            "span_id": item["span_id"],
            "observation": {"kind": "statement", "statement": item["text"],
                            "quote": item["text"], "confidence": 0.99},
        } for item in payload["evidence"]]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "Scripted", "proposals": proposals, "activities": [],
        })], usage=RequestUsage(input_tokens=100, output_tokens=20))

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), provider, "scripted"))
    return calls


async def add_capture(session: AsyncSession, owner: User, text: str,
                      when: datetime) -> Capture:
    capture = Capture(user_id=owner.id, kind="note", status="ready",
                      captured_at=when, text_content=text)
    session.add(capture)
    await session.flush()
    await record_evidence_change(session, owner=owner.id, kind="capture",
                                 identifier=capture.id, occurred_at=when)
    return capture


async def drain(session: AsyncSession) -> list[ProcessingJob]:
    await queue_mature_scopes(session)
    jobs = list((await session.execute(select(ProcessingJob).where(
        ProcessingJob.stage == "incremental_interpretation",
        ProcessingJob.status == "pending",
    ).order_by(ProcessingJob.created_at))).scalars())
    for job in jobs:
        await run_incremental_job(session, job)
    await session.commit()
    return jobs


async def egress_rows(session: AsyncSession, owner: User, action: str) -> list[AgentAuditEvent]:
    return list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner.id,
        AgentAuditEvent.action == action,
        AgentAuditEvent.target_type.in_(["capture", "incremental_interpretation"]),
    ))).scalars())


async def test_mature_scopes_coalesce_one_call_per_capture_ledger(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    calls = scripted(monkeypatch)
    session.add(mock_user)
    await session.flush()
    captures = [
        await add_capture(session, mock_user, f"Note number {index} about the parser.",
                          BASE + timedelta(hours=index * 3))
        for index in range(3)
    ]
    scopes = list((await session.execute(select(DirtyScope))).scalars())
    assert len(scopes) == 3  # three event-hour buckets before DY merging
    jobs = await drain(session)
    assert len(jobs) == 1
    assert jobs[0].output_refs["coverage"] == "processed"
    assert len(calls) == 1  # was 3 runs
    assert len(calls[0]["evidence"]) == 3
    # Grounding preserved per capture: one reading each, quote-grounded.
    readings = list((await session.execute(select(MemoryReading))).scalars())
    assert {row.capture_id for row in readings} == {c.id for c in captures}
    # Egress ledger per capture: 3 rows, one packet hash, batch_size 3.
    rows = await egress_rows(session, mock_user, "model_egress")
    assert len(rows) == 3
    assert {row.target_id for row in rows} == {str(c.id) for c in captures}
    assert len({row.detail["packet_hash"] for row in rows}) == 1
    assert all(row.detail["batch_size"] == 3 for row in rows)
    usages = list((await session.execute(select(AIUsage).where(
        AIUsage.operation == "incremental_interpretation"))).scalars())
    assert len(usages) == 1
    for capture in captures:
        await session.refresh(capture)
        assert capture.classification["reading"]["status"] == "completed"


async def test_privacy_scopes_never_merge(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.context import ContextLink, LifeArea, MemoryPolicy

    calls = scripted(monkeypatch)
    session.add(mock_user)
    area = LifeArea(user_id=mock_user.id, slug="health", name="Health")
    session.add(area)
    await session.flush()
    restricted = Capture(user_id=mock_user.id, kind="note", status="ready",
                         captured_at=BASE, text_content="Restricted area evidence.")
    session.add(restricted)
    await session.flush()
    session.add_all([
        ContextLink(life_area_id=area.id, target_type="capture", target_id=restricted.id),
        MemoryPolicy(user_id=mock_user.id, target_type="capture",
                     target_id=restricted.id, visibility="selected_areas",
                     allowed_area_ids=[str(area.id)]),
    ])
    await session.flush()
    await record_evidence_change(session, owner=mock_user.id, kind="capture",
                                 identifier=restricted.id, occurred_at=BASE)
    await add_capture(session, mock_user, "Public parser note.",
                      BASE + timedelta(hours=2))
    jobs = await drain(session)
    assert len(jobs) == 2
    assert len(calls) == 2
    assert all(not ("Restricted area" in json.dumps(call)
                    and "Public parser" in json.dumps(call)) for call in calls)


async def test_identical_content_cache_skips_call_and_egress(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    calls = scripted(monkeypatch)
    session.add(mock_user)
    await session.flush()
    await add_capture(session, mock_user, "I need to finish the Atlas parser.", BASE)
    await drain(session)
    assert len(calls) == 1
    egress_before = len(await egress_rows(session, mock_user, "model_egress"))
    # Duplicate ingestion: new capture row, same text, same occurrence.
    duplicate = await add_capture(
        session, mock_user, "I need to finish the Atlas parser.", BASE)
    jobs = await drain(session)
    assert len(calls) == 1  # zero new calls
    assert jobs[-1].output_refs["coverage"] == "cached"
    assert jobs[-1].output_refs["requests"] == 0
    assert len(await egress_rows(session, mock_user, "model_egress")) == egress_before
    await session.refresh(duplicate)
    assert duplicate.classification["reading"]["status"] == "completed"
    # Same words, different day: a new occurrence, must re-read.
    await add_capture(session, mock_user, "I need to finish the Atlas parser.",
                      BASE + timedelta(days=1))
    await drain(session)
    assert len(calls) == 2


async def test_already_interpreted_subset_is_noop(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    calls = scripted(monkeypatch)
    session.add(mock_user)
    await session.flush()
    first = await add_capture(session, mock_user, "First batch note.", BASE)
    await add_capture(session, mock_user, "Second batch note.",
                      BASE + timedelta(hours=1))
    await drain(session)
    assert len(calls) == 1
    primary = (await session.execute(select(DirtyScope).where(
        DirtyScope.status == "resolved"))).scalars().first()
    # Recovery re-queues one already-covered source on its own.
    scope = DirtyScope(
        owner_user_id=mock_user.id, reason=primary.reason,
        dependency_hash="dy-noop-test", status="queued",
        source_refs=[{"type": "capture", "id": str(first.id),
                      "occurred_at": BASE.isoformat(), "area_id": None}],
        occurred_from=BASE, occurred_until=BASE,
        quiet_until=datetime.now(UTC).replace(tzinfo=None))
    session.add(scope)
    await session.flush()
    job = ProcessingJob(target_type="dirty_scope", target_id=scope.id,
                        stage="incremental_interpretation", status="pending",
                        processor="core.incremental_interpretation",
                        processor_version="5", output_refs={})
    session.add(job)
    await session.flush()
    await run_incremental_job(session, job)
    await session.commit()
    assert len(calls) == 1
    assert job.output_refs["coverage"] == "already_interpreted"
    assert scope.status == "resolved"


async def test_sensitive_item_withheld_batch_proceeds_without_it(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    calls = scripted(monkeypatch, provider="fireworks")
    session.add(mock_user)
    await session.flush()
    normal = await add_capture(session, mock_user, "Parser progress note.", BASE)
    sensitive = await add_capture(
        session, mock_user,
        "My therapist said my anxiety medication dose changes Friday.",
        BASE + timedelta(hours=2))
    jobs = await drain(session)
    assert len(jobs) == 1
    assert len(calls) == 1
    assert "therapist" not in json.dumps(calls[0])  # never egress
    assert jobs[0].output_refs["coverage"] == "incomplete"
    assert jobs[0].output_refs["withheld_items"] == 1
    withheld = await egress_rows(session, mock_user, "model_withheld")
    assert len(withheld) == 1
    assert withheld[0].target_id == str(sensitive.id)
    assert withheld[0].detail["sensitive_categories"] == ["health"]
    egress = await egress_rows(session, mock_user, "model_egress")
    assert [row.target_id for row in egress] == [str(normal.id)]
    assert egress[0].detail["batch_size"] == 1
    await session.refresh(normal)
    await session.refresh(sensitive)
    assert normal.classification["reading"]["status"] == "completed"
    assert sensitive.classification["reading"]["status"] == "withheld"


async def test_cap_refuses_batch_before_call_or_egress(
        session: AsyncSession, mock_user: User,
        monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.cost_controls import DailyBudgetReached

    calls = scripted(monkeypatch)
    session.add(mock_user)
    await session.flush()
    await add_capture(session, mock_user, "Capped note one.", BASE)
    await add_capture(session, mock_user, "Capped note two.",
                      BASE + timedelta(hours=3))

    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise DailyBudgetReached("purpose_daily:interpret")

    monkeypatch.setattr("app.services.ai.ensure_ai_budget", refuse)
    jobs = await drain(session)
    assert len(jobs) == 1  # coalesced, then cap-deferred as one batch
    assert calls == []
    assert await egress_rows(session, mock_user, "model_egress") == []
    assert jobs[0].status == "pending"
    assert jobs[0].output_refs["reason"] == "budget_cap:purpose_daily:interpret"
    scope = (await session.execute(select(DirtyScope).where(
        DirtyScope.status == "queued"))).scalars().one()
    assert len(scope.source_refs) == 2  # obligation preserved whole
