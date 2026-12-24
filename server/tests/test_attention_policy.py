"""Minimal shared attention policy for passive memory discoveries."""

import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.school import AcademicWork  # noqa: F401  (registers school tables for test DB cleanup)
from app.services.attention import (
    AttentionFinding,
    get_attention_settings,
    set_attention_settings,
    surface_discovery,
)
from app.services.note_reading import read_note
from tests.reader_fixtures import existing_capture_task


def _observation(
    kind: str,
    statement: str,
    quote: str,
    *,
    confidence: float = 0.9,
    consequence: str = "none",
    value: dict | None = None,
    relation: str = "unrelated",
    time_expression: str | None = None,
) -> dict:
    return {
        "kind": kind,
        "statement": statement,
        "quote": quote,
        "modality": "asserted",
        "attribution": None,
        "confidence": confidence,
        "polarity": "positive",
        "consequence": consequence,
        "requires_review": consequence in {"medium", "high"},
        "time_expression": time_expression,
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


async def _capture(
    session: AsyncSession,
    owner: User,
    text: str,
    *,
    captured_at: datetime = datetime(2026, 10, 20, 9, 0),
) -> Capture:
    capture = Capture(
        user_id=owner.id,
        kind="note",
        text_content=text,
        captured_at=captured_at,
        timezone="America/Vancouver",
        status="ready",
    )
    session.add(capture)
    await session.commit()
    await session.refresh(capture)
    return capture


@pytest.mark.integration
async def test_ordinary_interest_is_retrievable_without_an_interruption(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "I'm getting interested in astronomy and star photography."
    capture = await _capture(session, mock_user, text)
    monkeypatch.setattr("app.services.note_reading.call_llm", _fake_llm({
        "summary": "An astronomy interest.",
        "observations": [
            _observation(
                "preference",
                "The user is interested in astronomy and star photography.",
                text,
            )
        ],
        "coverage": {"complete": True},
    }))
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)

    reading = await read_note(session, capture)
    await session.commit()

    assert reading.observations
    assert (
        await session.execute(
            select(MemoryClaim).where(MemoryClaim.owner_user_id == mock_user.id)
        )
    ).scalars().all()
    assert not (await session.execute(select(Notification))).scalars().all()
    assert not (await session.execute(select(ReviewItem))).scalars().all()


@pytest.mark.integration
async def test_uncertain_contradiction_does_not_create_a_notification(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = await _capture(session, mock_user, "The chemistry test is Tuesday.")
    monkeypatch.setattr("app.services.note_reading.call_llm", _fake_llm({
        "summary": "The test is Tuesday.",
        "observations": [
            _observation("statement", "The chemistry test is Tuesday.", "The chemistry test is Tuesday.")
        ],
        "coverage": {"complete": True},
    }))
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    first_reading = await read_note(session, first)
    await session.commit()

    second = await _capture(
        session,
        mock_user,
        "Actually, maybe the chemistry test is Wednesday?",
        captured_at=datetime(2026, 10, 20, 20, 0),
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", _fake_llm({
        "summary": "An uncertain correction.",
        "observations": [
            {
                **_observation(
                    "contradiction",
                    "The chemistry test may be Wednesday.",
                    "Actually, maybe the chemistry test is Wednesday?",
                    confidence=0.5,
                    consequence="high",
                ),
                "relation": "contradicts",
                "related_reading_id": str(first_reading.id),
                "related_observation_index": 0,
            }
        ],
        "coverage": {"complete": True},
    }))
    second_reading = await read_note(session, second)
    await session.commit()

    assert second_reading.observations
    assert (await session.execute(select(ReviewItem))).scalars().all()
    assert not (await session.execute(select(Notification))).scalars().all()


@pytest.mark.integration
async def test_verified_consequential_change_surfaces_under_interrupt_policy(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = await _capture(session, mock_user, "Chemistry lab is due Friday.")
    await existing_capture_task(session, original, "Chemistry lab", "Friday")
    await session.commit()
    commitment = (await session.execute(select(Commitment))).scalars().one()

    monkeypatch.setattr("app.services.note_reading.call_llm", _fake_llm({
        "summary": "The lab is due Friday.",
        "observations": [
            _observation(
                "commitment",
                "The chemistry lab is due Friday.",
                "Chemistry lab is due Friday.",
                value={"commitment_title": "Chemistry lab"},
            )
        ],
        "coverage": {"complete": True},
    }))
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    first_reading = await read_note(session, original)
    await session.commit()

    correction = await _capture(
        session,
        mock_user,
        "Actually, the chemistry lab is due Monday.",
        captured_at=datetime(2026, 10, 20, 20, 0),
    )
    monkeypatch.setattr("app.services.note_reading.call_llm", _fake_llm({
        "summary": "The user corrected the deadline.",
        "observations": [
            {
                **_observation(
                    "correction",
                    "The chemistry lab is due Monday.",
                    "Actually, the chemistry lab is due Monday.",
                    confidence=0.95,
                    consequence="high",
                    value={"commitment_title": "chemistry lab"},
                    relation="corrects",
                    time_expression="Monday",
                ),
                "related_reading_id": str(first_reading.id),
                "related_observation_index": 0,
            }
        ],
        "coverage": {"complete": True},
    }))
    await read_note(session, correction)
    await session.commit()

    await session.refresh(commitment)
    notifications = (
        await session.execute(
            select(Notification).where(Notification.kind == "attention_consequence")
        )
    ).scalars().all()
    assert len(notifications) == 1
    assert notifications[0].status == "pending"
    assert "chemistry" in notifications[0].title.casefold()


@pytest.mark.integration
async def test_off_policy_keeps_explicit_reminders_and_suppresses_discoveries(
    session: AsyncSession,
    mock_user: User,
) -> None:
    await set_attention_settings(session, mock_user.id, level="off")
    await session.commit()

    note = await _capture(session, mock_user, "Remember to renew passport due tomorrow.")
    from app.services.incremental import record_evidence_change
    from tests.reader_fixtures import obligation, read_batch

    await record_evidence_change(session, immediate=True, owner=mock_user.id, kind="capture", identifier=note.id,
                                 occurred_at=note.captured_at)
    await read_batch(session, obligation(note.text_content, "Renew passport", "tomorrow", remind=True))
    await session.commit()
    reminders = (
        await session.execute(select(Notification).where(Notification.kind.in_(["reminder", "commitment_due"])))
    ).scalars().all()
    assert reminders

    claim = MemoryClaim(
        owner_user_id=mock_user.id,
        kind="commitment",
        predicate="scheduled_for",
        value={"title": "Renew passport"},
        interpretation_confidence=0.95,
        evidence_authority=1.0,
        authority_class="direct_user",
        conclusion_confidence=0.95,
        quality_score=0.95,
        reconciliation_status="accepted",
        extractor="core.note_reader",
        extraction_version=2,
        ontology_version="1",
        derivation_key=uuid.uuid4().hex,
        data={"statement": "Renew passport", "correction_applied": True, "consequence": "high"},
    )
    session.add(claim)
    await session.flush()
    result = await surface_discovery(
        session,
        owner_user_id=mock_user.id,
        finding=AttentionFinding(
            title="LifeLog updated: Renew passport",
            summary="The passport deadline changed.",
            source_type="memory_claim",
            source_id=claim.id,
            consequential=True,
            verified=True,
            confidence=0.95,
        ),
    )
    assert result is None
    assert (
        await session.execute(select(Notification).where(Notification.kind.in_(["reminder", "commitment_due"])))
    ).scalars().all()


@pytest.mark.integration
async def test_digest_collects_quiet_findings_into_one_notification(
    session: AsyncSession,
    mock_user: User,
) -> None:
    await set_attention_settings(session, mock_user.id, level="digest", digest_hour=18)
    await session.commit()

    findings = []
    for text in ("The test may be Tuesday.", "The lab may be Friday."):
        claim = MemoryClaim(
            owner_user_id=mock_user.id,
            kind="classification",
            predicate="reading.statement",
            value={"statement": text},
            interpretation_confidence=0.8,
            evidence_authority=1.0,
            authority_class="direct_user",
            conclusion_confidence=0.8,
            quality_score=0.8,
            reconciliation_status="accepted",
            extractor="core.note_reader",
            extraction_version=2,
            ontology_version="1",
            derivation_key=uuid.uuid4().hex,
            data={"statement": text},
        )
        session.add(claim)
        await session.flush()
        findings.append(claim)

    for claim in findings:
        await surface_discovery(
            session,
            owner_user_id=mock_user.id,
            finding=AttentionFinding(
                title="Conflicting memory",
                summary=claim.data["statement"],
                source_type="memory_claim",
                source_id=claim.id,
                consequential=False,
                verified=False,
                confidence=0.5,
            ),
        )
    await session.commit()

    digests = (
        await session.execute(select(Notification).where(Notification.kind == "memory_digest"))
    ).scalars().all()
    assert len(digests) == 1
    assert len(digests[0].payload["items"]) == 2
    assert digests[0].status == "pending"


@pytest.mark.integration
async def test_digest_delivery_windows_and_policy_changes(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime

    from app.services.attention import AttentionSettings, _digest_notification

    monkeypatch.setattr("app.services.attention._now", lambda: datetime(2026, 10, 20, 17))
    finding = AttentionFinding(title="Update", summary=None, source_type="memory_claim", source_id=uuid.uuid4())
    first = await _digest_notification(session, mock_user.id, AttentionSettings(level="digest"), finding)
    first.status = "delivered"
    session.add(first)
    await session.flush()
    retry = await _digest_notification(session, mock_user.id, AttentionSettings(level="digest"), finding)
    assert retry.status == "delivered"

    monkeypatch.setattr("app.services.attention._now", lambda: datetime(2026, 10, 20, 19))
    following = await _digest_notification(session, mock_user.id, AttentionSettings(level="digest"), finding)
    assert following.id != first.id
    assert following.scheduled_for == datetime(2026, 10, 21, 18)
    monkeypatch.setattr("app.services.attention._now", lambda: datetime(2026, 10, 21, 10))
    morning = await _digest_notification(session, mock_user.id, AttentionSettings(level="digest"), finding)
    assert morning.id == following.id
    await set_attention_settings(session, mock_user.id, level="off")
    assert following.status == "cancelled"
    assert first.status == "delivered"


@pytest.mark.integration
async def test_private_and_retracted_conversation_claims_never_surface(
    session: AsyncSession,
    mock_user: User,
) -> None:
    await set_attention_settings(session, mock_user.id, level="interrupt_for_consequences")
    await session.commit()

    for mode, retracted in (("private", False), ("contribute", True)):
        conversation = Conversation(
            owner_user_id=mock_user.id,
            timezone="America/Vancouver",
            memory_mode=mode,
        )
        session.add(conversation)
        await session.flush()
        turn = ConversationTurn(
            conversation_id=conversation.id,
            request_id=uuid.uuid4().hex,
            role="user",
            content="A private detail.",
            status="completed",
            retracted_at=datetime.now(UTC).replace(tzinfo=None) if retracted else None,
        )
        session.add(turn)
        await session.flush()
        claim = MemoryClaim(
            owner_user_id=mock_user.id,
            kind="commitment",
            predicate="scheduled_for",
            value={"title": "Private detail"},
            interpretation_confidence=0.95,
            evidence_authority=1.0,
            authority_class="direct_user",
            conclusion_confidence=0.95,
            quality_score=0.95,
            reconciliation_status="accepted",
            extractor="core.note_reader",
            extraction_version=2,
            ontology_version="1",
            derivation_key=uuid.uuid4().hex,
            data={
                "statement": "A private detail.",
                "source_type": "conversation_turn",
                "source_id": str(turn.id),
                "projection_allowed": False,
            },
        )
        session.add(claim)
        await session.flush()
        result = await surface_discovery(
            session,
            owner_user_id=mock_user.id,
            finding=AttentionFinding(
                title="Should not surface",
                summary="A private detail.",
                source_type="memory_claim",
                source_id=claim.id,
                consequential=True,
                verified=True,
                confidence=0.95,
            ),
        )
        assert result is None


@pytest.mark.integration
async def test_attention_policy_http_is_owner_scoped(
    session: AsyncSession,
    async_client,
    mock_user: User,
) -> None:
    default = await async_client.get("/api/v1/attention/policy")
    assert default.status_code == 200
    assert default.json()["level"] == "interrupt_for_consequences"

    changed = await async_client.put(
        "/api/v1/attention/policy", json={"level": "digest", "digest_hour": 17}
    )
    assert changed.status_code == 200
    assert changed.json()["level"] == "digest"
    assert changed.json()["digest_hour"] == 17

    settings = await get_attention_settings(session, mock_user.id)
    assert settings.level == "digest"
    assert settings.digest_hour == 17

    other = User(username="attention-other", hashed_password="x")
    session.add(other)
    await session.commit()
    other_settings = await get_attention_settings(session, other.id)
    assert other_settings.level == "interrupt_for_consequences"


@pytest.mark.integration
async def test_private_mode_scrubs_pending_digest_of_conversation_finding(
    session: AsyncSession,
    mock_user: User,
) -> None:
    from app.services.conversation_memory import set_conversation_memory_mode

    await set_attention_settings(session, mock_user.id, level="digest")
    conversation = Conversation(
        owner_user_id=mock_user.id,
        timezone="America/Vancouver",
        memory_mode="contribute",
    )
    session.add(conversation)
    await session.flush()
    turn = ConversationTurn(
        conversation_id=conversation.id,
        request_id=uuid.uuid4().hex,
        role="user",
        content="A private detail.",
        status="completed",
    )
    session.add(turn)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=mock_user.id,
        kind="classification",
        predicate="reading.statement",
        value={"statement": "A private detail."},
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
            "statement": "A private detail.",
            "source_type": "conversation_turn",
            "source_id": str(turn.id),
        },
    )
    session.add(claim)
    await session.flush()
    await surface_discovery(
        session,
        owner_user_id=mock_user.id,
        finding=AttentionFinding(
            title="A private detail",
            summary="A private detail.",
            source_type="memory_claim",
            source_id=claim.id,
            consequential=False,
            verified=False,
            confidence=0.9,
        ),
    )
    await session.commit()
    digest = (
        await session.execute(select(Notification).where(Notification.kind == "memory_digest"))
    ).scalars().one()
    assert digest.status == "pending"
    assert digest.payload["items"]

    await set_conversation_memory_mode(session, conversation, "private")
    await session.commit()
    await session.refresh(digest)
    assert digest.status == "cancelled"
    assert not digest.payload.get("items")
