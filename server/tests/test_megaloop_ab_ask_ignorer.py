"""Megaloop AB (cycle 6) + DG: uncapped asks + ignorer value.

RESULTS-c2 #1/#2: commitment batches starved structure ratification
(0 asks in 30d for student/nurse) and the ignorer -- who never opens
the Inbox -- got obligation recall 0, zero pushes, because value was
fully gated on ratification while a pending count counted as "loud".

Synthetic data only; ``now`` injected.
"""

import json
import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import (
    check_and_record_ask,
    record_ask_verdict,
    record_existing_ask,
)
from app.services.escalation import escalation_entries, sweep_inbox_escalations
from app.services.mcp_server import compile_context_brief
from scripts.solace_wake import render_wake_script

ZONE = "America/Vancouver"
NOW = datetime(2027, 1, 4, 15, 0)  # naive UTC; owner-local 2027-01-04


async def _flood_commitments(session, user_id, *, count, at, batch=None):
    """Commitment batches as due/user-captured cards record them."""
    for index in range(count):
        await record_existing_ask(
            session, user_id, ask_class="commitment",
            subject_type="review_item", subject_id=uuid.uuid4(),
            surface="inbox", surfaced_at=at + timedelta(minutes=index),
            batch_id=batch or uuid.uuid4(),
        )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_commitment_flood_cannot_starve_structure_ask(
    session, mock_user,
) -> None:
    # DG: ~9 commitment batches/week, all unanswered, hide nothing:
    # structure asks surface immediately, repeatedly, recorded.
    await _flood_commitments(session, mock_user.id, count=9, at=NOW)
    for offset in (0, 1, 2):
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="structure",
            subject_type="inferred_structure", subject_id=uuid.uuid4(),
            surface="inbox", now=NOW + timedelta(hours=2 + offset),
        )
        assert entry is not None and reason is None
        await record_ask_verdict(
            session, mock_user.id, subject_type="inferred_structure",
            subject_id=entry.subject_id, verdict="ratified",
            now=NOW + timedelta(hours=3 + offset),
        )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_forming_phase_also_uncapped(session, mock_user) -> None:
    start = NOW + timedelta(days=20)  # forming phase label
    await _flood_commitments(session, mock_user.id, count=9, at=start)
    for offset in (0, 1, 2, 3):
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="structure",
            subject_type="inferred_structure", subject_id=uuid.uuid4(),
            surface="inbox", now=start + timedelta(hours=offset),
        )
        assert entry is not None and reason is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_batch_is_one_card_and_structure_still_surfaces(
    session, mock_user,
) -> None:
    # One photographed board = 10 cards, one batch charge, one card
    # shown -- and structure surfaces beside it, uncapped.
    await _flood_commitments(
        session, mock_user.id, count=10, at=NOW, batch=uuid.uuid4())
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", now=NOW + timedelta(hours=1),
    )
    assert entry is not None, reason


@pytest.mark.asyncio
@pytest.mark.integration
async def test_outstanding_depth_is_not_capped(session, mock_user) -> None:
    # DG: outstanding <=3 is gone; an ignorer's unanswered pile hides
    # nothing new. Ranking + waiting count handle volume.
    for index in range(6):
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="commitment",
            subject_type="review_item", subject_id=uuid.uuid4(),
            surface="inbox", now=NOW + timedelta(hours=index),
        )
        assert entry is not None and reason is None
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", now=NOW + timedelta(hours=7),
    )
    assert entry is not None, reason


def _item(kind, title, *, confidence=0.95, payload=None):
    return ReviewItem(
        id=uuid.uuid4(), user_id=uuid.uuid4(), kind=kind,
        source_type="test", source_id=uuid.uuid4(), title=title,
        confidence=confidence, payload=payload or {}, status="pending",
    )


@pytest.mark.unit
def test_provisional_safety_excludes_identity_sensitive_conflict_lowconf() -> None:
    today = date(2027, 1, 4)
    preview = {
        "source_available": True, "due_date": "2027-01-05",
        "confidence": 0.95, "flags": [],
    }
    safe = _item("claim_confirmation", "Confirm this task: Lab report")
    items = [
        safe,
        _item("inferred_structure", "Looks like work is Acme"),
        _item("entity_merge", "Merge Maya and Maya Rivera?"),
        _item("claim_conflict", "Confirm this task: Lab report"),
        _item("claim_confirmation", "Confirm this task: Therapy appointment"),
        _item("claim_confirmation", "Confirm this task: Maybe essay",
              confidence=0.5),
        _item("source_obligation", "Track this obligation? Cancelled lab",
              payload={"cancellation": {"commitment_id": str(uuid.uuid4())}}),
    ]
    previews = {item.id: {**preview, "title": None} for item in items}
    entries = escalation_entries(items, previews, now=NOW, today=today)
    # DK/DL contract: identity/conflict/cancellation still excluded;
    # coin-flip-floor confidence (0.5) names hedged, and a sensitive
    # title names to the owner hedged + annotated owner-only (the
    # push/grant walls, not this owner surface, keep it count-only).
    assert [e["title"] for e in entries] == [
        "Lab report", "Maybe essay", "Therapy appointment"]
    assert entries[0]["provisional"] is True
    assert entries[0]["hedge"].startswith("Possible deadline (not confirmed):")
    therapy = entries[2]
    assert therapy["owner_only"] is True
    assert therapy["broadcast_safe"] is False


async def _seed_source_obligation(session, user, *, title, due):
    capture = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 1, 18, 0), timezone=ZONE,
        text_content=f"{title} due {due.strftime('%B')} {due.day}, {due.year}",
    )
    session.add(capture)
    await session.flush()
    quote = f"{title} due {due.strftime('%B')} {due.day}, {due.year}."
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": "2027-01-01T18:00:00", "timezone": ZONE,
            "capture_id": str(capture.id),
            "proposed_action": {
                "title": title, "intent": "obligation", "operation": "track",
                "due_expression": f"due {due.strftime('%B')} {due.day}, {due.year}",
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
        # Production mint shape (inbox.review_source_obligation_claim
        # carries due_date/due_local_date; DP urgency ranks on it).
        payload={"claim_id": str(claim.id),
                 "due_date": due.isoformat(),
                 "due_local_date": due.isoformat()},
        consequential=True,
        confidence=0.95,
    )
    session.add(item)
    await session.commit()
    return item


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ignorer_gets_hedged_brief_and_digest_without_ratification(
    session, mock_user: User,
) -> None:
    session.add(PlanningProfile(owner_user_id=mock_user.id, timezone=ZONE))
    await session.commit()
    await _seed_source_obligation(
        session, mock_user, title="Physics problem set 7", due=date(2027, 1, 5))
    # Email-shaped commitment claim, never triaged.
    session.add(ReviewItem(
        user_id=mock_user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Confirm this task: Submit grant report",
        payload={"due_date": "2027-01-06"}, confidence=0.9,
        consequential=True,
    ))
    # Discovered school work, still only suggested.
    suggested = Commitment(
        owner_user_id=mock_user.id, title="History essay", status="suggested",
        due_at=datetime(2027, 1, 6, 23, 59),
        data={"due_date": "2027-01-06"}, confidence=0.9,
    )
    session.add(suggested)
    await session.flush()
    session.add(ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        source_type="commitment", source_id=suggested.id,
        title="Review discovered work: History essay",
        payload={"commitment_id": str(suggested.id)}, consequential=True,
    ))
    # Identity proposal: silence must never surface/ratify it here.
    session.add(ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=uuid.uuid4(),
        title="Looks like work is Acme", payload={"due_date": "2027-01-05"},
        confidence=0.99,
    ))
    await session.commit()

    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=True, area_ids=[],
    )
    session.add(grant)
    await session.commit()

    brief = await compile_context_brief(session, grant, max_chars=8000, now=NOW)
    titles = {e["title"] for e in brief["unaccepted_due"]}
    assert titles == {
        "Physics problem set 7", "Submit grant report", "History essay"}
    assert all(e["provisional"] and "not confirmed" in e["hedge"]
               for e in brief["unaccepted_due"])
    assert brief["provisional_obligation_count"] == 3
    assert "Acme" not in json.dumps(brief["unaccepted_due"])
    # DG: brief surfaces count + top ranked ask (structure title
    # never named); wake script keeps its neutral trailing count.
    assert brief["pending_inbox_count"] == 4
    assert brief["inbox_review"]["count"] == 4
    assert brief["inbox_review"]["top"]["title"] == (
        "Track this obligation? Physics problem set 7")
    assert any("4 to review in your Inbox, top:" in line
               for line in brief["highlights"])
    assert "Acme" not in json.dumps(brief["inbox_review"])
    assert any("Possible deadline (not confirmed): Physics problem set 7"
               in line for line in brief["highlights"])

    compact = await compile_context_brief(
        session, grant, max_chars=900, mode="compact", now=NOW)
    assert compact["inbox_review"]["count"] == 4
    assert compact["inbox_review"]["top"]["title"] == (
        "Track this obligation? Physics problem set 7")
    assert compact["unaccepted_due"]
    assert all(e["provisional"] for e in compact["unaccepted_due"])
    script = render_wake_script(compact)
    assert script is not None
    assert "possible deadline(s), not confirmed" in script
    # Pending survives only as a neutral trailing count (RT-08).
    assert script.index("possible deadline") < script.index(
        "waiting for confirmation")

    # Reminder digest without ever opening the Inbox.
    result = await sweep_inbox_escalations(session, mock_user.id, now=NOW)
    await session.commit()
    assert {e["title"] for e in result["escalated"]} == titles
    notices = list((await session.execute(select(Notification).where(
        Notification.kind == "inbox_escalation"))).scalars())
    assert len(notices) == 1
    assert "not confirmed" in (notices[0].title or "")
    assert "Possible deadline (not confirmed): Physics problem set 7" in (
        notices[0].body or "")

    # Nothing was ratified/materialized by surfacing: items stay
    # pending, the suggested commitment stays suggested, and no new
    # tracked commitment was minted for the other two.
    items = list((await session.execute(select(ReviewItem))).scalars())
    assert all(item.status == "pending" for item in items)
    commitments = list((await session.execute(select(Commitment))).scalars())
    assert [(c.title, c.status) for c in commitments] == [
        ("History essay", "suggested")]
