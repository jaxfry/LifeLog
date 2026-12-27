"""Megaloop DD: attribution-first + hedge window (smoke c20).

c20: brief due 0.643/0.909 FAIL, push S1 1.0 but p1 precision 0.727
(3 standalone held-due pushes), attribution day 8/9 -- displacement
never fired because the cold all-cap was spent by *decided* asks +
commitment digests, nothing pending to displace; structure ratified 0.

Fix semantics pinned here:
1. Attribution is exempt from the cold all-cap (max 1 outstanding
   attribution card), charged and counted exactly in the ledger /
   member_rows, so net visible cards stay bounded (+1) and honest.
   Steady phase has no exemption: attribution counts inside <=4/30d.
   Non-attribution structure asks wait while an attribution card is
   pending (visible or deferred) and resume on decision/expiry.
2. Held hedge window includes due-tomorrow in deadline-local time
   (never the UTC date), continues count-only after a pile is
   rejected (still-held, no titles), sensitive/conditional excluded.
3. Held-due push appends to a named digest when one exists;
   DE (c21 ignorer) allows one standalone count-only urgent push
   per day when undecided, due <=48h, and no digest to append to.
   Caps/quiet/night intact either way.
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
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import (
    ask_load_summary,
    check_and_record_ask,
    record_ask_verdict,
)
from app.services.escalation import sweep_inbox_escalations
from app.services.inbox import decide_review_item
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    ensure_attribution_review_cards,
    held_due_signal,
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
        owner_user_id=user.id, name="Solace", token_prefix="llg_dd",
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


async def _spend_decided_plus_digests(session, user, *, digests=2):
    """c20 shape: cold all-cap spent, nothing pending to displace."""
    decided_id = uuid.uuid4()
    entry, reason = await check_and_record_ask(
        session, user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=decided_id,
        surface="inbox", value_score=0.8, now=BASE)
    assert entry is not None, reason
    await record_ask_verdict(
        session, user.id, subject_type="inferred_structure",
        subject_id=decided_id, verdict="ratified",
        now=BASE + timedelta(hours=1))
    for _ in range(digests):
        entry, reason = await check_and_record_ask(
            session, user.id, ask_class="commitment",
            subject_type="review_item", subject_id=uuid.uuid4(),
            surface="inbox", batch_id=uuid.uuid4(), now=BASE)
        assert entry is not None, reason
    await session.commit()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attribution_surfaces_day0_cap_spent_decided_digests(
    session, mock_user,
):
    """Decided + digests spent the cold cap: pile still surfaces day 0.

    Bounded honesty: exactly one outstanding attribution card, its
    charge is in the ledger/member_rows (cards = cap 3 + 1 exempt),
    a second pile defers until the first is decided, structure asks
    wait while attribution is pending and resume after decision.
    """
    await _profile(session, mock_user)
    await _spend_decided_plus_digests(session, mock_user)
    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), greeting="Maya Chen",
        at=BASE + timedelta(hours=2))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert not (pending[0].payload or {}).get("ask_deferred"), (
        pending[0].payload)
    assert "Physics lab" not in (pending[0].title or "")

    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    summary = ask_load_summary(ledger)
    assert summary["cards"] == 4, summary  # cold cap 3 + 1 exempt
    assert summary["member_rows"] == 4, summary
    exempt = [e for e in ledger
              if (e.snapshot or {}).get("attribution_cold_exempt")]
    assert len(exempt) == 1 and exempt[0].verdict is None

    # Max 1 outstanding: a second pile defers, invisibly, meanwhile.
    await _held_capture(
        session, mock_user, title="Finish Calculus problem set 3",
        due=date(2027, 1, 12), greeting="Robin Ashford",
        at=BASE + timedelta(hours=3))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=3))
    await session.commit()
    by_label = {(c.payload or {}).get("guessed_label"): c for c in cards
                if c.status == "pending"}
    assert not (by_label["Maya Chen"].payload or {}).get("ask_deferred")
    deferred = (by_label["Robin Ashford"].payload or {}).get(
        "ask_deferred") or {}
    assert deferred.get("reason") == "attribution_outstanding_cap", deferred

    # Structure waits while attribution is pending (even after the
    # rolling window frees cap room), resumes once decided.
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=8))
    await session.commit()
    assert entry is None and reason == "attribution_reserve", reason

    await decide_review_item(session, by_label["Maya Chen"], "accept")
    await session.commit()
    # Second pile now surfaces on the next ensure trigger.
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(days=8))
    await session.commit()
    robin = [c for c in cards if c.status == "pending"
             and (c.payload or {}).get("guessed_label") == "Robin Ashford"]
    assert robin and not (robin[0].payload or {}).get("ask_deferred"), robin
    await decide_review_item(session, robin[0], "accept")
    await session.commit()

    # Next day: the attribution charge itself counts against the
    # structure daily cap on decision day; reserve lifted, caps exact.
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=9))
    await session.commit()
    assert entry is not None, reason


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attribution_steady_counts_inside_cap_no_exemption(
    session, mock_user,
):
    """Steady <=4/30d is exact: no cold exemption leaks into steady."""
    await _profile(session, mock_user, age_days=120)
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
    for _ in range(3):
        subject_id = uuid.uuid4()
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="commitment",
            subject_type="review_item", subject_id=subject_id,
            surface="inbox", batch_id=uuid.uuid4(), now=BASE)
        assert entry is not None, reason
        await record_ask_verdict(
            session, mock_user.id, subject_type="review_item",
            subject_id=subject_id, verdict="ratified",
            now=BASE + timedelta(hours=1))
    await session.commit()

    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), greeting="Maya Chen",
        at=BASE + timedelta(hours=2))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert (pending[0].payload or {}).get("ask_deferred"), pending[0].payload
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    summary = ask_load_summary(ledger)
    assert summary["cards"] == 4, summary
    assert summary["member_rows"] == 4, summary


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_hedge_due_tomorrow_local_and_post_reject(
    session, mock_user,
):
    """Due-tomorrow (deadline-local) hedges; post-reject still counts.

    Sensitive and conditional held rows are never counted; no held
    title/label appears in the brief at any point.
    """
    await _profile(session, mock_user)
    # Due Jan 7 23:59 Vancouver = Jan 8 06:59 UTC: UTC date reads
    # day-after-tomorrow, deadline-local date is tomorrow.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Submit Physics lab report 1",
        status="suggested", due_at=datetime(2027, 1, 8, 6, 59),
        data={"deadline_timezone": ZONE, "date_status": "resolved",
              "attribution_pending": True, "quarantined": True}))
    due = date(2027, 1, 7)
    session.add_all([
        _held_row(mock_user, "Therapy Tuesdays booking", due),
        _held_row(mock_user, "Maybe submit grant draft", due,
                  flags=["conditional"]),
        _held_row(mock_user, "Possibly renew permit", due,
                  modality="possible"),
    ])
    await session.commit()
    signal = await held_due_signal(
        session, mock_user.id, today=date(2027, 1, 6))
    assert signal is not None, signal
    assert signal["count"] == 1, signal
    assert signal["window"] == "tomorrow", signal

    # Post-reject: pile decided "not mine", row still held -- the
    # count hedge continues (still-held wording, never a title).
    _cap, held = await _held_capture(
        session, mock_user, title="Finish Calculus problem set 3",
        due=date(2027, 1, 7), greeting="Maya Chen", at=BASE)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert len(cards) == 1
    await decide_review_item(session, cards[0], "reject")
    await session.commit()
    await session.refresh(held)
    assert (held.data or {}).get("quarantined") is True

    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, max_chars=4000, now=BASE, moment="morning")
    held_due = brief.get("held_due") or {}
    # Physics (undecided) + Calculus (post-reject still-held).
    assert held_due.get("count") == 2, brief
    assert held_due.get("window") == "tomorrow", held_due
    assert (brief.get("overflow") or {}).get("unaccepted_due", 0) >= 2
    blob = json.dumps(brief)
    for secret in ("Physics lab", "Calculus", "Therapy", "grant draft",
                   "permit", "Maya"):
        assert secret not in blob, secret


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_push_appends_to_digest_standalone_bounded(
    session, mock_user,
):
    """Count-only held push rides a named digest; DE: alone, an
    undecided pile due <=48h earns one standalone count push/day."""
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1", due),
        _held_row(mock_user, "Finish Calculus problem set 3", due),
    ])
    await session.commit()

    # Held-only: one standalone count push; a same-day re-sweep
    # updates it, never a second push (1/day bound).
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["held_due"]["count"] == 2, result
    assert result["notification_id"] is not None, result
    standalone = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "2 held items due tomorrow" in (standalone.title or "")
    blob = json.dumps({"title": standalone.title,
                       "body": standalone.body,
                       "payload": standalone.payload})
    for secret in ("Physics lab", "Calculus"):
        assert secret not in blob, secret
    again = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(hours=1))
    await session.commit()
    assert again["notification_id"] == result["notification_id"], again
    notices = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id))).scalars())
    assert len(notices) == 1, notices

    # A named provisional digest exists: held count appends to it.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Submit history essay",
        status="suggested",
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "interpretation_confidence": 0.9}))
    await session.commit()
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None, result
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "history essay" in (digest.title or digest.body or "")
    assert "2 held items due tomorrow" in (digest.body or ""), digest.body
    assert (digest.payload or {}).get("held_due", {}).get("count") == 2
    blob = json.dumps({"title": digest.title, "body": digest.body,
                       "payload": digest.payload})
    for secret in ("Physics lab", "Calculus"):
        assert secret not in blob, secret

    # Re-sweep appends/updates the same digest, never a second push.
    again = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(hours=1))
    await session.commit()
    assert again["notification_id"] == result["notification_id"], again
    notices = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id,
        Notification.kind == "inbox_escalation"))).scalars())
    assert len(notices) == 1, notices
