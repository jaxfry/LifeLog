"""Integration-20 cross-walls: DC x BW/DA/DB/CZ/AT/CM/CV.

DC displacement + bounded reserve + count-only held-due hedge, pinned
against the walls it touches: caps stay exact in *visible* cards (a
displaced inferred-structure card must actually leave the Inbox list
and must not be charge-free backfilled by surface_proposals), a
displacement that cannot admit the attribution card hides nothing,
the reserve expiry clock starts at first deferral (repeated ensure
retries must not refresh it), held titles/counts never leak to a
scoped grant, and weak-confidence held rows are not even counted.
Synthetic only; ``now`` injected where the surface allows it.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.models.planning import PlanningProfile
from app.services.amendments import (
    ask_load_summary,
    charge_review_item_ask,
    check_and_record_ask,
    record_ask_verdict,
)
from app.services.inbox import decide_review_item
from app.services.inference import surface_proposals
from app.services.mcp_server import compile_context_brief
from app.services.shared_device import (
    ensure_attribution_review_cards,
    held_due_signal,
    quarantine_proposal,
    track_owner_obligation,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 18, 0)  # naive UTC; owner-local Jan 6 10:00


async def _profile(session, user, *, base=BASE, age_days=2):
    for existing in list((await session.execute(select(PlanningProfile).where(
            PlanningProfile.owner_user_id == user.id))).scalars()):
        await session.delete(existing)
    await session.flush()
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    user.created_at = base - timedelta(days=age_days)
    session.add(user)
    await session.commit()


async def _held_capture(session, user, *, title, due, at):
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=at, timezone=ZONE, intent=title,
        text_content=f"Hi Maya Chen,\n\nReminder: {title} is due "
                     f"{due.isoformat()}.",
        context_hints={"source": "clip", "source_app": "Mail"})
    session.add(capture)
    await session.flush()
    quarantine_proposal(
        capture, guessed_label="Maya Chen",
        evidence=["addressed to a named person"], reason="textual_cue")
    session.add(capture)
    await session.flush()
    held = await track_owner_obligation(session, capture, user.username)
    await session.commit()
    return capture, held


async def _spend_decided_plus_digests(session, user, *, at=BASE):
    """Cold all-cap spent with nothing pending to displace."""
    decided_id = uuid.uuid4()
    entry, reason = await check_and_record_ask(
        session, user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=decided_id,
        surface="inbox", value_score=0.8, now=at)
    assert entry is not None, reason
    await record_ask_verdict(
        session, user.id, subject_type="inferred_structure",
        subject_id=decided_id, verdict="ratified",
        now=at + timedelta(hours=1))
    for _ in range(2):
        entry, reason = await check_and_record_ask(
            session, user.id, ask_class="commitment",
            subject_type="review_item", subject_id=uuid.uuid4(),
            surface="inbox", batch_id=uuid.uuid4(), now=at)
        assert entry is not None, reason
    await session.commit()


def _held_row(user, title, due, **data):
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "attribution_pending": True, "quarantined": True, **data})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dc_reserve_expiry_not_refreshed_by_retries(session, mock_user):
    """DC/DD x DB: expiry runs from first ask, not latest retry.

    ensure_attribution_review_cards retries on every sweep/Inbox
    open; if each retry rewrites the reserve clock, the 10-day
    bound never arrives and structure starves indefinitely (the c19
    ratified-0 watch item, unbounded). DD surfaces the card day 0
    (cold exemption); the reserve still bounds structure delay.
    """
    await _profile(session, mock_user)
    await _spend_decided_plus_digests(session, mock_user)
    await _held_capture(
        session, mock_user, title="Finish Calculus problem set 2",
        due=date(2027, 1, 20), at=BASE + timedelta(hours=2))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    card = [c for c in cards if c.status == "pending"][0]
    assert not (card.payload or {}).get("ask_deferred"), card.payload
    first_at = (card.payload or {})["attribution_since"]

    for day in (3, 6):
        cards = await ensure_attribution_review_cards(
            session, mock_user.id, now=BASE + timedelta(days=day))
        await session.commit()
        card = [c for c in cards if c.status == "pending"][0]
        assert (card.payload or {}).get("attribution_since") == first_at, (
            day, card.payload)
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="structure",
            subject_type="inferred_structure", subject_id=uuid.uuid4(),
            surface="inbox", value_score=0.8,
            now=BASE + timedelta(days=day))
        await session.commit()
        assert entry is None and reason == "attribution_reserve", reason

    # Decide digests: outstanding depth is exact, the exempt
    # attribution charge occupies one slot meanwhile.
    for digest in list((await session.execute(select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id,
            AskLedgerEntry.ask_class == "commitment"))).scalars()):
        await record_ask_verdict(
            session, mock_user.id, subject_type="review_item",
            subject_id=digest.subject_id, verdict="ratified",
            now=BASE + timedelta(days=7))
    await session.commit()
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", value_score=0.8, now=BASE + timedelta(days=11))
    await session.commit()
    assert entry is not None, reason


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dc_displacement_rollback_when_still_denied(session, mock_user):
    """DC/DD x BW: displacement that cannot admit attribution hides nothing.

    Forming phase (no DD cold exemption): all-7 cap spent by two
    decided structure asks + 2 digests; an old outstanding structure
    ask can be withdrawn but frees no weekly slot, so the
    attribution card still defers -- the old card must stay visible
    and its ledger row outstanding, not be hidden gratuitously
    (and its charge silently erased from the caps).
    """
    await _profile(session, mock_user, age_days=40)
    old_id = uuid.uuid4()
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=old_id,
        surface="inbox", value_score=0.8, now=BASE - timedelta(days=20))
    assert entry is not None, reason
    old_card = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=old_id,
        title="You seem to have a Physics project", payload={},
        consequential=False, confidence=0.8)
    session.add(old_card)
    await session.commit()
    # Two decided structure asks + 2 decided digests spend forming
    # all<=4/7d; verdicts free outstanding depth, charges count.
    for offset in (2, 1):
        decided_id = uuid.uuid4()
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="structure",
            subject_type="inferred_structure", subject_id=decided_id,
            surface="inbox", value_score=0.8,
            now=BASE - timedelta(days=offset))
        assert entry is not None, reason
        await record_ask_verdict(
            session, mock_user.id, subject_type="inferred_structure",
            subject_id=decided_id, verdict="ratified",
            now=BASE - timedelta(days=offset) + timedelta(hours=1))
    for _ in range(2):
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
        due=date(2027, 1, 9), at=BASE + timedelta(hours=2))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    card = [c for c in cards if c.status == "pending"][0]
    assert (card.payload or {}).get("ask_deferred"), card.payload

    await session.refresh(old_card)
    assert not (old_card.payload or {}).get("ask_deferred"), old_card.payload
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert not [e for e in ledger
                if (e.snapshot or {}).get("attribution_displaced")], ledger
    old_entry = [e for e in ledger if e.subject_id == old_id][0]
    assert old_entry.verdict is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dc_displaced_card_invisible_then_resurfaces(session, mock_user):
    """DC/DD x BW: displaced card leaves the visible set, caps exact.

    Forming phase (no DD cold exemption). inferred_structure is not
    a REVIEW_ASK_CLASSES kind, so the Inbox list gate
    (charge_review_item_ask) must still hide a displaced card while
    caps are full -- otherwise visible cards exceed the caps by
    one -- and re-charge it once the window rolls.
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

    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=date(2027, 1, 9), at=BASE + timedelta(hours=1))
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=BASE + timedelta(hours=1))
    await session.commit()
    assert not ([c for c in cards if c.status == "pending"][0]
                .payload or {}).get("ask_deferred")

    await session.refresh(structure_card)
    entry, reason = await charge_review_item_ask(
        session, structure_card, now=BASE + timedelta(hours=2))
    await session.commit()
    assert entry is None and reason is not None, (entry, reason)
    assert (structure_card.payload or {}).get("ask_deferred")

    # Window rolls and the attribution ask is decided (outstanding
    # depth is exact too): the displaced ask re-surfaces, charged
    # exactly once more, deferral cleared.
    attribution = [c for c in cards if c.status == "pending"][0]
    await decide_review_item(session, attribution, "accept")
    await session.commit()
    entry, reason = await charge_review_item_ask(
        session, structure_card, now=BASE + timedelta(days=8))
    await session.commit()
    assert entry is not None, reason
    assert not (structure_card.payload or {}).get("ask_deferred")
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    summary = ask_load_summary(ledger)
    assert summary["member_rows"] == 5, summary  # displaced row retained
    assert summary["cards"] == 4, summary


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dc_surface_proposals_no_charge_free_backfill(session, mock_user):
    """DC/DD x inference/BW: surface_proposals must not resurrect a
    card's ledger row via record_existing_ask (no budget check,
    surfaced_at=created_at) -- that re-blocks caps with an invisible
    ask and inflates member_rows every run. DD cold exemption
    surfaces attribution without displacing the structure card."""
    now = datetime.now(UTC).replace(tzinfo=None)
    await _profile(session, mock_user, base=now)
    structure = InferredStructure(
        owner_user_id=mock_user.id, kind="employment", label="Acme",
        state="proposed", existence_confidence=0.9, label_confidence=0.6,
        evidence_day_count=20, source_kinds=["calendar", "activitywatch"],
        derivation_key="dc-int20", detector="org_role",
        pattern={
            "session_count": 20,
            "dow_histogram": {"0": 4, "1": 4, "2": 4, "3": 4, "4": 4},
            "weekday_fraction": 1.0,
            "kind_distribution": {"employment": 0.6, "client": 0.3},
            "runner_up_kind": "client",
            "provenance": {"user_side_days": 18, "inbound_only_days": 2,
                           "source_kinds": ["calendar", "activitywatch"],
                           "one_sided": False},
        })
    session.add(structure)
    await session.flush()
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=structure.id,
        surface="inbox", value_score=0.8, now=now)
    assert entry is not None, reason
    card = ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="inferred_structure", source_id=structure.id,
        title="You seem to work at Acme", payload={},
        consequential=True, confidence=0.9)
    session.add(card)
    for _ in range(2):
        entry, reason = await check_and_record_ask(
            session, mock_user.id, ask_class="commitment",
            subject_type="review_item", subject_id=uuid.uuid4(),
            surface="inbox", batch_id=uuid.uuid4(), now=now)
        assert entry is not None, reason
    await session.commit()

    await _held_capture(
        session, mock_user, title="Submit Physics lab report 1",
        due=(now + timedelta(days=3)).date(), at=now)
    cards = await ensure_attribution_review_cards(
        session, mock_user.id, now=now)
    await session.commit()
    assert not ([c for c in cards if c.status == "pending"][0]
                .payload or {}).get("ask_deferred")
    await session.refresh(card)
    assert not (card.payload or {}).get("ask_deferred"), card.payload
    before = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())

    await surface_proposals(session, mock_user.id)
    await session.commit()

    after = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert len(after) == len(before), (
        [(e.ask_class, e.subject_type, e.verdict) for e in after])
    await session.refresh(card)
    assert not (card.payload or {}).get("ask_deferred"), card.payload


@pytest.mark.asyncio
@pytest.mark.integration
async def test_dc_held_due_scoped_grant_and_weak_rows(session, mock_user):
    """DC x CZ2/scoped grants: held count is whole-life only, and a
    weak-confidence held row is not even counted (CZ2 guard)."""
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    weak = _held_row(mock_user, "Weak held obligation", due,
                     interpretation_confidence=0.4)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1", due),
        weak,
    ])
    area = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add(area)
    await session.commit()

    signal = await held_due_signal(
        session, mock_user.id, today=date(2027, 1, 6))
    assert signal is not None and signal["count"] == 1, signal

    scoped = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Scoped", token_prefix="llg_y",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=False, area_ids=[str(area.id)])
    session.add(scoped)
    await session.commit()
    for mode_kwargs in ({"moment": "morning"}, {"moment": "wake"}):
        brief = await compile_context_brief(
            session, scoped, max_chars=4000, now=BASE, **mode_kwargs)
        assert not brief.get("held_due"), brief
        blob = json.dumps(brief)
        assert "held item" not in blob, (mode_kwargs, blob)
        assert "Physics lab" not in blob
        assert "Weak held" not in blob
