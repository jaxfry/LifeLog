"""Prove grounded situation storage and recall, separately from model quality."""

import json
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import EntityMention, MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.intelligence import MemoryReading
from app.models.kernel import Entity
from app.services.conversation_memory import read_conversation_turn, set_conversation_memory_mode
from app.services.entity_resolution import _propose_similar_candidates
from app.services.note_reading import ReadingObservation, _grounded_observation, _known_context, read_note
from app.services.retrieval import upsert_search_document
from app.services.tools import execute_tool


def observation(quote: str, name: str, *, gap: str | None = None, mode: str = "unknown") -> dict:
    return {
        "kind": "state", "statement": quote, "quote": quote, "confidence": 0.95,
        "subject": {"name": name, "type": "document", "quote": quote, "context": "AP Physics"},
        "information_gap": {"question": gap, "quote": quote, "resolution_mode": mode,
                            "affects": [name]} if gap else None,
    }


def reader(monkeypatch: pytest.MonkeyPatch, observations: list[dict]) -> list[dict]:
    calls: list[dict] = []

    async def fake(**kwargs: object) -> str:
        calls.append(kwargs)
        return json.dumps({"summary": "School situation", "observations": observations})

    monkeypatch.setattr("app.services.note_reading.call_llm", fake)
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.conversation_memory.extraction_configured", lambda: True)
    return calls


async def note(
    session: AsyncSession, user: User, text: str, *, captured_at: datetime = datetime(2026, 10, 24, 12),
) -> MemoryReading:
    capture = Capture(user_id=user.id, kind="note", text_content=text,
                      captured_at=captured_at, timezone="America/Vancouver", status="ready")
    session.add(capture)
    await session.flush()
    return await read_note(session, capture)


@pytest.mark.integration
async def test_subjects_and_gaps_are_durable_evidence_not_obligations(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    observations = [
        observation("But we haven't gotten a review packet yet.", "AP Physics review packet",
                    gap="Has the review packet been distributed?", mode="await_event"),
        observation("Physics test is at some point soon too", "AP Physics test",
                    gap="When is the physics test?", mode="authorized_records"),
        observation("at least what medium I'm going to choose", "Haber-Bosch creative representation",
                    gap="Which creative medium will I choose?", mode="user_decision"),
        observation("using the five key equations of uniformly accelerated motion", "Five equations practice packet"),
        observation("acceleration kinematics in 1D worksheet", "Acceleration kinematics in 1D worksheet"),
    ]
    calls = reader(monkeypatch, observations)
    text = (Path(__file__).parents[1] / "evaluations/situations/homework_ramble.txt").read_text()
    assert all(item["quote"] in text for item in observations)
    reading = await note(session, mock_user, text)
    assert calls[0]["max_tokens"] == 16384
    await session.commit()
    claims = (await session.execute(select(MemoryClaim))).scalars().all()
    mentions = (await session.execute(select(EntityMention))).scalars().all()
    assert len(claims) == len(mentions) == 5
    assert len({claim.subject_mention_id for claim in claims}) == 5
    assert all(mention.resolved_entity_id is None for mention in mentions)
    assert all(claim.subject_entity_id is None for claim in claims)
    assert {claim.data["information_gap"]["resolution_mode"] for claim in claims
            if claim.data.get("information_gap")} == {"await_event", "authorized_records", "user_decision"}
    assert not (await session.execute(select(Commitment))).scalars().all()
    assert not (await session.execute(select(ReviewItem))).scalars().all()
    assert not (await session.execute(select(Notification))).scalars().all()
    result = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                name="inspect_situation", arguments={"query": "review packet"})
    packet = next(item for item in result["observations"]
                  if (item["subject"] or {}).get("name") == "AP Physics review packet")
    assert packet["identity_status"] == "unresolved"
    assert packet["information_gap"]["resolution_mode"] == "await_event"
    assert packet["evidence"][0]["quote"] == observations[0]["quote"]
    assert result["coverage"]["exhaustive"] is False
    assert all(item.get("claim_id") for item in reading.observations)
    other = User(username="other-situation-owner", hashed_password="test")
    session.add(other)
    await session.flush()
    hidden = await execute_tool(session, user_id=other.id, area_id=None,
                                name="inspect_situation", arguments={"query": "review packet"})
    assert hidden["observations"] == []


@pytest.mark.integration
async def test_relevant_context_recovers_old_reading_beyond_recent_window(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader(monkeypatch, [observation("I might build a satellite antenna.", "Satellite antenna idea")])
    old = await note(session, mock_user, "I might build a satellite antenna.")
    old.created_at = datetime(2025, 1, 1)
    session.add(old)
    for index in range(35):
        session.add(MemoryReading(
            owner_user_id=mock_user.id, source_type="capture", source_id=uuid.uuid4(),
            reader="test", reader_version="1", derivation_key=f"filler-{index}",
            observations=[{"statement": "Nothing about the old idea.", "kind": "state"}],
        ))
    await session.flush()
    context, _ = await _known_context(
        session, owner_user_id=mock_user.id, current_area_ids=set(),
        exclude_source_type="capture", exclude_source_id=uuid.uuid4(), query="satellite antenna",
    )
    assert context[0]["reading_id"] == str(old.id)
    assert context[0]["subject"]["name"] == "Satellite antenna idea"


@pytest.mark.integration
async def test_conversation_privacy_removes_mentions_and_situation_recall(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    quote = "We haven't gotten a review packet yet."
    reader(monkeypatch, [observation(quote, "Physics review packet",
                                     gap="Has it arrived?", mode="await_event")])
    conversation = Conversation(owner_user_id=mock_user.id, memory_mode="contribute", timezone="UTC")
    session.add(conversation)
    await session.flush()
    turn = ConversationTurn(conversation_id=conversation.id, request_id=uuid.uuid4().hex,
                            role="user", content=quote, status="completed")
    session.add(turn)
    await session.flush()
    await read_conversation_turn(session, conversation, turn)
    await session.commit()
    assert (await session.execute(select(EntityMention))).scalars().one()
    await set_conversation_memory_mode(session, conversation, "private")
    await session.commit()
    assert not (await session.execute(select(EntityMention))).scalars().all()
    result = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                name="inspect_situation", arguments={"query": "review packet"})
    assert result["observations"] == []


@pytest.mark.unit
async def test_ungrounded_subject_or_question_is_not_retained() -> None:
    payload = observation("We have a physics worksheet.", "Physics worksheet",
                          gap="When is the test?", mode="authorized_records")
    payload["subject"]["quote"] = "Made up evidence"
    payload["information_gap"]["quote"] = "More made up evidence"
    result = _grounded_observation(payload["quote"], ReadingObservation.model_validate(payload), {})
    assert result is not None
    assert result["subject"] is None
    assert result["information_gap"] is None


@pytest.mark.integration
async def test_retrieved_entity_older_than_100_candidates_is_kept(
    session: AsyncSession, mock_user: User,
) -> None:
    old = Entity(owner_user_id=mock_user.id, entity_type="document", name="Physics review packet",
                 canonical_key="physics review packet", created_at=datetime(2020, 1, 1))
    session.add(old)
    for index in range(101):
        session.add(Entity(owner_user_id=mock_user.id, entity_type="document", name=f"Unrelated {index}",
                           canonical_key=f"unrelated {index}"))
    await session.flush()
    await upsert_search_document(session, source_type="entity", source_id=old.id,
                                 content=old.name, metadata={"owner_user_id": str(mock_user.id)})
    # No persistence needed: candidate generation must not mutate the mention.
    mention = EntityMention(owner_user_id=mock_user.id, span_id=uuid.uuid4(),
                            surface_text="Physics review package", normalized_text="physics review package",
                            entity_type="document", extractor="test", extraction_version=1,
                            ontology_version="1", derivation_key="test")
    candidates = await _propose_similar_candidates(session, mention, set())
    assert old.id in {candidate.id for candidate, _, _ in candidates}
    assert mention.resolved_entity_id is None


@pytest.mark.integration
async def test_later_state_proposes_continuity_without_rewriting_or_merging(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_text = "We haven't received the physics review packet yet."
    reader(monkeypatch, [observation(first_text, "Physics review packet")])
    first = await note(session, mock_user, first_text, captured_at=datetime(2026, 10, 3, 12))
    chemistry_text = "I received a chemistry package."
    chemistry_observation = observation(chemistry_text, "Chemistry package")
    chemistry_observation["subject"]["context"] = "Chemistry"
    reader(monkeypatch, [chemistry_observation])
    chemistry = await note(session, mock_user, chemistry_text, captured_at=datetime(2026, 10, 5, 12))
    later_text = "I finished half of my physics review package."
    later_observation = observation(later_text, "Physics review package")
    later_observation.update(relation="continues", related_reading_id=str(first.id), related_observation_index=0)
    calls = reader(monkeypatch, [later_observation])
    later = await note(session, mock_user, later_text, captured_at=datetime(2026, 10, 6, 12))
    await session.commit()
    assert any(item["reading_id"] == str(first.id)
               for item in json.loads(calls[0]["user_prompt"])["known_context"])
    prior_context = next(item for item in json.loads(calls[0]["user_prompt"])["known_context"]
                         if item["reading_id"] == str(first.id))
    assert prior_context["observed_at"] == "2026-10-03T12:00:00"
    assert prior_context["recorded_at"] != prior_context["observed_at"]
    await session.refresh(first)
    assert first.observations[0]["status"] == "dormant"
    assert chemistry.observations[0]["relation"] == "unrelated"
    later_claim = await session.get(MemoryClaim, uuid.UUID(later.observations[0]["claim_id"]))
    assert later_claim.data["continuity_status"] == "proposed"
    assert later_claim.data["related_reading_id"] == str(first.id)
    assert later_claim.subject_entity_id is None
    assert not later_claim.data.get("correction_applied")
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.integration
async def test_subject_can_be_grounded_in_adjacent_sentence(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.claims import ClaimEvidence
    from app.models.evidence import EvidenceSpan

    text = "I have a physics packet. It is half finished."
    item = observation("It is half finished.", "Physics packet")
    item["subject"]["quote"] = "a physics packet"
    reader(monkeypatch, [item])
    reading = await note(session, mock_user, text)
    claim = await session.get(MemoryClaim, uuid.UUID(reading.observations[0]["claim_id"]))
    mention = await session.get(EntityMention, claim.subject_mention_id)
    span = await session.get(EvidenceSpan, mention.span_id)
    assert span.text == "a physics packet"
    evidence = (await session.execute(select(ClaimEvidence).where(ClaimEvidence.claim_id == claim.id))).scalars().all()
    assert {link.role for link in evidence} == {"direct", "context"}
    assert text[span.char_start:span.char_end] == span.text
