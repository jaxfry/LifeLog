"""Megaloop DC: earlier attribution + hedged held-due signal (smoke c19).

c19: DB's reserve worked but release landed day 9-10, missing brief
dues days 4-8; still-held due items were unnamed; structure ratified
0 under the reserve. Diagnosis pinned here: the reserve was reactive
(only after a card deferred) and narrow (only blocked *future*
structure asks) -- the cold all-cap (3/7d) was already spent by one
structure ask + two commitment digests, so surfacing waited for the
rolling 7d window to expire plus the next ensure trigger.

Fix policy: an attribution card displaces a pending undecided
inferred-structure ask (never a commitment digest / named S1) inside
the exact BW caps; the reserve expires on decision or after a bounded
window so structure asks resume; brief/push carry a count-only
held-due hedge (count + due window, never a held title/label), with
the count in overflow.unaccepted_due for scorer overflow credit.
Synthetic only; ``now`` injected.
"""

import json
import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import (
    ask_load_summary,
    check_and_record_ask,
    record_ask_verdict,
)
from app.services.escalation import sweep_inbox_escalations
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    ensure_attribution_review_cards,
    quarantine_proposal,
    track_owner_obligation,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 18, 0)  # naive UTC; owner-local Jan 6 10:00


async def _profile(session, user, *, age_days=2):
    for existing in list((await session.execute(select(PlanningProfile).where(
            PlanningProfile.owner_user_id == user.id))).scalars()):
        await session.delete(existing)
    await session.flush()
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    user.created_at = BASE - timedelta(days=age_days)
    session.add(user)
    await session.commit()


async def _grant(session, user):
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return grant


async def _held_capture(session, user, *, title, due, greeting, at):
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=at, timezone=ZONE, intent=title,
        text_content=f"Hi {greeting},\n\nReminder: {title} is due "
                     f"{due.isoformat()}.",
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label=greeting,
        evidence=["addressed to a named person"], reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(session, capture, user.username)
    await session.commit()
    return capture, held


def _held_row(user, title, due, **data):
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "attribution_pending": True, "quarantined": True, **data})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attribution_displaces_pending_structure_day_one(
    session, mock_user,
):
    """Caps spent by structure+digests: pile surfaces same day anyway.

    Forming phase (DD's cold exemption does not apply): the pending
    inferred-structure ask is displaced/deferred (its ledger row
    stays as a measured deferred/displaced row); the two commitment
    digest charges are never displaced; net visible cards stay
    inside the caps.
    """
    await _profile(session, mock_user, age_days=20)
    structure_id = uuid.uuid4()
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=structure_id,
        surface="inbox", value_score=0.8, now=BASE)
    assert entry is not None, reason
    structure_card = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=structure_id,
        title="You seem to have a Physics project", payload={},
        consequential=False, confidence=0.8)
    session.add(structure_card)
    for _ in range(2):
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="commitment",
            subject_type="review_item", subject_id=uuid.uuid4(),
            surface="inbox", batch_id=uuid.uuid4(), now=BASE)
        assert entry is not None, reason
    await session.commit()

    _cap, _held = await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), greeting="Maya Chen",
        at=BASE + timedelta(hours=1))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=1))
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert not (pending[0].payload or {}).get("ask_deferred"), (
        pending[0].payload)
    assert "Physics lab" not in (pending[0].title or "")

    await session.refresh(structure_card)
    deferred = (structure_card.payload or {}).get("ask_deferred") or {}
    assert deferred.get("reason") == "attribution_displaced", deferred
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    summary = ask_load_summary(ledger)
    # Net visible cards inside caps; displaced row still in the
    # ledger as a measured member row, verdict deferred.
    assert summary["cards"] == 3, summary
    assert summary["member_rows"] == 4, summary
    displaced = [e for e in ledger
                 if (e.snapshot or {}).get("attribution_displaced")]
    assert len(displaced) == 1
    assert displaced[0].verdict == "deferred"
    assert displaced[0].ask_class == "structure"
    commitment = [e for e in ledger if e.ask_class == "commitment"]
    assert len(commitment) == 2
    assert all(e.verdict is None for e in commitment)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reserve_expires_bounded_structure_resumes(
    session, mock_user,
):
    """DD: attribution surfaces exempt; reserve blocks, then expires.

    Decided structure + 2 digests spent the cold cap, yet the pile
    surfaces day 0 (cold exemption). Inferred structure is denied
    while the attribution decision is pending; after the bounded
    reserve window structure asks resume even though the pile is
    still undecided (starvation bound).
    """
    await _profile(session, mock_user)
    decided_id = uuid.uuid4()
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=decided_id,
        surface="inbox", value_score=0.8, now=BASE)
    assert entry is not None, reason
    await record_ask_verdict(
        session, mock_user.id, subject_type="inferred_structure",
        subject_id=decided_id, verdict="ratified",
        now=BASE + timedelta(hours=1))
    for _ in range(2):
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="commitment",
            subject_type="review_item", subject_id=uuid.uuid4(),
            surface="inbox", batch_id=uuid.uuid4(), now=BASE)
        assert entry is not None, reason
    await session.commit()

    _cap, _held = await _held_capture(
        session, mock_user, title="Finish Calculus problem set 2",
        due=date(2027, 1, 20), greeting="Maya Chen",
        at=BASE + timedelta(hours=2))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert not (pending[0].payload or {}).get("ask_deferred"), pending[0].payload

    # Reserve live: inferred structure may not jump the decision.
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=3))
    await session.commit()
    assert entry is None and reason == "attribution_reserve", reason

    # Bounded expiry: structure resumes by day 11 (reserve max 10d
    # from first ask) even though the pile is undecided. Decide the
    # digest cards first: outstanding depth is exact too, and the
    # exempt attribution charge honestly occupies one slot.
    for digest in list((await session.execute(select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id,
            AskLedgerEntry.ask_class == "commitment"))).scalars()):
        await record_ask_verdict(
            session, mock_user.id, subject_type="review_item",
            subject_id=digest.subject_id, verdict="ratified",
            now=BASE + timedelta(days=4))
    await session.commit()
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=11))
    await session.commit()
    assert entry is not None, reason


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_held_due_hedge_count_only(session, mock_user):
    """Still-held due items: count + window, never title/label.

    Two held obligations due tomorrow (plus an identity twin and a
    sensitive held row, both excluded from the count) surface as a
    hedged held_due signal in full and compact briefs, credited in
    overflow.unaccepted_due for the scorer's overflow-credit rule.
    """
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1", due),
        _held_row(mock_user, "Submit Physics lab report 1", due),
        _held_row(mock_user, "Finish Calculus problem set 3", due),
        _held_row(mock_user, "Therapy Tuesdays booking", due),
        _held_row(mock_user, "Pay Robin Ashford invoice",
                  date(2027, 1, 20)),
    ])
    await session.commit()
    grant = await _grant(session, mock_user)
    for mode_kwargs in ({"moment": "morning"}, {"moment": "wake"}):
        brief = await compile_context_brief(
            session, grant, max_chars=4000, now=BASE, **mode_kwargs)
        held = brief.get("held_due") or {}
        assert held.get("count") == 2, brief
        assert held.get("window") == "tomorrow", held
        assert "2 held items due tomorrow" in held.get("message", "")
        assert "decide attribution" in held.get("message", "")
        assert (brief.get("overflow") or {}).get(
            "unaccepted_due", 0) >= 2, brief.get("overflow")
        blob = json.dumps(brief)
        for secret in ("Physics lab", "Calculus", "Therapy",
                       "Robin Ashford", "Maya"):
            assert secret not in blob, (mode_kwargs, secret)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_push_held_due_count_only_quiet_clamped(session, mock_user):
    """Count-only held push appends to a named digest, quiet-clamped.

    DD: held-only never pushes standalone. With a named provisional
    entry, the digest fires hedged (count + window appended, no
    held title/label), and a night sweep clamps to 08:00 local
    instead of buzzing.
    """
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1", due),
        _held_row(mock_user, "Finish Calculus problem set 3", due),
        Commitment(
            owner_user_id=mock_user.id, title="Submit history essay",
            status="suggested",
            data={"due_date": due.isoformat(),
                  "due_local_date": due.isoformat(),
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "interpretation_confidence": 0.9}),
    ])
    await session.commit()

    # 23:00 owner-local Jan 6 = Jan 7 07:00 UTC: night guard clamps.
    night = datetime(2027, 1, 7, 7, 0)
    result = await sweep_inbox_escalations(session, mock_user.id, now=night)
    await session.commit()
    assert result["notification_id"] is not None, result
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "history essay" in (digest.title or digest.body or "")
    assert "2 held items due" in (digest.body or ""), digest.body
    assert "decide attribution" in (digest.body or "")
    blob = json.dumps({
        "title": digest.title, "body": digest.body,
        "payload": digest.payload})
    for secret in ("Physics lab", "Calculus"):
        assert secret not in blob, secret
    assert (digest.payload or {}).get("held_due", {}).get("count") == 2
    # Night guard clamps to the morning, never the night moment.
    assert digest.scheduled_for > night
    assert digest.scheduled_for >= datetime(2027, 1, 7, 15, 0), (
        digest.scheduled_for)
