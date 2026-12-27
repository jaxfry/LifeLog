"""DG: ask-budget removal (DISEASES-caps.md, Jaxon-authorized).

Push stays strict ~1/day; brief daily with count + top item; Inbox
asks uncapped but ranked/batched with quality gates. Ledger is
honest accounting (shown/decided), never a visibility gate.
Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.ownership import AgentAuditEvent
from app.services.attention import AttentionFinding, surface_discovery


def _card(user_id, kind, title, *, priority="normal", confidence=0.9,
          consequential=False, payload=None):
    return ReviewItem(
        user_id=user_id, kind=kind, source_type="test",
        source_id=uuid.uuid4(), title=title, priority=priority,
        confidence=confidence, consequential=consequential,
        payload=payload or {}, status="pending")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbox_uncapped_ranked_top_n_plus_waiting(
        session, mock_user, async_client):
    # 7 asks: attribution ranks first, then high-priority, then
    # value; none hidden by any cap.
    # Real held pile so the attribution card is live, not stale.
    from app.services.shared_device import (
        ensure_attribution_review_cards,
        quarantine_proposal,
    )

    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready",
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        intent="Submit lab report",
        text_content="Hi Maya Chen, reminder: lab report due soon.",
        context_hints={"source": "clip"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Maya Chen",
        evidence=["addressed to a named person"], reason="textual_cue")
    session.add(capture)
    await session.commit()
    cards = await ensure_attribution_review_cards(session, mock_user.id)
    await session.commit()
    assert len(cards) == 1
    for index in range(6):
        session.add(_card(
            mock_user.id, "entity_merge", f"Merge person {index}?",
            priority="high" if index == 0 else "normal",
            confidence=0.95 - index * 0.05, consequential=True))
    await session.commit()

    response = await async_client.get("/api/v1/inbox", params={"limit": 3})
    assert response.status_code == 200, response.text
    rows = response.json()
    assert [r["title"] for r in rows] == [
        "Held — addressed to Maya Chen: are these yours? (1 item)",
        "Merge person 0?",
        "Merge person 1?",
    ]
    assert response.headers["x-inbox-total"] == "7"
    assert response.headers["x-inbox-waiting"] == "4"

    response = await async_client.get("/api/v1/inbox", params={"limit": 100})
    assert len(response.json()) == 7
    assert response.headers["x-inbox-waiting"] == "0"
    # Every shown ask recorded exactly once.
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert len(ledger) == 7
    assert all(e.verdict is None for e in ledger)


def _finding(title, priority):
    return AttentionFinding(
        title=title, summary="synthetic", source_type="test_finding",
        source_id=uuid.uuid4(), consequential=True, verified=True,
        confidence=0.95, priority=priority)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_push_daily_cap_binds_weekly_binds_non_p1_only(
        session, mock_user):
    now = datetime.now(UTC).replace(tzinfo=None)
    # Five proactive pushes already this rolling week (none today):
    # weekly ceiling (5 at cap 1) is full for non-P1.
    for days_ago in (1, 2, 3, 4, 5):
        session.add(AgentAuditEvent(
            owner_user_id=mock_user.id, actor_type="proactive",
            action="proactive_created", detail={},
            created_at=now - timedelta(days=days_ago)))
    await session.commit()

    # Non-P1 proactive is weekly-blocked.
    assert await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("Routine update", "P2")) is None
    # Named due-S1 (P1) is never weekly-blocked; daily slot is free.
    first = await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("Licence payment due tomorrow", "P1"))
    assert first is not None
    await session.commit()
    # Daily cap still binds P1: a second push today is suppressed
    # (no pending digest to preempt).
    assert await surface_discovery(
        session, owner_user_id=mock_user.id,
        finding=_finding("Another urgent thing", "P1")) is None
