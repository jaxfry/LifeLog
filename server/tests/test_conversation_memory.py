"""Conversation turns as memory, with privacy, retraction and deletion."""

import json
import uuid
from datetime import datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.captures import Capture, ProcessingJob
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, Notification
from app.models.intelligence import MemoryReading
from app.models.retrieval import SearchDocument
from app.models.school import AcademicWork  # noqa: F401  (registers school tables for test DB cleanup)
from app.services.assistant_context import begin_turn, delete_conversation, finish_turn
from app.services.conversation_memory import (
    ConversationReadingUnavailable,
    ensure_conversation_reading_job,
    read_conversation_turn,
    retract_conversation_turn,
    set_conversation_memory_mode,
)
from app.services.note_reading import read_note
from app.services.tools import execute_tool


def _observation(
    kind: str,
    statement: str,
    quote: str,
    *,
    modality: str = "asserted",
    confidence: float = 0.9,
    value: dict | None = None,
    relation: str = "unrelated",
) -> dict:
    return {
        "kind": kind,
        "statement": statement,
        "quote": quote,
        "modality": modality,
        "attribution": None,
        "confidence": confidence,
        "polarity": "positive",
        "consequence": "none",
        "requires_review": False,
        "time_expression": None,
        "entities": [],
        "value": value or {},
        "relation": relation,
    }


def _fake_llm(*payloads: dict):
    calls: list[dict] = []

    async def fake(**kwargs):
        calls.append(kwargs)
        return json.dumps(payloads[min(len(calls) - 1, len(payloads) - 1)])

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


async def _conversation(
    session: AsyncSession,
    owner: User,
    *,
    mode: str = "contribute",
    timezone: str = "America/Vancouver",
) -> Conversation:
    conversation = Conversation(
        owner_user_id=owner.id,
        timezone=timezone,
        memory_mode=mode,
    )
    session.add(conversation)
    await session.flush()
    return conversation


async def _turn(
    session: AsyncSession,
    conversation: Conversation,
    content: str,
    *,
    role: str = "user",
    status: str = "completed",
    request_id: str | None = None,
) -> ConversationTurn:
    turn = ConversationTurn(
        conversation_id=conversation.id,
        request_id=request_id or uuid.uuid4().hex,
        role=role,
        content=content,
        status=status,
    )
    session.add(turn)
    await session.flush()
    return turn


@pytest.mark.integration
async def test_user_turn_becomes_grounded_claim_without_tasks_or_interruptions(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "I need to renew my passport next month. "
        "Actually I might also build a little library shelf, but that's just an idea."
    )
    conversation = await _conversation(session, mock_user)
    turn = await _turn(session, conversation, text)
    assistant_turn = await _turn(session, conversation, "I can help with that.", role="assistant")
    fake = _fake_llm(
        {
            "summary": "A passport renewal and a tentative shelf idea.",
            "observations": [
                _observation(
                    "commitment",
                    "The user needs to renew a passport next month.",
                    "I need to renew my passport next month.",
                    modality="planned",
                    value={"commitment_title": "Renew passport"},
                ),
                _observation(
                    "idea",
                    "The user might build a library shelf.",
                    "Actually I might also build a little library shelf, but that's just an idea.",
                    modality="possible",
                ),
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)

    reading = await read_conversation_turn(session, conversation, turn)
    await session.commit()

    assert reading.source_type == "conversation_turn"
    assert reading.source_id == turn.id
    assert reading.capture_id is None
    assert len(reading.observations) == 2
    assert all(item["quote"] in text for item in reading.observations)
    claims = (
        await session.execute(
            select(MemoryClaim).where(MemoryClaim.owner_user_id == mock_user.id)
        )
    ).scalars().all()
    assert len(claims) == 2
    assert all(claim.data["source_type"] == "conversation_turn" for claim in claims)
    assert all(claim.data["projection_allowed"] is False for claim in claims)
    assert all(claim.data["review_allowed"] is False for claim in claims)
    spans = (await session.execute(select(EvidenceSpan))).scalars().all()
    # One full-message span plus one exact span per grounded observation.
    assert len(spans) == 3
    assert all(span.text in text for span in spans)

    # A commitment-shaped observation from conversation is evidence, not a task.
    assert not (await session.execute(select(Commitment))).scalars().all()
    assert not (await session.execute(select(ReviewItem))).scalars().all()
    assert not (await session.execute(select(Notification))).scalars().all()

    with pytest.raises(ConversationReadingUnavailable):
        await read_conversation_turn(session, conversation, assistant_turn)
    assert len(fake.calls) == 1


@pytest.mark.integration
async def test_private_conversation_is_excluded_from_extraction_jobs_and_recall(
    session: AsyncSession,
    mock_user: User,
) -> None:
    conversation = await _conversation(session, mock_user, mode="private")
    turn = await _turn(session, conversation, "Remember that my locker combination is 12-34-56.")
    assistant = await _turn(session, conversation, "Noted.", role="assistant")

    assert await ensure_conversation_reading_job(session, conversation, turn) is None
    with pytest.raises(ConversationReadingUnavailable):
        await read_conversation_turn(session, conversation, turn)
    assert not (
        await session.execute(
            select(ProcessingJob).where(ProcessingJob.stage == "conversation_reading")
        )
    ).scalars().all()

    result = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="search_conversations",
        arguments={"query": "locker combination"},
    )
    assert "error" not in result
    assert result["turns"] == []
    assert assistant.role == "assistant"


@pytest.mark.integration
async def test_switching_to_private_invalidates_existing_conversation_memory(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _conversation(session, mock_user)
    turn = await _turn(session, conversation, "I prefer morning study sessions.")
    fake = _fake_llm(
        {
            "summary": "A study preference.",
            "observations": [
                _observation(
                    "preference",
                    "The user prefers morning study sessions.",
                    "I prefer morning study sessions.",
                )
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    reading = await read_conversation_turn(session, conversation, turn)
    await session.commit()
    assert (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.data["reading_id"].as_string() == str(reading.id)
            )
        )
    ).scalars().all()

    await set_conversation_memory_mode(session, conversation, "private")
    await session.commit()
    await session.refresh(conversation)
    await session.refresh(turn)

    assert conversation.memory_mode == "private"
    assert turn.result["memory_status"] == "private"
    assert not (
        await session.execute(select(MemoryReading).where(MemoryReading.id == reading.id))
    ).scalars().all()
    assert not (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.data["reading_id"].as_string() == str(reading.id)
            )
        )
    ).scalars().all()
    assert not (
        await session.execute(
            select(SearchDocument).where(SearchDocument.source_id == reading.id)
        )
    ).scalars().all()
    assert not (
        await session.execute(
            select(EvidenceDocument).where(
                EvidenceDocument.parser == "conversation_turn"
            )
        )
    ).scalars().all()


@pytest.mark.integration
async def test_retraction_invalidates_only_that_turn_and_preserves_independent_note_evidence(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note_text = "The chemistry lab is due Friday."
    note = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content=note_text,
        captured_at=datetime(2026, 10, 20, 9, 0),
        timezone="America/Vancouver",
        status="ready",
    )
    session.add(note)
    await session.commit()
    note_fake = _fake_llm(
        {
            "summary": "The chemistry lab is due Friday.",
            "observations": [
                _observation(
                    "commitment",
                    "The chemistry lab is due Friday.",
                    note_text,
                    value={"commitment_title": "Chemistry lab"},
                )
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", note_fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    note_reading = await read_note(session, note)
    await session.commit()

    conversation = await _conversation(session, mock_user)
    first = await _turn(session, conversation, "My locker is by the gym.")
    second = await _turn(session, conversation, "I want to visit the observatory.")
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    conversation_fake = _fake_llm(
        {
            "summary": "A location.",
            "observations": [
                _observation("state", "The user's locker is by the gym.", "My locker is by the gym."),
            ],
            "coverage": {"complete": True},
        },
        {
            "summary": "An intention.",
            "observations": [
                _observation(
                    "intention",
                    "The user wants to visit the observatory.",
                    "I want to visit the observatory.",
                    modality="planned",
                ),
            ],
            "coverage": {"complete": True},
        },
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", conversation_fake)
    first_reading = await read_conversation_turn(session, conversation, first)
    second_reading = await read_conversation_turn(session, conversation, second)
    await session.commit()

    await retract_conversation_turn(session, conversation, first)
    await session.commit()

    assert (await session.get(MemoryReading, first_reading.id)) is None
    assert (await session.get(MemoryReading, second_reading.id)) is not None
    assert (await session.get(MemoryReading, note_reading.id)) is not None
    assert await session.get(ConversationTurn, first.id) is not None
    assert (await session.get(ConversationTurn, first.id)).retracted_at is not None
    note_claims = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.data["reading_id"].as_string() == str(note_reading.id)
            )
        )
    ).scalars().all()
    assert note_claims

    result = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="search_conversations",
        arguments={"query": "locker"},
    )
    assert result["turns"] == []


@pytest.mark.integration
async def test_deleting_conversation_removes_derived_memory_but_not_the_note(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    note_text = "My passport expires in 2030."
    note = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content=note_text,
        captured_at=datetime(2026, 10, 20, 9, 0),
        timezone="America/Vancouver",
        status="ready",
    )
    session.add(note)
    await session.commit()
    monkeypatch.setattr("app.services.note_reading.call_llm", _fake_llm({
        "summary": "A passport fact.",
        "observations": [
            _observation("fact", "The passport expires in 2030.", note_text)
        ],
        "coverage": {"complete": True},
    }))
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    note_reading = await read_note(session, note)
    await session.commit()

    conversation = await _conversation(session, mock_user)
    turn = await _turn(session, conversation, "I keep my passport in the desk drawer.")
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.note_reading.call_llm", _fake_llm({
        "summary": "A passport location.",
        "observations": [
            _observation(
                "fact",
                "The user keeps the passport in the desk drawer.",
                "I keep my passport in the desk drawer.",
            )
        ],
        "coverage": {"complete": True},
    }))
    conversation_reading = await read_conversation_turn(session, conversation, turn)
    await session.commit()

    await delete_conversation(session, conversation)
    await session.commit()

    assert (await session.get(Conversation, conversation.id)) is None
    assert (await session.get(MemoryReading, conversation_reading.id)) is None
    assert (await session.get(MemoryReading, note_reading.id)) is not None
    assert (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.data["reading_id"].as_string() == str(note_reading.id)
            )
        )
    ).scalars().all()


@pytest.mark.integration
async def test_finish_turn_queues_reading_only_for_contribute_conversations(
    session: AsyncSession,
    mock_user: User,
) -> None:
    private, private_turn, _ = await begin_turn(
        session,
        owner_user_id=mock_user.id,
        area_id=None,
        conversation_id=None,
        request_id="private-request",
        message="A private thought.",
        memory_mode="private",
    )
    await finish_turn(session, private, private_turn, {"response": "Noted."})
    assert not (
        await session.execute(
            select(ProcessingJob).where(
                ProcessingJob.target_type == "conversation_turn",
                ProcessingJob.target_id == private_turn.id,
            )
        )
    ).scalars().all()

    contribute, contribute_turn, _ = await begin_turn(
        session,
        owner_user_id=mock_user.id,
        area_id=None,
        conversation_id=None,
        request_id="contribute-request",
        message="I want to learn electronics.",
        memory_mode="contribute",
    )
    await finish_turn(session, contribute, contribute_turn, {"response": "That sounds useful."})
    job = (
        await session.execute(
            select(ProcessingJob).where(
                ProcessingJob.target_type == "conversation_turn",
                ProcessingJob.target_id == contribute_turn.id,
                ProcessingJob.stage == "conversation_reading",
            )
        )
    ).scalars().one()
    assert job.status in {"pending", "running"}


@pytest.mark.integration
async def test_conversation_reading_job_is_durable_and_idempotent(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.artifact_workflow import run_artifact_workflow_job

    conversation = await _conversation(session, mock_user)
    turn = await _turn(session, conversation, "I want to learn electronics.")
    fake = _fake_llm(
        {
            "summary": "An interest in electronics.",
            "observations": [
                _observation(
                    "preference",
                    "The user wants to learn electronics.",
                    "I want to learn electronics.",
                )
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)

    job = await ensure_conversation_reading_job(session, conversation, turn)
    assert job is not None
    await run_artifact_workflow_job(session, job)
    await session.commit()

    assert job.status == "completed"
    reading = await session.get(MemoryReading, uuid.UUID(job.output_refs["reading_id"]))
    assert reading is not None
    repeated = await read_conversation_turn(session, conversation, turn)
    assert repeated.id == reading.id
    assert len(fake.calls) == 1


@pytest.mark.integration
async def test_contribute_mode_after_private_queues_existing_user_turns(
    session: AsyncSession,
    mock_user: User,
) -> None:
    conversation = await _conversation(session, mock_user, mode="private")
    turn = await _turn(session, conversation, "I want to learn electronics.")

    await set_conversation_memory_mode(session, conversation, "contribute")
    await session.commit()

    job = (
        await session.execute(
            select(ProcessingJob).where(
                ProcessingJob.target_type == "conversation_turn",
                ProcessingJob.target_id == turn.id,
                ProcessingJob.stage == "conversation_reading",
            )
        )
    ).scalars().one()
    assert job.status in {"pending", "running"}


@pytest.mark.integration
async def test_conversation_correction_cannot_mutate_a_note_commitment(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.reader_fixtures import existing_capture_task

    note_text = "Chemistry lab is due Friday."
    note = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content=note_text,
        captured_at=datetime(2026, 10, 20, 9, 0),
        timezone="America/Vancouver",
        status="ready",
    )
    session.add(note)
    await session.commit()
    await existing_capture_task(session, note, "Chemistry lab", "Friday")
    await session.commit()
    commitment = (await session.execute(select(Commitment))).scalars().one()
    original_due = commitment.due_at

    note_fake = _fake_llm(
        {
            "summary": "The chemistry lab is due Friday.",
            "observations": [
                _observation(
                    "commitment",
                    "The chemistry lab is due Friday.",
                    note_text,
                    value={"commitment_title": "Chemistry lab"},
                )
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", note_fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    first_reading = await read_note(session, note)
    await session.commit()

    conversation = await _conversation(session, mock_user)
    turn = await _turn(session, conversation, "Actually the chemistry lab is due Monday.")
    correction_fake = _fake_llm(
        {
            "summary": "A reported correction.",
            "observations": [
                {
                    **_observation(
                        "correction",
                        "The chemistry lab is due Monday.",
                        "Actually the chemistry lab is due Monday.",
                        confidence=0.95,
                    ),
                    "relation": "corrects",
                    "related_reading_id": str(first_reading.id),
                    "related_observation_index": 0,
                }
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", correction_fake)
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    conversation_reading = await read_conversation_turn(session, conversation, turn)
    await session.commit()

    await session.refresh(commitment)
    assert commitment.due_at == original_due
    claim = next(
        claim
        for claim in (
            await session.execute(
                select(MemoryClaim).where(MemoryClaim.owner_user_id == mock_user.id)
            )
        ).scalars()
        if claim.data.get("reading_id") == str(conversation_reading.id)
    )
    assert claim.reconciliation_status == "conflicting"
    assert claim.data["correction_applied"] is False
    assert claim.data["state_change_suppressed"] is True
    assert not (await session.execute(select(ReviewItem))).scalars().all()


@pytest.mark.integration
async def test_conversation_memory_controls_are_owner_scoped_http_endpoints(
    session: AsyncSession,
    async_client,
    mock_user: User,
) -> None:
    conversation = await _conversation(session, mock_user)
    turn = await _turn(session, conversation, "A private thought.")
    await session.commit()

    changed = await async_client.patch(
        f"/api/v1/assistant/conversations/{conversation.id}/memory",
        json={"mode": "private"},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["memory_mode"] == "private"

    listed = await async_client.get("/api/v1/assistant/conversations")
    assert listed.status_code == 200
    assert listed.json()[0]["memory_mode"] == "private"

    retracted = await async_client.post(
        f"/api/v1/assistant/conversations/{conversation.id}/turns/{turn.id}/retract"
    )
    assert retracted.status_code == 204, retracted.text

    other = User(username="other-conversation-owner", hashed_password="x")
    session.add(other)
    await session.flush()
    other_conversation = await _conversation(session, other)
    await session.commit()
    denied = await async_client.patch(
        f"/api/v1/assistant/conversations/{other_conversation.id}/memory",
        json={"mode": "private"},
    )
    assert denied.status_code == 404


@pytest.mark.integration
async def test_quick_intake_never_links_a_conversation_claim_to_a_new_task(
    session: AsyncSession,
    mock_user: User,
) -> None:
    from tests.reader_fixtures import existing_capture_task

    conversation = await _conversation(session, mock_user)
    claim = MemoryClaim(
        owner_user_id=mock_user.id,
        kind="commitment",
        predicate="scheduled_for",
        value={"title": "Renew passport"},
        extraction_confidence=0.9,
        interpretation_confidence=0.9,
        evidence_authority=1.0,
        authority_class="direct_user",
        conclusion_confidence=0.9,
        quality_score=0.9,
        reconciliation_status="accepted",
        extractor="core.note_reader",
        extraction_version=2,
        ontology_version="1",
        derivation_key=uuid.uuid4().hex,
        data={
            "reading_id": str(uuid.uuid4()),
            "statement": "The user needs to renew a passport next month.",
            "commitment_title": "Renew passport",
            "projection_allowed": False,
            "source_type": "conversation_turn",
            "conversation_id": str(conversation.id),
        },
    )
    session.add(claim)
    await session.flush()

    note = Capture(
        user_id=mock_user.id,
        kind="note",
        text_content="Renew passport due tomorrow.",
        captured_at=datetime(2026, 10, 20, 9, 0),
        timezone="America/Vancouver",
        status="ready",
    )
    session.add(note)
    await session.commit()
    await existing_capture_task(session, note, "Renew passport", "tomorrow")
    await session.commit()

    commitment = (await session.execute(select(Commitment))).scalars().one()
    await session.refresh(claim)
    assert claim.canonical_target_id is None
    assert claim.canonical_target_type is None
    assert commitment.title == "Renew passport"
