import json
import uuid
from datetime import datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, ProcessingJob
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.intelligence import MemoryReading
from app.models.retrieval import SearchDocument
from app.models.school import AcademicWork  # noqa: F401  (registers school tables for test DB cleanup)
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.note_reading import (
    _chunk_text,
    ensure_note_reading_job,
    read_note,
)


def _observation(
    kind: str,
    statement: str,
    quote: str,
    *,
    modality: str = "asserted",
    confidence: float = 0.9,
    consequence: str = "none",
    requires_review: bool = False,
    attribution: str | None = None,
) -> dict:
    return {
        "kind": kind,
        "statement": statement,
        "quote": quote,
        "modality": modality,
        "attribution": attribution,
        "confidence": confidence,
        "consequence": consequence,
        "requires_review": requires_review,
        "time_expression": None,
        "entities": [],
        "value": {},
    }


def _fake_llm(*payloads: dict):
    calls: list[dict] = []

    async def fake(**kwargs):
        calls.append(kwargs)
        return json.dumps(payloads[min(len(calls) - 1, len(payloads) - 1)])

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


async def _capture(session: AsyncSession, owner: User, text: str) -> Capture:
    capture = Capture(
        user_id=owner.id,
        kind="note",
        text_content=text,
        captured_at=datetime(2026, 10, 20, 18, 30),
        timezone="America/Vancouver",
        status="ready",
    )
    session.add(capture)
    await session.commit()
    await session.refresh(capture)
    return capture


@pytest.mark.integration
@pytest.mark.parametrize("action", ["exclude", "erase"])
async def test_capture_privacy_removes_reading_and_claim_recall(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch, action: str,
) -> None:
    from app.models.evidence import EvidenceDocument
    from app.services.capture_privacy import erase_capture, exclude_capture_intake

    capture = await _capture(session, mock_user, "I like bridges.")
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.note_reading.call_llm", _fake_llm({
        "summary": "Likes bridges",
        "observations": [_observation("preference", "Likes bridges", "I like bridges.")],
    }))
    reading = await read_note(session, capture)
    await session.commit()
    claims = (await session.execute(select(MemoryClaim).where(
        MemoryClaim.data["reading_id"].as_string() == str(reading.id),
    ))).scalars().all()
    assert claims
    source_ids = [capture.id, reading.id, *[claim.id for claim in claims]]
    if action == "erase":
        await erase_capture(session, capture=capture, owner_user_id=mock_user.id)
    else:
        await exclude_capture_intake(session, capture)
    await session.commit()
    assert not (await session.execute(select(SearchDocument).where(
        SearchDocument.source_id.in_(source_ids), SearchDocument.is_superseded == False,
    ))).scalars().all()
    if action == "erase":
        assert not (await session.execute(select(MemoryReading).where(
            MemoryReading.id == reading.id,
        ))).scalars().all()
        assert not (await session.execute(select(EvidenceDocument).where(
            EvidenceDocument.capture_id == capture.id,
        ))).scalars().all()
    else:
        assert all(claim.invalidated_at is not None for claim in claims)


@pytest.mark.integration
async def test_ramble_yields_independent_observations_without_creating_tasks(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        "I saw a really interesting bridge today. It had this weird suspension design, and I wonder how it works. "
        "I keep finding these bridge designs fascinating. I think I want to build a model of one. "
        "I have a chemistry test Tuesday. No, wait, Wednesday. Actually, let me check. I don't know."
    )
    capture = await _capture(session, mock_user, text)
    fake = _fake_llm(
        {
            "summary": "The user noticed a bridge, expressed curiosity, and is uncertain about a chemistry test date.",
            "observations": [
                _observation(
                    "event",
                    "The user saw a bridge with an unusual suspension design.",
                    "I saw a really interesting bridge today. It had this weird suspension design",
                ),
                _observation(
                    "question",
                    "The user wonders how the bridge design works.",
                    "I wonder how it works.",
                    modality="uncertain",
                    confidence=0.85,
                ),
                _observation(
                    "preference",
                    "The user keeps finding bridge designs fascinating.",
                    "I keep finding these bridge designs fascinating.",
                ),
                _observation(
                    "intention",
                    "The user is considering building a model of a bridge.",
                    "I think I want to build a model of one.",
                    modality="planned",
                    confidence=0.8,
                ),
                _observation(
                    "statement",
                    "The user first said the chemistry test was Tuesday.",
                    "I have a chemistry test Tuesday.",
                    modality="uncertain",
                ),
                _observation(
                    "correction",
                    "The user corrected the chemistry test day to Wednesday, then withdrew certainty.",
                    "No, wait, Wednesday. Actually, let me check. I don't know.",
                    modality="uncertain",
                    confidence=0.9,
                    consequence="high",
                    requires_review=True,
                ),
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)

    reading = await read_note(session, capture)
    await session.commit()

    assert len(reading.observations) == 6
    assert {item["kind"] for item in reading.observations} == {
        "event",
        "question",
        "preference",
        "intention",
        "statement",
        "correction",
    }
    assert all(item["char_start"] >= 0 and item["char_end"] > item["char_start"] for item in reading.observations)
    assert capture.text_content == text
    assert not (await session.execute(select(Commitment))).scalars().all()
    review = (await session.execute(select(ReviewItem))).scalars().one()
    assert review.kind == "note_reading"
    assert review.source_id == reading.id
    assert capture.classification["reading"]["status"] == "completed"
    search = (
        await session.execute(
            select(SearchDocument).where(
                SearchDocument.source_type == "memory_reading",
                SearchDocument.source_id == reading.id,
            )
        )
    ).scalars().one()
    assert "bridge" in search.content.casefold()


@pytest.mark.integration
async def test_ungrounded_quotes_are_dropped_but_the_note_is_still_read(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "The sunset was lovely. I might read a book tonight."
    capture = await _capture(session, mock_user, text)
    fake = _fake_llm(
        {
            "summary": "A quiet evening.",
            "observations": [
                _observation("event", "The user saw a lovely sunset.", "The sunset was lovely."),
                _observation(
                    "intention",
                    "The user might read a book.",
                    "This sentence was never written by the user.",
                    modality="possible",
                    confidence=0.95,
                ),
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)

    reading = await read_note(session, capture)
    await session.commit()

    assert [item["kind"] for item in reading.observations] == ["event"]
    assert reading.observations[0]["quote"] == "The sunset was lovely."
    assert reading.coverage["dropped_ungrounded"] == 1
    assert capture.text_content == text


@pytest.mark.integration
async def test_long_note_is_chunked_instead_of_truncated(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentences = [
        f"Observation {index}: the workshop shelf has a labeled box number {index}."
        for index in range(1, 220)
    ]
    text = " ".join(sentences)
    chunks = _chunk_text(text)
    assert len(chunks) > 1
    capture = await _capture(session, mock_user, text)

    async def fake(**kwargs):
        chunk = json.loads(kwargs["user_prompt"])["text"]
        quote = chunk[: min(80, len(chunk))].strip()
        return json.dumps(
            {
                "summary": f"Read chunk {json.loads(kwargs['user_prompt'])['chunk']}.",
                "observations": [
                    _observation("statement", "The user described a workshop shelf.", quote)
                ],
                "coverage": {"complete": True},
            }
        )

    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)

    reading = await read_note(session, capture)
    await session.commit()

    assert reading.coverage["chunks"] == len(chunks)
    assert len(reading.observations) == len(chunks)
    assert "box number 219" in text
    assert any(
        "box number 219" in item["quote"] or "box number 2" in item["quote"]
        for item in reading.observations
    )
    assert all(
        text[item["char_start"] : item["char_end"]] == item["quote"]
        for item in reading.observations
    )
    assert capture.text_content == text


@pytest.mark.integration
async def test_reading_failure_leaves_original_preserved_and_retryable(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "A thought that must not be lost even if the reader is unavailable."
    capture = await _capture(session, mock_user, text)
    capture_id = capture.id
    captured_text = capture.text_content

    async def fail(**kwargs):
        raise RuntimeError("provider timed out")

    monkeypatch.setattr("app.services.note_reading.call_llm", fail)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)

    with pytest.raises(RuntimeError, match="provider timed out"):
        await read_note(session, capture)
    await session.rollback()

    preserved = await session.get(Capture, capture_id)
    assert preserved is not None
    assert preserved.text_content == captured_text
    assert preserved.status == "ready"
    assert not (
        await session.execute(select(MemoryReading).where(MemoryReading.source_id == capture_id))
    ).scalars().all()


@pytest.mark.integration
async def test_unconfigured_reader_marks_reading_unavailable_without_touching_note(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.core.config.settings.INCREMENTAL_INTELLIGENCE_ENABLED", False)
    text = "A preserved note with no extraction model configured."
    capture = await _capture(session, mock_user, text)
    job = await ensure_note_reading_job(session, capture)
    assert job is not None
    await session.commit()
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: False)

    await run_artifact_workflow_job(session, job)
    await session.commit()

    await session.refresh(job)
    await session.refresh(capture)
    assert job.status == "completed"
    assert job.output_refs["status"] == "unavailable"
    assert capture.status == "ready"
    assert capture.classification["reading"]["status"] == "unavailable"
    assert capture.text_content == text
    assert not (
        await session.execute(select(MemoryReading).where(MemoryReading.source_id == capture.id))
    ).scalars().all()


@pytest.mark.integration
async def test_acknowledged_correction_updates_prior_knowledge_without_rewriting_it(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_text = "The chemistry test is Tuesday."
    first_capture = await _capture(session, mock_user, first_text)
    first_fake = _fake_llm(
        {
            "summary": "The user has a chemistry test on Tuesday.",
            "observations": [
                _observation(
                    "statement",
                    "The chemistry test is on Tuesday.",
                    "The chemistry test is Tuesday.",
                    consequence="medium",
                )
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", first_fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    first_reading = await read_note(session, first_capture)
    await session.commit()
    prior_id = first_reading.id
    prior_statement = first_reading.observations[0]["statement"]
    prior_quote = first_reading.observations[0]["quote"]

    second_text = "Actually, the chemistry test is Wednesday, not Tuesday."
    second_capture = await _capture(session, mock_user, second_text)
    second_calls: list[dict] = []
    second_payload = {
        "summary": "The user corrected the chemistry test day to Wednesday.",
        "observations": [
            {
                **_observation(
                    "correction",
                    "The chemistry test is on Wednesday, correcting the earlier Tuesday statement.",
                    second_text,
                    modality="asserted",
                    confidence=0.95,
                    consequence="high",
                    requires_review=True,
                ),
                "relation": "corrects",
                "related_reading_id": str(prior_id),
                "related_observation_index": 0,
            }
        ],
        "coverage": {"complete": True},
    }

    async def second_llm(**kwargs):
        second_calls.append(kwargs)
        return json.dumps(second_payload)

    monkeypatch.setattr("app.services.note_reading.call_llm", second_llm)
    second_reading = await read_note(session, second_capture)
    await session.commit()

    assert second_reading.observations[0]["relation"] == "corrects"
    assert second_reading.observations[0]["related_reading_id"] == str(prior_id)
    assert second_reading.observations[0]["related_statement"] == prior_statement
    known_context = json.loads(second_calls[0]["user_prompt"])["known_context"]
    assert any(item["reading_id"] == str(prior_id) for item in known_context)

    claims = (
        await session.execute(
            select(MemoryClaim).where(MemoryClaim.owner_user_id == mock_user.id)
        )
    ).scalars().all()
    prior_claim = next(
        claim for claim in claims if claim.data.get("reading_id") == str(prior_id)
    )
    new_claim = next(
        claim
        for claim in claims
        if claim.data.get("reading_id") == str(second_reading.id)
    )
    assert prior_claim.reconciliation_status == "superseded"
    assert prior_claim.invalidated_at is not None
    assert new_claim.reconciliation_status == "accepted"
    assert new_claim.data["correction_applied"] is True
    assert new_claim.data["prior_claim_id"] == str(prior_claim.id)
    assert not (
        await session.execute(
            select(ReviewItem).where(ReviewItem.source_id == second_reading.id)
        )
    ).scalars().all()

    await session.refresh(first_reading)
    prior = first_reading.observations[0]
    assert prior["statement"] == prior_statement
    assert prior["quote"] == prior_quote
    assert prior["status"] == "corrected"
    assert prior["corrected_by_reading_id"] == str(second_reading.id)
    assert prior["corrected_by_claim_id"] == str(new_claim.id)
    assert prior["corrected_by_quote"] == second_text
    prior_search = (
        await session.execute(
            select(SearchDocument).where(
                SearchDocument.source_type == "memory_reading",
                SearchDocument.source_id == prior_id,
            )
        )
    ).scalars().one()
    assert "[corrected]" in prior_search.content


@pytest.mark.integration
async def test_private_prior_reading_is_not_used_as_context(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.context import set_policy

    first_capture = await _capture(session, mock_user, "A private detail about a friend.")
    first_fake = _fake_llm(
        {
            "summary": "A private detail.",
            "observations": [
                _observation(
                    "statement",
                    "The user shared a private detail about a friend.",
                    "A private detail about a friend.",
                )
            ],
            "coverage": {"complete": True},
        }
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", first_fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    first_reading = await read_note(session, first_capture)
    await set_policy(
        session,
        mock_user.id,
        "memory_reading",
        first_reading.id,
        visibility="private",
    )
    await session.commit()

    second_capture = await _capture(session, mock_user, "A separate ordinary note.")
    calls: list[dict] = []

    async def second_llm(**kwargs):
        calls.append(kwargs)
        return json.dumps(
            {
                "summary": "An ordinary note.",
                "observations": [
                    _observation(
                        "statement",
                        "The user wrote an ordinary note.",
                        "A separate ordinary note.",
                    )
                ],
                "coverage": {"complete": True},
            }
        )

    monkeypatch.setattr("app.services.note_reading.call_llm", second_llm)
    await read_note(session, second_capture)
    await session.commit()

    known_context = json.loads(calls[0]["user_prompt"])["known_context"]
    assert known_context == []


@pytest.mark.integration
async def test_note_endpoint_queues_optional_reading_without_delaying_preservation(
    async_client,
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.core.config.settings.INCREMENTAL_INTELLIGENCE_ENABLED", False)
    response = await async_client.post(
        "/api/v1/captures/notes",
        json={"text": "I want to remember this ordinary thought."},
    )
    assert response.status_code == 201, response.text
    detail = response.json()
    assert detail["capture"]["status"] == "ready"
    jobs = {job["stage"]: job for job in detail["jobs"]}
    assert "note_reading" in jobs
    assert jobs["note_reading"]["status"] in {"running", "pending"}

    reading_job = (
        await session.execute(select(ProcessingJob).where(ProcessingJob.stage == "note_reading"))
    ).scalars().one()
    assert reading_job.target_id == uuid.UUID(detail["capture"]["id"])
