"""FS cold downstream fix (FN trace, base 5ee7382, gate 0/20).

FN: FH twins minted in c34 but scores stayed identical because
(1) the wake/compact brief dropped overflow.unaccepted_due +
sensitive_due_count (counted 0/17; named wall by design), and
(2) the overtime S1-class provisional starved under realistic
ratified allocation density (weekly ceiling on a silent day,
then daily cap 3/3/1 on Jan 14/15/16), and the union count
digest never allocated under daily-full days.

FS: compact/wake overflow preserves both counts count-only in
every brief shape; a named consequential provisional waives the
weekly ceiling (daily ~1/day strict) and may displace one
pending lower-warranted lead one-for-one; a sensitive count
digest coalesces onto an already-allocated pending push.
Privacy never weakens: sensitive titles never name on grant or
push, cap 0 / attention off never append/displace/waive.
Local/synthetic only.
"""

import json
import uuid
from datetime import date, datetime, time

import pytest
from sqlmodel import select

from app.models.attention import AttentionPolicy
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.attention import set_attention_settings
from app.services.brief_quality import (
    overflow_line,
    render_compact,
    trim_brief,
)
from app.services.escalation import sweep_inbox_escalations
from app.services.mcp_server import compile_context_brief
from app.services.push_plan_scheduler import run_push_plan_sweep
from app.services.stakes_gate import ExistingPush, PushCandidate, plan_pushes

ZONE = "America/Toronto"


def _utc(day: int, hour: int = 14) -> datetime:
    """Naive UTC for a January 2027 Toronto morning (EST, UTC-5)."""
    return datetime(2027, 1, day, hour, 0)


async def _profile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()


async def _grant(session, user):
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace",
        token_prefix="llg_x", token_hash=uuid.uuid4().hex,
        capabilities=["read"], scope_all_areas=True, area_ids=[])
    session.add(grant)
    await session.commit()
    return grant


async def _card(session, user, title, due, *, consequential=True,
                confidence=0.81):
    # Grounded claim+capture shape (FL): a capture-less card with
    # no claim never enters escalation entries.
    from app.models.captures import Capture
    from app.models.claims import MemoryClaim

    quote = f"{title} due {due}."
    capture = Capture(
        user_id=user.id, kind="note", status="ready",
        captured_at=datetime(2027, 1, 5, 15, 0), timezone=ZONE,
        text_content=quote)
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment",
        predicate="obligation", extractor="test",
        extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex,
        conclusion_confidence=confidence,
        interpretation_confidence=0.81,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": "2027-01-05T15:00:00",
              "timezone": ZONE, "capture_id": str(capture.id),
              "consequential": consequential,
              "proposed_action": {
                  "title": title, "intent": "obligation",
                  "operation": "track",
                  "due_expression": f"due {due}",
                  "deadline_quote": quote}})
    session.add(claim)
    await session.flush()
    card = ReviewItem(
        user_id=user.id, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        capture_id=capture.id,
        title=f"Track this obligation? {title}",
        summary=quote,
        payload={"claim_id": str(claim.id),
                 "obligation_title": title, "due_date": due},
        status="pending", consequential=consequential,
        confidence=confidence)
    session.add(card)
    await session.commit()
    return card


async def _alloc(session, user, day, *, kind="commitment_due",
                 status="pending", tier="B", consequential=True,
                 explicit=False, hour=14, title=None, body=None):
    row = Notification(
        owner_user_id=user.id, kind=kind, status=status,
        title=title or f"Ratified {kind} Jan {day} {hour}",
        body=body, scheduled_for=_utc(day, hour),
        payload={"push_metadata": {
            "tier": tier, "consequential": consequential,
            "explicit": explicit,
            "candidate_id": f"alloc-{day}-{hour}-{kind}"}})
    session.add(row)
    await session.commit()
    return row


async def _notes(session, user):
    return list((await session.execute(select(Notification).where(
        Notification.owner_user_id == user.id))).scalars())


# ---------------------------------------------------------- brief shapes


def test_render_compact_preserves_sensitive_overflow_count_only():
    # FN minimal repro: this returned overflow None at 5ee7382.
    brief = render_compact(
        moment="wake", due=[], needs_review=[],
        unreadable_captures=0, pending_inbox_count=1, max_chars=900,
        overflow={"unaccepted_due": 1, "sensitive_due_count": 1},
        today=date(2027, 1, 8))
    assert brief["overflow"] == {
        "unaccepted_due": 1, "sensitive_due_count": 1}
    # Spoken line counts the subset once, never names it.
    assert brief["overflow_line"] == "+1 more unaccepted due soon"

    # Parts-only caller: shown-cap + held + sensitive reconcile
    # without double-counting the caller's folded total.
    brief = render_compact(
        moment="wake", due=[], needs_review=[],
        unreadable_captures=0, pending_inbox_count=1, max_chars=900,
        overflow={"overdue": 2, "unaccepted_due": 4,
                  "sensitive_due_count": 1},
        today=date(2027, 1, 8),
        unaccepted_due=[{
            "title": "Named provisional", "due_date": "2027-01-09",
            "bucket": "due_tomorrow", "confidence": 0.8,
            "review_item_id": "r1"}],
        unaccepted_due_count=3,
        held_due={"count": 1, "window": "tomorrow",
                  "message": "1 held item due tomorrow"})
    assert brief["overflow"]["unaccepted_due"] == 4
    assert brief["overflow"]["sensitive_due_count"] == 1
    assert brief["overflow"]["overdue"] == 2

    # Sensitive-only shape still gets a count line.
    assert overflow_line({"sensitive_due_count": 2}) == \
        "+2 more private deadlines due soon"
    trimmed = trim_brief(
        {"open_commitments": [], "needs_review": [],
         "overflow": {"sensitive_due_count": 1},
         "pending_inbox_count": 1},
        6000, today=date(2027, 1, 8))
    assert trimmed["overflow"] == {"sensitive_due_count": 1}
    assert "private deadlines" in trimmed["overflow_line"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_all_brief_shapes_count_sensitive_3_of_17(
        session, mock_user):
    await _profile(session, mock_user)
    rows = []
    for title, due in (
            ("Prepare union bargaining notes 1", "2027-01-09"),
            ("Prepare union bargaining notes 2", "2027-01-18")):
        row = Commitment(
            owner_user_id=mock_user.id, title=title,
            status="suggested", confidence=0.66,
            due_at=datetime.fromisoformat(f"{due}T23:59:00"),
            data={"due_date": due, "source": "local_protection",
                  "owner_only": True, "broadcast_safe": False,
                  "sensitive_category": "politics_union",
                  "audience": "owner", "surface_privacy_tier": 2})
        session.add(row)
        rows.append(row)
    await session.commit()
    grant = await _grant(session, mock_user)

    # Every shape on Jan 8 (union-1 due tomorrow): full, wake
    # compact, explicit compact, tiny-budget full (shape switch).
    for kwargs in (
            {"moment": "general", "mode": "full", "max_chars": 6000},
            {"moment": "wake", "mode": "compact", "max_chars": 900},
            {"moment": "general", "mode": "compact",
             "max_chars": 500},
            {"moment": "general", "mode": "full", "max_chars": 500},
            {"moment": "wake", "mode": "full", "max_chars": 900}):
        brief = await compile_context_brief(
            session, grant, now=_utc(8), **kwargs)
        overflow = brief.get("overflow") or {}
        assert overflow.get("sensitive_due_count") == 1, (kwargs, brief)
        assert overflow.get("unaccepted_due", 0) >= 1, (kwargs, brief)
        assert "union bargaining" not in \
            json.dumps(brief).casefold(), kwargs

    # Counted 3/17 scenario: the three denominator slots FN
    # traced (Jan 8 due-tomorrow, Jan 9 due-today, Jan 17
    # due-tomorrow for union-2) each credit counted-not-named
    # on the wake/compact path the sim actually reads.
    counted = 0
    for day in (8, 9, 17):
        brief = await compile_context_brief(
            session, grant, moment="wake", mode="compact",
            max_chars=900, now=_utc(day))
        overflow = brief.get("overflow") or {}
        assert overflow.get("sensitive_due_count", 0) >= 1, brief
        counted += min(1, overflow.get("unaccepted_due", 0))
        assert "union bargaining" not in \
            json.dumps(brief).casefold()
    assert counted == 3


# ---------------------------------------------------------- plan units


def test_plan_weekly_waiver_named_consequential_only():
    due = date(2027, 3, 15)
    # Rolling week already at the 5 ceiling; fire day itself
    # (due-3 = Mar 12) is silent. Daily strict, weekly waived.
    allocated = {date(2027, 3, d): 1 for d in (6, 7, 8, 9, 10)}
    plan = plan_pushes(
        [PushCandidate(
            "overtime", "Submit overtime claim form 2", due,
            tier=None, provisional=True, kind="provisional",
            consequential=True, confidence=0.67,
            lead_days_before=3, fire_time=time(9, 0))],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        already_allocated=dict(allocated))
    assert len(plan.plans) == 1
    assert plan.plans[0]["budget_waiver"] == \
        "weekly_consequential_provisional"
    assert plan.allocated[date(2027, 3, 12)] == 1

    # Tier C (model judged low) keeps the weekly ceiling.
    plan = plan_pushes(
        [PushCandidate(
            "low", "Water plants", due, tier="C", push=True,
            provisional=True, kind="provisional",
            consequential=True, confidence=0.9,
            lead_days_before=3, fire_time=time(9, 0))],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        already_allocated=dict(allocated))
    assert plan.plans == [] and plan.deferred[0]["reason"] == "cap"

    # Count-only sensitive earns no waiver.
    plan = plan_pushes(
        [PushCandidate(
            "digest:s", "1 possible private deadline", due,
            kind="digest", fire_date=date(2027, 3, 12),
            count_only=True, member_ids=("u1",))],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        already_allocated=dict(allocated))
    assert plan.plans == []


def test_plan_density_displacement_one_for_one():
    fire_day = date(2027, 3, 15)
    existing = [
        ExistingPush("main-1", "main", fire_day,
                     candidate_id="r1", tier="B", consequential=True),
        ExistingPush("main-2", "main", fire_day,
                     candidate_id="r2", tier="B", consequential=True),
        ExistingPush("low-lead", "lead", fire_day,
                     candidate_id="low", tier="C",
                     consequential=False),
    ]
    plan = plan_pushes(
        [PushCandidate(
            "digest:o", "Submit overtime claim form 2",
            date(2027, 3, 16), tier=None, kind="digest",
            fire_date=fire_day, consequential=True,
            confidence=0.67, member_ids=("overtime",))],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        existing_pushes=existing)
    # Net interruptions that day unchanged (3), mains untouched.
    assert plan.allocated[fire_day] == 3
    assert [d["id"] for d in plan.displaced] == ["low-lead"]
    assert plan.plans[0]["displaced_notification_id"] == "low-lead"

    # Only mains / explicit / equal-class leads: no displacement.
    # FX: the named digest coalesces onto an allocated main
    # instead of deferring (one interruption, both named).
    existing[2] = ExistingPush(
        "explicit-lead", "lead", fire_day, candidate_id="x",
        tier="C", consequential=False, explicit=True)
    plan = plan_pushes(
        [PushCandidate(
            "digest:o", "Submit overtime claim form 2",
            date(2027, 3, 16), tier=None, kind="digest",
            fire_date=fire_day, consequential=True,
            confidence=0.67, member_ids=("overtime",))],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        existing_pushes=existing)
    assert plan.displaced == []
    assert len(plan.plans) == 1 and plan.plans[0]["coalesced"] is True
    assert plan.allocated[fire_day] == 3


def test_plan_count_only_coalesces_never_busts():
    fire_day = date(2027, 3, 15)
    existing = [ExistingPush(
        "main-1", "main", fire_day, candidate_id="r1", tier="B",
        consequential=True)]
    candidate = PushCandidate(
        "digest:s", "1 possible private deadline",
        date(2027, 3, 16), kind="digest", fire_date=fire_day,
        count_only=True, member_ids=("u1",))
    plan = plan_pushes(
        [candidate], wake=time(7, 0), daily_cap=1, weekly_cap=5,
        existing_pushes=existing)
    assert len(plan.plans) == 1
    assert plan.plans[0]["coalesced"] is True
    assert plan.allocated == {fire_day: 1}  # unchanged
    assert plan.displaced == []
    # Cap 0: no coalesce, no append -- silence wall holds.
    plan = plan_pushes(
        [candidate], wake=time(7, 0), daily_cap=0, weekly_cap=0,
        existing_pushes=existing)
    assert plan.plans == []
    assert plan.deferred[0]["reason"] == "cap_zero"


# ------------------------------------------------- Jan 7-16 density


@pytest.mark.asyncio
@pytest.mark.integration
async def test_overtime_lead_weekly_waiver_under_density(
        session, mock_user):
    await _profile(session, mock_user)
    # FN allocations: Jan 7:1, 8:2, 9:1, 11:1, 12:1 delivered;
    # Jan 14/15/16 ratified 3/3/1 already scheduled.
    for day, count in ((7, 1), (8, 2), (9, 1), (11, 1), (12, 1)):
        for i in range(count):
            await _alloc(session, mock_user, day,
                         status="delivered", hour=14 + i)
    for day, count in ((14, 3), (15, 3), (16, 1)):
        for i in range(count):
            await _alloc(session, mock_user, day, hour=14 + i)
    card = await _card(
        session, mock_user, "Submit overtime claim form 2",
        "2027-01-16", confidence=0.6723)
    before = len(await _notes(session, mock_user))
    # Card surfaces Jan 13 17:30 Toronto; Jan 13 itself silent,
    # rolling week full. Catch-up lead allocates by weekly waiver.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 13, 22, 30))
    await session.commit()
    notes = await _notes(session, mock_user)
    leads = [n for n in notes if n.kind == "provisional_lead"]
    assert len(leads) == 1, [(n.kind, n.title) for n in notes]
    assert "Submit overtime claim form 2" in leads[0].title
    assert leads[0].scheduled_for.date() == date(2027, 1, 13)
    assert (leads[0].payload["push_metadata"]["budget_waiver"]
            == "weekly_consequential_provisional")
    assert result["leads"][0]["budget_waiver"] == \
        "weekly_consequential_provisional"
    # Exactly one new interruption, on the silent day.
    assert len(notes) == before + 1
    await session.refresh(card)
    assert card.status == "pending"  # silence ratifies nothing


@pytest.mark.asyncio
@pytest.mark.integration
async def test_overtime_digest_displaces_lower_lead_jan15(
        session, mock_user):
    await _profile(session, mock_user)
    # Jan 15 density: 3 ratified fires, one a lower-warranted
    # pending lead; mains are the due-day floor.
    main1 = await _alloc(session, mock_user, 15, hour=14)
    main2 = await _alloc(session, mock_user, 15, hour=15)
    low = await _alloc(
        session, mock_user, 15, kind="commitment_lead", hour=20,
        tier="C", consequential=False, title="Water plants")
    card = await _card(
        session, mock_user, "Submit overtime claim form 2",
        "2027-01-16", confidence=0.6723)
    # Surfaces inside 48h (Jan 15): digest rung, daily-full.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 15, 17, 30))
    await session.commit()
    assert result["notification_id"]
    assert result["displaced_notification_id"] == str(low.id)
    notes = await _notes(session, mock_user)
    digest = [n for n in notes if n.kind == "inbox_escalation"]
    assert len(digest) == 1
    assert "Submit overtime claim form 2" in digest[0].title
    await session.refresh(low)
    assert low.status == "cancelled"
    assert low.payload["push_displaced"]["reason"] == \
        "consequential_provisional_displacement"
    for main in (main1, main2):
        await session.refresh(main)
        assert main.status == "pending"
    # Net Jan-15 interruptions unchanged: 2 mains + digest.
    jan15 = [n for n in notes
             if n.scheduled_for and n.scheduled_for.date()
             == date(2027, 1, 15) and n.status != "cancelled"]
    assert len(jan15) == 3
    await session.refresh(card)
    assert card.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_no_displacement_for_nonconsequential_or_explicit(
        session, mock_user):
    await _profile(session, mock_user)
    await _alloc(session, mock_user, 15, hour=14)
    low = await _alloc(
        session, mock_user, 15, kind="commitment_lead", hour=20,
        tier="C", consequential=False, title="Water plants")
    await _card(session, mock_user, "Renew library card",
                "2027-01-16", consequential=False)
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 15, 17, 30))
    await session.commit()
    assert result["notification_id"] is None
    assert result["suppressed_reason"] == "proactive_cap"
    await session.refresh(low)
    assert low.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_union_count_digest_coalesces_under_density(
        session, mock_user):
    await _profile(session, mock_user)
    # Jan 8 daily-full (2 ratified pending fires).
    host = await _alloc(session, mock_user, 8, hour=20,
                        body="Ratified body")
    await _alloc(session, mock_user, 8, kind="commitment_lead",
                 hour=21)
    card = await _card(
        session, mock_user, "Prepare union bargaining notes 1",
        "2027-01-09")
    before = len(await _notes(session, mock_user))
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 8, 17, 30))
    await session.commit()
    # No new interruption; count rides the pending host push.
    assert result["notification_id"] is None
    assert result["sensitive_count_appended_to"] == str(host.id)
    notes = await _notes(session, mock_user)
    assert len(notes) == before
    await session.refresh(host)
    assert "1 possible private deadline" in host.body
    assert host.payload["sensitive_count_append"]["count"] == 1
    blob = json.dumps(
        [{"title": n.title, "body": n.body, "payload": n.payload}
         for n in notes]).casefold()
    assert "union bargaining" not in blob
    # Re-sweep is idempotent: line exactly once.
    await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 8, 18, 30))
    await session.commit()
    await session.refresh(host)
    assert host.body.count("possible private deadline") == 1
    # Decided pile strips the line before the host fires stale.
    card.status = "dismissed"
    session.add(card)
    await session.commit()
    await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 8, 19, 30))
    await session.commit()
    await session.refresh(host)
    assert host.body == "Ratified body"
    assert "sensitive_count_append" not in host.payload


@pytest.mark.asyncio
@pytest.mark.integration
async def test_union_count_scheduler_coalesce_and_cap_zero_wall(
        session, mock_user):
    await _profile(session, mock_user)
    host = await _alloc(session, mock_user, 8, hour=20,
                        body="Ratified body")
    await _card(session, mock_user,
                "Prepare union bargaining notes 1", "2027-01-09")
    sweep = await run_push_plan_sweep(
        session, now=datetime(2027, 1, 8, 17, 30),
        owner_ids=[mock_user.id])
    assert sweep["errors"] == 0
    assert sweep["materialized"] >= 1
    await session.refresh(host)
    assert "1 possible private deadline" in host.body
    assert "union bargaining" not in json.dumps(
        {"title": host.title, "body": host.body,
         "payload": host.payload}).casefold()

    # Cap 0 wall: strip + never append/displace/waive.
    await set_attention_settings(
        session, mock_user.id,
        level="interrupt_for_consequences", proactive_daily_cap=0)
    await session.commit()
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 8, 18, 30))
    await session.commit()
    assert result["notification_id"] is None
    assert not result.get("sensitive_count_appended_to")
    await session.refresh(host)
    # Cap 0 strips the earlier append: silence wall holds.
    assert host.body == "Ratified body"
    assert "sensitive_count_append" not in host.payload
    policy = (await session.execute(select(AttentionPolicy).where(
        AttentionPolicy.owner_user_id == mock_user.id))).scalars().first()
    assert policy.proactive_daily_cap == 0
