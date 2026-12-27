"""Make silence impossible: ignored-Inbox escalation, delete-photo sibling
guard, forget conversation residue (swarm trust-breakers 2, 6, 8).

Synthetic data only; ``now`` injected for brief/escalation determinism
(2027-01-04 15:00 UTC = 07:00 America/Vancouver).
"""

import io
import json
import uuid
import zipfile
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment, FileAttachment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.context import link_target, set_policy
from app.services.mcp_server import compile_context_brief

ZONE = "America/Vancouver"
NOW = datetime(2027, 1, 4, 15, 0)  # naive UTC; owner-local 2027-01-04


async def _profile(session: AsyncSession, user: User) -> None:
    session.add(PlanningProfile(owner_user_id=user.id, timezone=ZONE))
    await session.commit()


async def _grant(
    session: AsyncSession, user: User, areas: list[LifeArea] | None = None,
) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=areas is None,
        area_ids=[str(area.id) for area in areas or []],
    )
    session.add(grant)
    await session.commit()
    return grant


def _phrase(day: date) -> str:
    return f"due {day.strftime('%B')} {day.day}, {day.year}"


async def seed_obligation(
    session: AsyncSession, user: User, *, title: str, due: date,
    observed: datetime, capture_text: str | None = None,
) -> ReviewItem:
    capture = Capture(
        user_id=user.id, kind="photo", status="ready", captured_at=observed,
        timezone=ZONE, text_content=capture_text or f"{title} {_phrase(due)}",
    )
    session.add(capture)
    await session.flush()
    quote = f"{title} {_phrase(due)}."
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": observed.isoformat(), "timezone": ZONE,
            "capture_id": str(capture.id),
            "proposed_action": {
                "title": title, "context": "Physics", "intent": "obligation",
                "operation": "track", "due_expression": _phrase(due),
                "deadline_quote": quote,
            },
        },
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation", source_type="memory_claim",
        source_id=claim.id, capture_id=capture.id,
        title=f"Track this obligation? {title}", summary=quote,
        payload={"claim_id": str(claim.id)}, consequential=True,
        choices=[{"id": "accept", "label": "Track obligation"},
                 {"id": "reject", "label": "Keep as memory"}],
    )
    session.add(item)
    await session.commit()
    return item


# ------------------------------------------------- 1. ignored-Inbox escalation


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unaccepted_due_within_48h_named_in_full_and_compact_brief(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    # Photographed Jan 1, due Jan 6, Inbox ignored: on Jan 4 it must be named.
    item = await seed_obligation(
        session, mock_user, title="Physics problem set 7",
        due=date(2027, 1, 6), observed=datetime(2027, 1, 1, 18, 0),
    )
    # Far item stays a pending count, not an escalation.
    await seed_obligation(
        session, mock_user, title="Far essay", due=date(2027, 1, 20),
        observed=datetime(2027, 1, 1, 18, 0),
    )
    grant = await _grant(session, mock_user)

    brief = await compile_context_brief(session, grant, max_chars=6000, now=NOW)
    assert brief["pending_inbox_count"] == 2
    assert brief["unaccepted_due_count"] == 1
    entry = brief["unaccepted_due"][0]
    assert entry["title"] == "Physics problem set 7"
    assert entry["due_date"] == "2027-01-06"
    assert entry["priority"] == "high"
    assert entry["review_item_id"] == str(item.id)
    assert any("Physics problem set 7" in line and "not" in line.casefold()
               for line in brief["highlights"])

    compact = await compile_context_brief(
        session, grant, max_chars=500, mode="compact", now=NOW,
    )
    assert len(json.dumps(compact)) <= 500
    assert compact["unaccepted_due_count"] == 1
    assert compact["unaccepted_due"][0]["title"] == "Physics problem set 7"

    # Three more ignored days: overdue, still named, loudest bucket first.
    later = await compile_context_brief(
        session, grant, max_chars=6000, now=datetime(2027, 1, 8, 15, 0),
    )
    assert later["unaccepted_due"][0]["bucket"] == "overdue"
    assert "Physics problem set 7" in later["headline"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_escalation_scoped_no_cross_area_leak(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    school = LifeArea(user_id=mock_user.id, slug="school", name="School")
    personal = LifeArea(user_id=mock_user.id, slug="personal", name="Personal")
    session.add_all([school, personal])
    await session.commit()
    item = await seed_obligation(
        session, mock_user, title="Dentist forms", due=date(2027, 1, 5),
        observed=datetime(2027, 1, 1, 18, 0),
    )
    await link_target(session, personal.id, "capture", item.capture_id)
    await set_policy(session, mock_user.id, "capture", item.capture_id,
                     visibility="selected_areas", allowed_area_ids=[personal.id])
    await session.commit()

    school_brief = await compile_context_brief(
        session, await _grant(session, mock_user, [school]),
        max_chars=6000, now=NOW,
    )
    assert school_brief["unaccepted_due_count"] == 0
    assert "Dentist" not in json.dumps(school_brief)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_escalation_sweep_raises_priority_and_digest_counts_as_one(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.escalation import sweep_inbox_escalations

    await _profile(session, mock_user)
    first = await seed_obligation(
        session, mock_user, title="Physics problem set 7",
        due=date(2027, 1, 6), observed=datetime(2027, 1, 1, 18, 0),
    )
    second = await seed_obligation(
        session, mock_user, title="Chem lab report", due=date(2027, 1, 5),
        observed=datetime(2027, 1, 1, 18, 0),
    )
    result = await sweep_inbox_escalations(session, mock_user.id, now=NOW)
    await session.commit()
    assert {e["title"] for e in result["escalated"]} == {
        "Physics problem set 7", "Chem lab report",
    }
    for item in (first, second):
        await session.refresh(item)
        assert item.priority == "high"
    notices = list((await session.execute(select(Notification).where(
        Notification.kind == "inbox_escalation",
    ))).scalars())
    assert len(notices) == 1  # one digest for both, counts as one proactive
    assert "Physics problem set 7" in (notices[0].body or "")

    # Re-sweep same day: appends/updates the digest, never a second proactive.
    await sweep_inbox_escalations(session, mock_user.id, now=NOW + timedelta(hours=3))
    await session.commit()
    notices = list((await session.execute(select(Notification).where(
        Notification.kind == "inbox_escalation",
    ))).scalars())
    assert len(notices) == 1
    created = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.action == "proactive_created",
    ))).scalars())
    assert len(created) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_escalation_respects_proactive_cap_zero_but_brief_still_names(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.attention import set_attention_settings
    from app.services.escalation import sweep_inbox_escalations

    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="interrupt_for_consequences",
        proactive_daily_cap=0,
    )
    await seed_obligation(
        session, mock_user, title="Physics problem set 7",
        due=date(2027, 1, 5), observed=datetime(2027, 1, 1, 18, 0),
    )
    await session.commit()
    result = await sweep_inbox_escalations(session, mock_user.id, now=NOW)
    await session.commit()
    assert result["notification_id"] is None
    assert result["suppressed_reason"] == "proactive_cap"
    assert list((await session.execute(select(Notification).where(
        Notification.kind == "inbox_escalation",
    ))).scalars()) == []
    # Cap bounds interruptions, never honesty: the brief still names it.
    brief = await compile_context_brief(
        session, await _grant(session, mock_user), max_chars=6000, now=NOW,
    )
    assert brief["unaccepted_due"][0]["title"] == "Physics problem set 7"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_late_accept_after_due_gets_catch_up_not_silence(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    today = datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date()
    item = await seed_obligation(
        session, mock_user, title="Quiz corrections",
        due=today - timedelta(days=1),
        observed=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=3),
    )
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision", json={"decision": "accept"},
    )
    assert response.status_code == 200, response.text
    commitment = (await session.execute(select(Commitment))).scalars().one()
    state = (await async_client.get(
        f"/api/v1/commitments/{commitment.id}/reminder",
    )).json()
    assert state["overdue"] is True
    assert state["catch_up"] is True


# ------------------------------------------------- 2. delete-photo sibling guard


async def _board_with_commitments(
    session: AsyncSession, user: User,
) -> tuple[Capture, dict[str, Commitment]]:
    capture = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 1, 18, 0), timezone=ZONE,
        text_content="Board: PS7 due Jan 6, lab due Jan 8",
    )
    other = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 2, 18, 0), timezone=ZONE,
        text_content="Board again: lab due Jan 8",
    )
    session.add_all([capture, other])
    await session.flush()
    attachment = FileAttachment(
        owner_user_id=user.id, filename="board.png", stored_path="board.png",
        mime_type="image/png", content_hash=uuid.uuid4().hex,
    )
    session.add(attachment)
    await session.flush()
    session.add(CaptureArtifact(
        capture_id=capture.id, file_id=attachment.id, role="original",
    ))
    accepted = Commitment(
        owner_user_id=user.id, title="Physics problem set 7", status="planned",
        data={"due_date": "2027-01-06", "capture_ids": [str(capture.id)]},
    )
    shared = Commitment(
        owner_user_id=user.id, title="Chem lab", status="planned",
        data={"due_date": "2027-01-08",
              "capture_ids": [str(capture.id), str(other.id)]},
    )
    suggested = Commitment(
        owner_user_id=user.id, title="Maybe club", status="suggested",
        data={"capture_ids": [str(capture.id)]},
    )
    session.add_all([accepted, shared, suggested])
    await session.flush()
    session.add(Notification(
        owner_user_id=user.id, commitment_id=accepted.id, kind="reminder",
        title="Physics problem set 7", scheduled_for=datetime(2027, 1, 6, 16, 0),
        idempotency_key=f"reminder:{accepted.id}",
    ))
    await session.commit()
    return capture, {"accepted": accepted, "shared": shared, "suggested": suggested}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_delete_photo_preserves_accepted_commitments_by_default(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    capture, made = await _board_with_commitments(session, mock_user)
    response = await async_client.delete(f"/api/v1/captures/{capture.id}")
    assert response.status_code == 200, response.text  # not bare 204 silence
    body = response.json()
    assert body["deleted_capture_id"] == str(capture.id)
    assert body["commitments_preserved"] == 2  # accepted + shared
    assert body["commitments_deleted"] == 1  # sole-source suggested only
    assert set(body["preserved_commitment_ids"]) == {
        str(made["accepted"].id), str(made["shared"].id),
    }
    ids = {name: record.id for name, record in made.items()}
    capture_id = capture.id
    session.expire_all()

    kept = await session.get(Commitment, ids["accepted"])
    assert kept is not None and kept.status == "planned"
    assert kept.data["capture_ids"] == []
    assert kept.data["source_deleted"] is True  # provenance note, no content
    assert kept.data["due_date"] == "2027-01-06"
    shared = await session.get(Commitment, ids["shared"])
    assert shared is not None
    assert len(shared.data["capture_ids"]) == 1  # other source remains
    assert await session.get(Commitment, ids["suggested"]) is None
    # The accepted commitment's reminder survives with it.
    notices = list((await session.execute(select(Notification).where(
        Notification.commitment_id == ids["accepted"],
    ))).scalars())
    assert len(notices) == 1
    assert await session.get(Capture, capture_id) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_delete_photo_explicit_cascade_deletes_commitments(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    capture, made = await _board_with_commitments(session, mock_user)
    response = await async_client.delete(
        f"/api/v1/captures/{capture.id}?cascade_commitments=true",
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["commitments_deleted"] == 2  # accepted + suggested (sole-source)
    assert body["commitments_preserved"] == 1  # shared-source still preserved
    ids = {name: record.id for name, record in made.items()}
    session.expire_all()
    assert await session.get(Commitment, ids["accepted"]) is None
    assert await session.get(Commitment, ids["shared"]) is not None
    notices = list((await session.execute(select(Notification).where(
        Notification.commitment_id == ids["accepted"],
    ))).scalars())
    assert notices == []


# ------------------------------------------------- 3. forget conversation residue


@pytest.mark.asyncio
@pytest.mark.integration
async def test_forget_capture_scrubs_conversation_copies_from_export(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    canary = "CANARY-ZEBRA-48151623"
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 1, 18, 0), timezone=ZONE,
        text_content=f"The secret word is {canary} for the locker",
    )
    session.add(capture)
    await session.flush()
    conversation = Conversation(owner_user_id=mock_user.id, timezone=ZONE)
    session.add(conversation)
    await session.flush()
    session.add_all([
        ConversationTurn(
            conversation_id=conversation.id, request_id="r1", role="user",
            content=f"What was that {canary} thing? Also remind me about lunch.",
        ),
        ConversationTurn(
            conversation_id=conversation.id, request_id="r1", role="assistant",
            content=f"It was {canary} (capture {capture.id}). Lunch is at noon.",
            result={"citations": [{"capture_id": str(capture.id), "quote": canary}]},
        ),
        ConversationTurn(
            conversation_id=conversation.id, request_id="r2", role="user",
            content="Unrelated: I like bridges.",
        ),
    ])
    await session.commit()

    response = await async_client.delete(
        f"/api/v1/captures/{capture.id}?cascade_commitments=true",
    )
    assert response.status_code == 200, response.text
    assert response.json()["conversation_turns_scrubbed"] == 2

    export = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    assert export.status_code == 200, export.text
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        conversations = archive.read("conversations.json").decode()
        whole = b"".join(archive.read(name) for name in archive.namelist()).decode(
            "utf-8", "ignore",
        )
    assert canary not in conversations
    assert canary not in whole
    assert str(capture.id) not in conversations
    # Unrelated parts of the conversation survive.
    assert "remind me about lunch" in conversations
    assert "I like bridges" in conversations


@pytest.mark.asyncio
@pytest.mark.integration
async def test_compact_brief_unaccepted_overflow_counted_not_silent(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    for index in range(6):
        await seed_obligation(
            session, mock_user, title=f"Unaccepted task {index} with a long title",
            due=date(2027, 1, 5), observed=datetime(2027, 1, 1, 18, 0),
        )
    compact = await compile_context_brief(
        session, await _grant(session, mock_user),
        max_chars=500, mode="compact", now=NOW,
    )
    assert len(json.dumps(compact)) <= 500
    assert compact["unaccepted_due_count"] == 6
    shown = len(compact.get("unaccepted_due") or [])
    overflow = (compact.get("overflow") or {}).get("unaccepted_due", 0)
    assert shown + overflow == 6


@pytest.mark.asyncio
@pytest.mark.integration
async def test_forget_commitment_scrubs_conversation_copies(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    commitment = Commitment(
        owner_user_id=mock_user.id, title="Secret recital CANARY-OTTER-9911",
        status="planned", data={"due_date": "2027-01-09"},
    )
    session.add(commitment)
    conversation = Conversation(owner_user_id=mock_user.id, timezone=ZONE)
    session.add(conversation)
    await session.flush()
    session.add(ConversationTurn(
        conversation_id=conversation.id, request_id="r1", role="assistant",
        content="Your Secret recital CANARY-OTTER-9911 is Jan 9. Lunch at noon.",
    ))
    await session.commit()

    response = await async_client.delete(f"/api/v1/commitments/{commitment.id}")
    assert response.status_code == 200, response.text
    assert response.json()["counts"]["conversation_turns_scrubbed"] == 1
    export = await async_client.get("/api/v1/account/export?encrypted=false&confirm_plaintext=true")
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        conversations = archive.read("conversations.json").decode()
    assert "CANARY-OTTER-9911" not in conversations
    assert "Lunch at noon" in conversations
