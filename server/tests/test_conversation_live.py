"""Opt-in live acceptance test for conversation memory and privacy.

    LIFELOG_RUN_LIVE_TESTS=1 uv run pytest tests/test_conversation_live.py -m live -v
"""

import os

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.school import AcademicWork  # noqa: F401  (registers school tables for test DB cleanup)
from app.services.conversation_memory import (
    ConversationReadingUnavailable,
    memory_eligible,
    read_conversation_turn,
)
from app.services.model_router import ModelRole, model_router
from app.services.tools import execute_tool

pytestmark = pytest.mark.live

CONVERSATION_MESSAGE = (
    "I keep meaning to call the dentist, but I'm not sure when. My sister said the "
    "new cafe on Main closes at 6. Also, I might switch from computer engineering to "
    "cybersecurity — I'm still deciding, not final."
)


def _live_ready() -> bool:
    if os.getenv("LIFELOG_RUN_LIVE_TESTS") != "1":
        return False
    return bool(model_router.deployments_for(ModelRole.EXTRACTION))


@pytest.mark.skipif(
    not _live_ready(),
    reason="set LIFELOG_RUN_LIVE_TESTS=1 and configure an extraction model",
)
@pytest.mark.integration
async def test_live_user_message_becomes_evidence_without_becoming_a_task(
    session: AsyncSession,
    mock_user: User,
) -> None:
    from app.services.note_reading import NOTE_READER_VERSION

    assert NOTE_READER_VERSION
    conversation = Conversation(
        owner_user_id=mock_user.id,
        timezone="America/Vancouver",
        memory_mode="contribute",
    )
    session.add(conversation)
    await session.flush()
    message = ConversationTurn(
        conversation_id=conversation.id,
        request_id="live-conversation-request",
        role="user",
        content=CONVERSATION_MESSAGE,
        status="completed",
    )
    assistant = ConversationTurn(
        conversation_id=conversation.id,
        request_id="live-conversation-request",
        role="assistant",
        content="That sounds worth revisiting.",
        status="completed",
    )
    session.add_all([message, assistant])
    await session.commit()
    assert memory_eligible(conversation, message)

    reading = await read_conversation_turn(session, conversation, message)
    await session.commit()

    assert reading.status == "completed"
    assert reading.source_type == "conversation_turn"
    assert reading.observations
    for observation in reading.observations:
        assert CONVERSATION_MESSAGE[observation["char_start"] : observation["char_end"]] == observation["quote"]
        assert observation["interpretation_confidence"] is not None
        assert observation["conclusion_confidence"] is not None

    blob = " ".join(
        f"{observation.get('statement', '')} {observation.get('quote', '')}"
        for observation in reading.observations
    ).casefold()
    assert "dentist" in blob
    assert "sister" in blob or "cafe" in blob
    assert "cybersecurity" in blob or "computer engineering" in blob
    assert "deciding" in blob or "uncertain" in blob or "might" in blob

    claims = (
        await session.execute(
            select(MemoryClaim).where(MemoryClaim.owner_user_id == mock_user.id)
        )
    ).scalars().all()
    assert claims
    assert all(claim.data.get("projection_allowed") is False for claim in claims)
    assert not (await session.execute(select(Commitment))).scalars().all()
    assert not (await session.execute(select(ReviewItem))).scalars().all()
    assert not (await session.execute(select(Notification))).scalars().all()

    with pytest.raises(ConversationReadingUnavailable):
        await read_conversation_turn(session, conversation, assistant)

    found = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="search_conversations",
        arguments={"query": "dentist"},
    )
    assert found["turns"]
    assert any("dentist" in turn["content"].casefold() for turn in found["turns"])

    private = Conversation(
        owner_user_id=mock_user.id,
        timezone="America/Vancouver",
        memory_mode="private",
    )
    session.add(private)
    await session.flush()
    private_turn = ConversationTurn(
        conversation_id=private.id,
        request_id="live-private-request",
        role="user",
        content="A private detail.",
        status="completed",
    )
    session.add(private_turn)
    await session.flush()
    assert not memory_eligible(private, private_turn)
    with pytest.raises(ConversationReadingUnavailable):
        await read_conversation_turn(session, private, private_turn)
