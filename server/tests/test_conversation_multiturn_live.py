"""Opt-in live multi-turn conversation evaluation.

    LIFELOG_RUN_LIVE_TESTS=1 uv run pytest tests/test_conversation_multiturn_live.py -m live -v

The run writes a short report beside the note-reading report. It is a fresh
conversation, not the single-message acceptance case.
"""

import json
import os
from datetime import datetime
from pathlib import Path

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
    read_conversation_turn,
    retract_conversation_turn,
)
from app.services.model_router import ModelRole, model_router
from app.services.tools import execute_tool

pytestmark = pytest.mark.live

TURNS = [
    "I'm thinking about joining the robotics club, but I'm not sure.",
    "My advisor said robotics meets Thursday at 4, though the website says Wednesday.",
    "Forget the robotics club; I'm not joining.",
]


def _live_ready() -> bool:
    if os.getenv("LIFELOG_RUN_LIVE_TESTS") != "1":
        return False
    return bool(model_router.deployments_for(ModelRole.EXTRACTION))


def _write_report(result: dict) -> Path:
    directory = Path(
        os.getenv(
            "LIFELOG_CONVERSATION_REPORT_DIR",
            str(Path(__file__).parents[1] / "evaluations/conversation/live"),
        )
    )
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "last_run.json").write_text(json.dumps(result, indent=2, sort_keys=True))
    lines = [
        "# Live multi-turn conversation evaluation",
        "",
        f"- Generated: {result['generated_at']}",
        f"- Model: {result['model'] or 'not recorded'}",
        f"- Turns read: {result['turns_read']}",
        f"- Grounded observations: {result['observations']}",
        f"- Claims: {result['claims']}",
        f"- Correction/contradiction claims: {result['corrections']}",
        f"- Inbox items: {result['reviews']}",
        f"- Notifications: {result['notifications']}",
        f"- Tasks: {result['commitments']}",
        "",
        "## Expected concepts",
        "",
    ]
    lines.extend(f"- {'yes' if matched else 'MISSED'}: {name}" for name, matched in result["concepts"].items())
    lines.extend(["", "## Findings", ""])
    if result["findings"]:
        lines.extend(f"- {finding}" for finding in result["findings"])
    else:
        lines.append("- None in this run.")
    lines.extend(
        [
            "",
            "This is one fresh synthetic multi-turn conversation. It does not prove "
            "behavior across a real archive or every provider.",
            "",
        ]
    )
    (directory / "last_run.md").write_text("\n".join(lines))
    return directory / "last_run.md"


@pytest.mark.skipif(
    not _live_ready(),
    reason="set LIFELOG_RUN_LIVE_TESTS=1 and configure an extraction model",
)
@pytest.mark.integration
async def test_live_multi_turn_conversation_stays_grounded_and_quiet(
    session: AsyncSession,
    mock_user: User,
) -> None:
    conversation = Conversation(
        owner_user_id=mock_user.id,
        timezone="America/Vancouver",
        memory_mode="contribute",
    )
    session.add(conversation)
    await session.flush()
    turns = [
        ConversationTurn(
            conversation_id=conversation.id,
            request_id=f"multi-turn-{index}",
            role="user",
            content=content,
            status="completed",
            created_at=datetime(2026, 10, 20, 18 + index, 0),
        )
        for index, content in enumerate(TURNS)
    ]
    session.add_all(turns)
    await session.commit()

    readings = []
    for turn in turns:
        readings.append(await read_conversation_turn(session, conversation, turn))
        await session.commit()

    observations = [item for reading in readings for item in reading.observations]
    claims = (
        await session.execute(
            select(MemoryClaim).where(MemoryClaim.owner_user_id == mock_user.id)
        )
    ).scalars().all()
    reviews = (await session.execute(select(ReviewItem))).scalars().all()
    notifications = (await session.execute(select(Notification))).scalars().all()
    commitments = (await session.execute(select(Commitment))).scalars().all()
    blob = " ".join(
        f"{item.get('statement', '')} {item.get('quote', '')}" for item in observations
    ).casefold()
    concepts = {
        "robotics interest": "robotics" in blob,
        "advisor schedule": "advisor" in blob or "thursday" in blob,
        "website alternative": "website" in blob or "wednesday" in blob,
        "withdrawal": "not joining" in blob or "forget" in blob,
    }
    findings = []
    if not all(concepts.values()):
        findings.append("Missed concept(s): " + ", ".join(name for name, ok in concepts.items() if not ok))
    if commitments:
        findings.append("Conversation created a task")
    if reviews:
        findings.append("Conversation created an inbox item")
    if notifications:
        findings.append("Conversation created a notification")
    duplicate_keys = set()
    duplicates = 0
    for item in observations:
        key = (item.get("kind"), item.get("statement"), item.get("quote"))
        if key in duplicate_keys:
            duplicates += 1
        duplicate_keys.add(key)
    if duplicates:
        findings.append(f"{duplicates} duplicate observation(s)")

    result = {
        "generated_at": datetime.now().isoformat(),
        "model": readings[0].model,
        "turns_read": len(readings),
        "observations": len(observations),
        "claims": len(claims),
        "corrections": sum(
            1 for claim in claims if claim.data.get("relation") in {"corrects", "contradicts"}
        ),
        "reviews": len(reviews),
        "notifications": len(notifications),
        "commitments": len(commitments),
        "concepts": concepts,
        "findings": findings,
    }
    report = _write_report(result)
    print(f"Live multi-turn report: {report}")
    print(json.dumps(result, indent=2, sort_keys=True))

    assert len(readings) == 3
    assert all(reading.observations for reading in readings)
    for reading in readings:
        for item in reading.observations:
            assert TURNS[readings.index(reading)][item["char_start"] : item["char_end"]] == item["quote"]
    assert not commitments
    assert not reviews
    assert not notifications
    assert "robotics" in blob

    # Retraction removes only that turn's derived memory; the later turns remain.
    await retract_conversation_turn(session, conversation, turns[0])
    await session.commit()
    assert (await session.get(type(readings[0]), readings[0].id)) is None
    assert (await session.get(type(readings[1]), readings[1].id)) is not None

    private = Conversation(
        owner_user_id=mock_user.id,
        timezone="America/Vancouver",
        memory_mode="private",
    )
    session.add(private)
    await session.flush()
    private_turn = ConversationTurn(
        conversation_id=private.id,
        request_id="multi-turn-private",
        role="user",
        content="My private appointment is Tuesday.",
        status="completed",
    )
    session.add(private_turn)
    await session.flush()
    with pytest.raises(ConversationReadingUnavailable):
        await read_conversation_turn(session, private, private_turn)

    found = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="search_conversations",
        arguments={"query": "robotics"},
    )
    assert found["turns"]
