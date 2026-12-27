"""Integration-21 cross-walls: DD x BW/DC/DB/CZ2/AT.

DD (smoke c20) makes attribution exempt from the cold caps (max 1
outstanding, charged/stamped), extends the structure reserve to a
visible pending card, widens the held-due hedge to deadline-local
due-tomorrow + post-reject still-held rows, and makes the held push
append-only. Pinned against the walls it touches: the exemption
stamp is honest (absent inside caps, present only when caps would
have denied, sequential decided piles each stamped and counted,
max 1 outstanding), steady stays exact (displacement net cards =
all-30 cap, no cold stamp leaks), held exclusions/leak walls hold
for the new row shapes (weak interpretation excluded, weak column
confidence counted, negated/conditional/cancelled/unresolved/
sensitive uncounted, scoped grant sees neither count nor title),
structure resumes on reserve expiry from the first ask (ensure
retries never refresh it) and immediately when the visible pile
was decided elsewhere, and held append never resurrects a
delivered digest or mutates one under attention-off.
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
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import (
    ask_load_summary,
    check_and_record_ask,
    record_ask_verdict,
)
from app.services.attention import set_attention_settings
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


async def _ledger(session, user):
    return list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == user.id))).scalars())


async def _spend_cold_cap(session, user):
    """c20 shape: decided structure + 2 digests spend cold all-cap 3."""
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
    for _ in range(2):
        entry, reason = await check_and_record_ask(
            session, user.id, ask_class="commitment",
            subject_type="review_item", subject_id=uuid.uuid4(),
            surface="inbox", batch_id=uuid.uuid4(), now=BASE)
        assert entry is not None, reason
    await session.commit()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dd_stamp_honest_inside_caps(session, mock_user):
    """DD x BW honesty: inside the cold caps there is no exemption
    to stamp -- attribution charge named, cold_exempt absent from
    ledger snapshot and card payload alike."""
    await _profile(session, mock_user)
    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), greeting="Maya Chen",
        at=BASE + timedelta(hours=1))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=1))
    await session.commit()
    pending = [c for c in cards if c.status == "pending"]
    assert len(pending) == 1
    assert not (pending[0].payload or {}).get("ask_deferred")
    assert "attribution_cold_exempt" not in (
        (pending[0].payload or {}).get("ask_ledger") or {})
    ledger = await _ledger(session, mock_user)
    assert len(ledger) == 1
    assert (ledger[0].snapshot or {}).get("attribution") is True
    assert not (ledger[0].snapshot or {}).get("attribution_cold_exempt")
    summary = ask_load_summary(ledger)
    assert summary["cards"] == 1 and summary["member_rows"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dd_sequential_exempt_each_stamped_counted(session, mock_user):
    """DD x BW cap+1 honesty across sequential piles: each decided
    pile frees the single outstanding slot, the next pile surfaces
    exempt again -- every exempt card stamped (ledger + payload),
    counted in cards/member_rows, never two outstanding, and the
    exempt charge consumes room for later non-attribution asks."""
    await _profile(session, mock_user)
    await _spend_cold_cap(session, mock_user)
    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), greeting="Maya Chen",
        at=BASE + timedelta(hours=2))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    first = [c for c in cards if c.status == "pending"][0]
    assert ((first.payload or {}).get("ask_ledger") or {}).get(
        "attribution_cold_exempt") is True
    summary = ask_load_summary(await _ledger(session, mock_user))
    assert summary["cards"] == 4 and summary["member_rows"] == 4, summary

    await decide_review_item(session, first, "accept")
    await session.commit()
    await _held_capture(
        session, mock_user, title="Finish Calculus problem set 3",
        due=date(2027, 1, 12), greeting="Robin Ashford",
        at=BASE + timedelta(hours=3))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=3))
    await session.commit()
    second = [c for c in cards if c.status == "pending"
              and (c.payload or {}).get("guessed_label") == "Robin Ashford"]
    assert second and not (second[0].payload or {}).get("ask_deferred")
    assert ((second[0].payload or {}).get("ask_ledger") or {}).get(
        "attribution_cold_exempt") is True
    ledger = await _ledger(session, mock_user)
    exempt = [e for e in ledger
              if (e.snapshot or {}).get("attribution_cold_exempt")]
    assert len(exempt) == 2, [(e.ask_class, e.snapshot) for e in ledger]
    assert len([e for e in exempt if e.verdict is None]) == 1
    summary = ask_load_summary(ledger)
    # Cold cap 3 + 2 sequential decided-pile exemptions, all counted.
    assert summary["cards"] == 5 and summary["member_rows"] == 5, summary
    # The exempt charges are real cap consumption, not free cards.
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="commitment",
        subject_type="review_item", subject_id=uuid.uuid4(),
        surface="inbox", batch_id=uuid.uuid4(),
        now=BASE + timedelta(hours=4))
    await session.commit()
    assert entry is None and reason is not None, reason


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dd_steady_displacement_exact_no_cold_stamp(session, mock_user):
    """DD x DC/BW steady exact: no cold exemption in steady; the
    attribution card displaces a pending structure ask and net
    cards stay at the all-30 cap 4, member_rows 5, attribution
    stamped but never cold_exempt."""
    await _profile(session, mock_user, age_days=120)
    structure_id = uuid.uuid4()
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=structure_id,
        surface="inbox", value_score=0.8, now=BASE)
    assert entry is not None, reason
    session.add(ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=structure_id,
        title="You seem to have a Physics project", payload={},
        consequential=False, confidence=0.8))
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
    assert ask_load_summary(await _ledger(session, mock_user))["cards"] == 4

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
    ledger = await _ledger(session, mock_user)
    summary = ask_load_summary(ledger)
    assert summary["cards"] == 4, summary  # steady all-30 exact
    assert summary["member_rows"] == 5, summary
    attribution = [e for e in ledger
                   if (e.snapshot or {}).get("attribution")]
    assert len(attribution) == 1
    assert not (attribution[0].snapshot or {}).get(
        "attribution_cold_exempt")
    assert attribution[0].budget_phase == "steady"
    displaced = [e for e in ledger
                 if (e.snapshot or {}).get("attribution_displaced")]
    assert len(displaced) == 1 and displaced[0].verdict == "deferred"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dd_held_exclusions_and_scoped_no_leak(session, mock_user):
    """DD x CZ2/scoped: post-reject still-held row counts (weak
    column confidence, strong interpretation); weak interpretation,
    negated/conditional flags+blockers, cancellation, unresolved
    date, and sensitive rows never count; a scoped grant gets
    neither the count nor any held title."""
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    counted = _held_row(
        mock_user, "Submit Physics lab report 1", due,
        attribution_pending=False, interpretation_confidence=0.9)
    counted.confidence = 0.4  # weak-by-design attribution confidence
    session.add_all([
        counted,
        _held_row(mock_user, "Weak reading obligation", due,
                  interpretation_confidence=0.5),
        _held_row(mock_user, "Cancelled workshop seat", due,
                  cancellation=True),
        _held_row(mock_user, "Unresolved date errand", due,
                  date_status="unknown"),
        _held_row(mock_user, "Negated permit renewal", due,
                  flags=["negated"]),
        _held_row(mock_user, "Conditional grant draft", due,
                  blockers=["conditional_obligation"]),
        _held_row(mock_user, "Therapy Tuesdays booking", due),
    ])
    area = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add(area)
    await session.commit()

    signal = await held_due_signal(
        session, mock_user.id, today=date(2027, 1, 6))
    assert signal == {
        "count": 1, "undecided_count": 0, "window": "tomorrow",
        "message": "1 held item due tomorrow -- still held"}, signal

    scoped = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Scoped", token_prefix="llg_z",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=False, area_ids=[str(area.id)])
    session.add(scoped)
    await session.commit()
    for mode_kwargs in ({"moment": "morning"}, {"moment": "wake"}):
        brief = await compile_context_brief(
            session, scoped, max_chars=4000, now=BASE, **mode_kwargs)
        assert not brief.get("held_due"), brief
        blob = json.dumps(brief)
        for secret in ("held item", "Physics lab", "Weak reading",
                       "Cancelled workshop", "Unresolved date",
                       "Negated permit", "Conditional grant", "Therapy"):
            assert secret not in blob, (mode_kwargs, secret, blob)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dd_structure_resume_expiry_and_stale_visible(
        session, mock_user):
    """DD x DB/DC structure resume: a visible pending card reserves
    structure until 10d from its first ask (ensure retries at day 5
    never refresh the clock), then structure resumes undecided;
    a visible card whose pile was decided elsewhere never reserves."""
    await _profile(session, mock_user)
    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 20), greeting="Maya Chen", at=BASE)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    card = [c for c in cards if c.status == "pending"][0]
    assert not (card.payload or {}).get("ask_deferred")
    since = (card.payload or {}).get("attribution_since")
    assert since

    await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(days=5))
    await session.commit()
    await session.refresh(card)
    assert (card.payload or {}).get("attribution_since") == since

    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=8))
    await session.commit()
    assert entry is None and reason == "attribution_reserve", reason

    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=11))
    await session.commit()
    assert entry is not None, reason  # expiry: resume, card undecided
    await session.refresh(card)
    assert card.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dd_stale_visible_card_never_reserves(session, mock_user):
    """DD x DB/CV: pile decided on another door while its card is
    still pending/visible -- structure asks are not reserved."""
    await _profile(session, mock_user)
    capture, _held = await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 20), greeting="Maya Chen", at=BASE)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE)
    await session.commit()
    card = [c for c in cards if c.status == "pending"][0]
    assert not (card.payload or {}).get("ask_deferred")

    capture.actor_kind = "owner"
    capture.attribution_source = "explicit"
    session.add(capture)
    await session.commit()

    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8,
        now=BASE + timedelta(days=1))
    await session.commit()
    assert entry is not None, reason


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dd_held_append_never_resurrects_or_bypasses_attention(
        session, mock_user):
    """DD x AT/CZ2 append-only walls: held-due never resurrects a
    delivered digest and never mutates a pending digest while
    attention is off; no held title in any digest surface."""
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1", due),
        Commitment(
            owner_user_id=mock_user.id, title="Submit history essay",
            status="suggested",
            data={"due_date": due.isoformat(),
                  "due_local_date": due.isoformat(),
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "interpretation_confidence": 0.9}),
    ])
    await session.commit()
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None, result
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "1 held item due tomorrow" in (digest.body or "")
    assert "Physics lab" not in json.dumps(
        {"t": digest.title, "b": digest.body, "p": digest.payload})

    # Attention off: a re-sweep must not append/mutate the digest.
    body_before = digest.body
    await set_attention_settings(session, mock_user.id, level="off")
    await session.commit()
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(hours=1))
    await session.commit()
    assert result["suppressed_reason"] == "attention_off", result
    assert result["notification_id"] is None
    await session.refresh(digest)
    assert digest.body == body_before

    # Delivered digest is never resurrected by held-due alone.
    await set_attention_settings(session, mock_user.id, level="digest")
    digest.status = "delivered"
    session.add(digest)
    named = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id,
        Commitment.title == "Submit history essay"))).scalars())[0]
    named.status = "completed"
    session.add(named)
    await session.commit()
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    assert result["held_due"]["count"] == 1, result
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] == "held_due_no_digest", result
    await session.refresh(digest)
    assert digest.status == "delivered" and digest.body == body_before
    notices = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id,
        Notification.kind == "inbox_escalation"))).scalars())
    assert len(notices) == 1, notices
