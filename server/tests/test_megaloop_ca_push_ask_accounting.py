"""Megaloop CA (cycle 15): owed push/ask accounting closure.

BW residual: tier-A stamping upstream was incomplete, so the named
S1 exemption was a tested gate real cards could not pass. BQ
residual: plan_pushes bounded one plan, not the whole schedule, so
lead/main/digest/provisional could double-spend one budget and
first-come work could starve a later S1 (AT residual).

CA stamps tier/consequential/confidence/title/due at commitment
creation, review-card charge, and nightly classification
(fail-closed: bare/stale tier, missing confidence, flipped
consequential all ride the digest), and makes plan_pushes a
whole-cap allocator across lead/main/digest/provisional plus
pushes already scheduled. Silence is not consent throughout:
stamping/planning ratifies nothing.
"""

import json
import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import (
    charge_review_item_ask,
    is_named_s1_escalation,
    record_ask_verdict,
    stamp_commitment_s1_metadata,
    stamp_review_item_s1_metadata,
)
from app.services.escalation import schedule_provisional_leads
from app.services.stakes_gate import (
    ExistingPush,
    FakeStakesClient,
    PushCandidate,
    apply_push_displacements,
    existing_push_allocations,
    plan_owner_pushes,
    plan_pushes,
    run_nightly_stakes,
    stakes_hash,
)

BASE = datetime(2027, 1, 6, 15, 0)  # naive UTC


async def _age_user(session, user, *, days=270, at=BASE):
    user.created_at = at - timedelta(days=days)
    session.add(user)
    await session.commit()


async def _exhaust_digest_budget(session, user_id):
    for day in (0, 10, 20):
        at = BASE + timedelta(days=day)
        item = ReviewItem(
            user_id=user_id, kind="source_obligation",
            source_type="memory_claim", source_id=uuid.uuid4(),
            title=f"Digest filler {day}",
            payload={"due_date": (at + timedelta(days=4)).date().isoformat()},
            consequential=True, confidence=0.9)
        session.add(item)
        await session.flush()
        entry, reason = await charge_review_item_ask(session, item, now=at)
        assert entry is not None, reason
        await record_ask_verdict(
            session, user_id, subject_type="review_item",
            subject_id=item.id, verdict="ratified",
            now=at + timedelta(hours=1))
    await session.commit()
    return BASE + timedelta(days=30)


# ------------------------------------------------------------- S1 stamp


@pytest.mark.asyncio
@pytest.mark.integration
async def test_linked_commitment_tier_stamps_card_named_s1_own_card(
        session, mock_user):
    # The real shape: suggested commitment with
    # a hash-valid tier-A cache behind a commitment_acceptance card
    # whose minting lane set no confidence and no payload due.
    await _age_user(session, mock_user)
    at = await _exhaust_digest_budget(session, mock_user.id)
    due = (at + timedelta(days=1)).date()
    commitment = Commitment(
        owner_user_id=mock_user.id, title="Renew nursing licence payment",
        status="suggested", confidence=0.92,
        due_at=datetime.combine(due, time(23, 59)),
        data={"due_date": due.isoformat(), "stakes": {
            "tier": "A", "push": True,
            "hash": stakes_hash(
                "Renew nursing licence payment", due.isoformat()),
            "model": "fake-1", "provider": "fake",
        }})
    session.add(commitment)
    await session.flush()
    stamp_commitment_s1_metadata(
        commitment, consequential=True, source="test_creation")
    card = ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        source_type="commitment", source_id=commitment.id,
        title="Review discovered work: Renew nursing licence payment",
        payload={"commitment_id": str(commitment.id)},
        consequential=True, confidence=None)
    session.add(card)
    await session.commit()

    entry, reason = await charge_review_item_ask(session, card, now=at)
    assert entry is not None and reason is None
    assert card.payload["ask_ledger"]["s1_named"] is True
    assert entry.batch_id is None  # own card, top rank (DG)
    metadata = card.payload["s1_metadata"]
    assert metadata["tier"] == "A"
    assert metadata["consequential"] is True
    assert metadata["confidence"] == 0.92  # from linked commitment
    assert metadata["title"] == "Renew nursing licence payment"
    assert metadata["due_date"] == due.isoformat()
    assert metadata["eligible_named_s1"] is True
    assert is_named_s1_escalation(card, at + timedelta(days=1), at)
    # Silence is not consent: still suggested/pending, nothing tracked.
    await session.refresh(commitment)
    await session.refresh(card)
    assert commitment.status == "suggested"
    assert card.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bare_or_stale_tier_fails_closed_to_digest(session, mock_user):
    await _age_user(session, mock_user)
    at = await _exhaust_digest_budget(session, mock_user.id)
    due = (at + timedelta(days=1)).date().isoformat()
    # Bare tier assertion, no hash: unproven, dropped by the stamp.
    bare = ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Track this obligation? Pay payroll tax",
        payload={"due_date": due, "stakes": {"tier": "A"}},
        consequential=True, confidence=0.95)
    # Stale hash: tier judged for another title/due.
    stale = ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Track this obligation? Pay rent deposit",
        payload={"due_date": due, "stakes": {
            "tier": "A",
            "hash": stakes_hash("Old trivial title", due)}},
        consequential=True, confidence=0.95)
    session.add_all([bare, stale])
    await session.commit()
    for card in (bare, stale):
        entry, reason = await charge_review_item_ask(session, card, now=at)
        # DG: visible in the digest; fail-closed only for S1 rank.
        assert entry is not None and reason is None
        assert card.payload["ask_ledger"]["digest"] is True
        assert card.payload["s1_metadata"]["tier"] is None
        assert card.payload["s1_metadata"]["eligible_named_s1"] is False
        assert "stakes" not in card.payload  # unproven tier removed
        assert card.status == "pending"  # surfaced, not ratified


@pytest.mark.asyncio
@pytest.mark.integration
async def test_commitment_creation_stamp_drops_forged_stakes(
        session, mock_user, async_client):
    due = (datetime.now(UTC).date() + timedelta(days=1)).isoformat()
    response = await async_client.post("/api/v1/commitments", json={
        "title": "Pay forged tier invoice", "status": "planned",
        "data": {"due_date": due,
                 "stakes": {"tier": "A", "hash": stakes_hash(
                     "Pay forged tier invoice", due)},
                 "s1_metadata": {"tier": "A",
                                 "eligible_named_s1": True}},
    })
    assert response.status_code == 201, response.text
    row = (await session.execute(select(Commitment).where(
        Commitment.title == "Pay forged tier invoice"))).scalars().first()
    assert "stakes" not in (row.data or {})
    assert row.data["s1_metadata"]["tier"] is None
    assert row.data["s1_metadata"]["eligible_named_s1"] is False
    assert row.data["s1_metadata"]["title"] == "Pay forged tier invoice"
    assert row.data["s1_metadata"]["due_date"] == due


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nightly_classifies_pending_card_and_suggested(
        session, mock_user):
    now = datetime.now(UTC).replace(tzinfo=None)
    due = (now + timedelta(days=1)).date()
    card = ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Track this obligation? Renew licence payment",
        payload={"due_date": due.isoformat()},
        consequential=True, confidence=0.95)
    suggested = Commitment(
        owner_user_id=mock_user.id, title="Submit payroll summary",
        status="suggested", confidence=0.9,
        due_at=datetime.combine(due, time(23, 59)),
        data={"due_date": due.isoformat()})
    # Not S1-shaped: a reading below DK's coin-flip floor must
    # not egress/classify (0.5 itself now proves the reading).
    weak = ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Track this obligation? Maybe water plants",
        payload={"due_date": due.isoformat()},
        consequential=True, confidence=0.4)
    session.add_all([card, suggested, weak])
    await session.commit()
    fake = FakeStakesClient(json.dumps({"stakes": {
        f"review:{card.id}": {"tier": "A", "push": True},
        str(suggested.id): {"tier": "B", "push": True},
        f"review:{weak.id}": {"tier": "A", "push": True},
    }}))
    stats = await run_nightly_stakes(session, mock_user.id, fake, now=now)
    await session.commit()
    assert stats["review_cached_written"] == 1
    assert "water plants" not in fake.calls[0]
    await session.refresh(card)
    await session.refresh(suggested)
    assert card.payload["s1_metadata"]["tier"] == "A"
    assert card.payload["s1_metadata"]["eligible_named_s1"] is True
    assert card.status == "pending"  # classification ratifies nothing
    assert suggested.data["s1_metadata"]["tier"] == "B"
    assert suggested.status == "suggested"
    # Second night: cache hits, zero model calls.
    fake2 = FakeStakesClient(json.dumps({"stakes": {}}))
    stats2 = await run_nightly_stakes(session, mock_user.id, fake2, now=now)
    assert stats2["model_calls"] == 0 and fake2.calls == []


# ------------------------------------------------------- plan_pushes cap


def test_plan_pushes_atomic_weekly_no_double_spend():
    due = date(2027, 3, 15)
    # Week already holds 4; lead+main each pass alone against cap 5,
    # jointly they would make 6. Atomic allocation defers both.
    allocated = {due - timedelta(days=back): 1 for back in (2, 3, 4, 5)}
    plan = plan_pushes(
        [PushCandidate("b", "Transit pass", due, tier="B", push=True)],
        wake=time(7, 0), daily_cap=2, weekly_cap=5,
        already_allocated=allocated)
    assert plan.plans == []
    assert plan.deferred[0]["reason"] == "cap"
    assert plan.allocated == allocated  # nothing spent on deferral


def test_plan_pushes_whole_schedule_existing_and_replan_idempotent():
    due = date(2027, 3, 15)
    existing = [
        ExistingPush("n1", "lead", due - timedelta(days=1),
                     candidate_id="ratified-1", tier="B"),
        ExistingPush("n2", "main", due,
                     candidate_id="ratified-1", tier="B"),
        ExistingPush("n3", "digest", due - timedelta(days=1), tier="C"),
        ExistingPush("n4", "lead", due, candidate_id="prov-1", tier="B"),
    ]
    # Re-planning the ratified item spends nothing again; a new B
    # candidate sees lead/main/digest/provisional all in one budget
    # (cap 2/day already full on both fire days) and defers.
    plan = plan_pushes(
        [PushCandidate("ratified-1", "Already scheduled", due,
                       tier="B", push=True),
         PushCandidate("new-b", "New task", due, tier="B", push=True)],
        wake=time(7, 0), daily_cap=2, weekly_cap=10,
        existing_pushes=existing)
    assert plan.already_planned == ["ratified-1"]
    assert plan.plans == []
    assert [d["id"] for d in plan.deferred] == ["new-b"]
    assert plan.allocated[due - timedelta(days=1)] == 2
    assert plan.allocated[due] == 2

    # Partial schedule: only the missing main is planned/charged.
    plan = plan_pushes(
        [PushCandidate("ratified-1", "Already scheduled", due,
                       tier="B", push=True)],
        wake=time(7, 0), daily_cap=2, weekly_cap=10,
        existing_pushes=existing[:1])
    assert [(p["id"], p["kind"]) for p in plan.plans] == [
        ("ratified-1", "main")]
    assert plan.allocated[due - timedelta(days=1)] == 1
    assert plan.allocated[due] == 1


def test_plan_pushes_digest_counts_once_and_quiet_hours_shift_day():
    due = date(2027, 3, 15)
    plan = plan_pushes(
        [PushCandidate("digest:1", "Payroll", due, tier="B", push=True,
                       kind="digest", fire_date=due - timedelta(days=1),
                       member_ids=("a", "b", "c"))],
        wake=time(6, 50), daily_cap=1, weekly_cap=5,
        quiet_hours={"start": "22:00", "end": "08:00"})
    # One push for three members; quiet hours move 07:20 -> 08:00
    # and allocation lands on the shifted firing day.
    assert len(plan.plans) == 1
    assert plan.plans[0]["kind"] == "digest"
    assert plan.plans[0]["member_ids"] == ["a", "b", "c"]
    assert plan.plans[0]["fire_at"] == "2027-03-14T08:00:00"
    assert plan.allocated == {date(2027, 3, 14): 1}

    # Evening quiet: a main due today fires before quiet starts,
    # never shifted past its due day.
    plan = plan_pushes(
        [PushCandidate("r", "Consent form", due, tier="B", push=True)],
        wake=time(20, 45), daily_cap=5, weekly_cap=10,
        quiet_hours={"start": "21:00", "end": "08:00"})
    fires = {p["kind"]: p["fire_at"] for p in plan.plans}
    assert fires["main"] == "2027-03-15T20:59:00"
    assert fires["lead"] == "2027-03-14T20:59:00"


def test_plan_pushes_tier_a_displaces_pending_not_delivered_or_explicit():
    due = date(2027, 3, 15)
    existing = [
        ExistingPush("low-lead", "lead", due - timedelta(days=1),
                     candidate_id="low", tier="C"),
        ExistingPush("low-main", "main", due,
                     candidate_id="low", tier="C"),
    ]
    plan = plan_pushes(
        [PushCandidate("a", "Payroll", due, tier="A", push=False,
                       consequential=True, confidence=0.95)],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        existing_pushes=existing)
    assert {p["kind"] for p in plan.plans} == {"lead", "main"}
    assert {d["id"] for d in plan.displaced} == {"low-lead", "low-main"}
    assert plan.allocated[due] == 1  # cap held, not busted

    # Delivered/explicit pushes cannot be displaced: tier A defers
    # counted instead of exceeding the cap or rewriting history.
    existing[0].status = "delivered"
    existing[1].explicit = True
    plan = plan_pushes(
        [PushCandidate("a", "Payroll", due, tier="A", push=True,
                       consequential=True, confidence=0.95)],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        existing_pushes=existing)
    assert plan.plans == [] and plan.displaced == []
    assert plan.deferred[0]["reason"] == "cap"

    # Cap 0 is attention off for proactive tier A; explicit counts.
    plan = plan_pushes(
        [PushCandidate("a", "Payroll", due, tier="A", push=True),
         PushCandidate("x", "My reminder", due, explicit=True)],
        wake=time(7, 0), daily_cap=0, weekly_cap=0)
    assert [p["id"] for p in plan.plans] == ["x", "x"]
    assert plan.deferred[0]["reason"] == "cap_zero"


def test_plan_pushes_stakes_order_prevents_starvation():
    due = date(2027, 3, 15)
    # Input order is low-value first; allocation order is stakes.
    plan = plan_pushes(
        [PushCandidate("c", "Water plants", due, tier="C", push=True),
         PushCandidate("b", "Transit pass", due, tier="B", push=True),
         PushCandidate("a", "Payroll", due, tier="A", push=True,
                       consequential=True, confidence=0.95)],
        wake=time(7, 0), daily_cap=1, weekly_cap=5)
    assert {p["id"] for p in plan.plans} == {"a"}
    assert {d["id"] for d in plan.deferred} == {"b", "c"}


# ------------------------------------------------------ DB whole schedule


@pytest.mark.asyncio
@pytest.mark.integration
async def test_existing_allocations_count_every_push_kind(
        session, mock_user):
    zone = ZoneInfo("America/Vancouver")
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        quiet_hours={}))
    due = datetime(2027, 1, 10, 17, 0)  # 09:00 Vancouver
    kinds = ["commitment_lead", "commitment_due", "provisional_lead",
             "inbox_escalation", "memory_digest"]
    for kind in kinds:
        session.add(Notification(
            owner_user_id=mock_user.id, kind=kind, title=kind,
            scheduled_for=due, status="pending",
            payload={"push_metadata": {"tier": "B"}}))
    session.add(Notification(
        owner_user_id=mock_user.id, kind="commitment_due",
        title="dismissed", scheduled_for=due, status="dismissed"))
    await session.commit()
    existing = await existing_push_allocations(
        session, mock_user.id, zone=zone)
    assert sorted(p.kind for p in existing) == [
        "digest", "digest", "lead", "lead", "main"]
    assert all(p.day == date(2027, 1, 10) for p in existing)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_plan_owner_pushes_one_budget_and_displacement_apply(
        session, mock_user):
    now = datetime.now(UTC).replace(tzinfo=None)
    today = now.date()
    due = today + timedelta(days=3)
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC", quiet_hours={}))
    commitment = Commitment(
        owner_user_id=mock_user.id, title="Submit payroll summary",
        status="planned", confidence=0.95,
        due_at=datetime.combine(due, time(23, 59)),
        data={"due_date": due.isoformat(), "stakes": {
            "tier": "A", "push": True,
            "hash": stakes_hash(
                "Submit payroll summary", due.isoformat())}})
    session.add(commitment)
    # A pending low-tier digest already holds the lead day slot.
    low = Notification(
        owner_user_id=mock_user.id, kind="memory_digest",
        title="Low digest", status="pending",
        scheduled_for=datetime.combine(due - timedelta(days=1), time(9)),
        payload={"push_metadata": {"tier": "C", "push_kind": "digest"}})
    session.add(low)
    await session.commit()

    plan = await plan_owner_pushes(
        session, mock_user.id, now=now, daily_cap=1, weekly_cap=5)
    assert {p["kind"] for p in plan.plans} == {"lead", "main"}
    assert [d["id"] for d in plan.displaced] == [str(low.id)]
    assert await apply_push_displacements(
        session, mock_user.id, plan) == 1
    await session.refresh(low)
    assert low.status == "cancelled"
    # Planning ratified/changed nothing about the commitment itself.
    await session.refresh(commitment)
    assert commitment.status == "planned"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_provisional_lead_counts_ratified_main_in_budget(
        session, mock_user):
    # AT ladder, one budget: a ratified main firing on the lead day
    # (cap 1) blocks the provisional lead instead of double-spending.
    zone_name = "America/Vancouver"
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=zone_name, quiet_hours={}))
    due = date(2027, 1, 10)
    card = ReviewItem(
        user_id=mock_user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Confirm this task: Renew nursing licence",
        payload={"due_date": due.isoformat()},
        consequential=True, confidence=0.95)
    session.add(card)
    # Lead would fire Jan 7 09:00 Vancouver = 17:00 UTC; mains hold
    # Jan 7, 6 and 5 (all lead offsets) at cap 1/day.
    for day in (7, 6, 5):
        session.add(Notification(
            owner_user_id=mock_user.id, kind="commitment_due",
            title="Ratified main", status="pending",
            scheduled_for=datetime(2027, 1, day, 17, 0),
            payload={"push_metadata": {"tier": "B"}}))
    await session.commit()
    scheduled = await schedule_provisional_leads(
        session, mock_user.id, now=datetime(2027, 1, 4, 15, 0))
    assert scheduled == []
    leads = list((await session.execute(select(Notification).where(
        Notification.kind == "provisional_lead"))).scalars())
    assert leads == []
    await session.refresh(card)
    assert card.status == "pending"  # silence is not consent


@pytest.mark.asyncio
@pytest.mark.integration
async def test_stamp_review_item_fills_due_title_confidence(
        session, mock_user):
    due = (BASE + timedelta(days=2)).date()
    commitment = Commitment(
        owner_user_id=mock_user.id, title="Pay daycare invoice",
        status="suggested", confidence=0.88,
        due_at=datetime.combine(due, time(23, 59)),
        data={"due_date": due.isoformat()})
    session.add(commitment)
    await session.flush()
    card = ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        source_type="commitment", source_id=commitment.id,
        title="Review discovered work: Pay daycare invoice",
        payload={}, consequential=True, confidence=None)
    session.add(card)
    await session.commit()
    metadata = await stamp_review_item_s1_metadata(session, card, now=BASE)
    assert metadata["title"] == "Pay daycare invoice"
    assert metadata["due_date"] == due.isoformat()
    assert metadata["confidence"] == 0.88
    assert metadata["tier"] is None  # unknown, fail-closed
    assert card.payload["due_date"] == due.isoformat()


def test_plan_pushes_provisional_quiet_never_after_due_or_at_night():
    due = date(2027, 3, 15)
    # Digest due today, quiet covers the whole guard-legal day:
    # no lawful slot -> deferred counted, not a night/after-due fire.
    plan = plan_pushes(
        [PushCandidate("digest:q", "Payroll", due, tier="B", push=True,
                       kind="digest", fire_date=due,
                       member_ids=("a",))],
        wake=time(9, 0), daily_cap=5, weekly_cap=10,
        quiet_hours={"start": "08:00", "end": "22:00"})
    assert plan.plans == []
    assert plan.deferred[0]["reason"] == "quiet_hours"
    # Evening quiet on the due day pulls back to 20:59, not to
    # 08:00 the day after the deadline.
    plan = plan_pushes(
        [PushCandidate("digest:e", "Payroll", due, tier="B", push=True,
                       kind="digest", fire_date=due, fire_time=time(22, 30),
                       member_ids=("a",))],
        wake=time(9, 0), daily_cap=5, weekly_cap=10,
        quiet_hours={"start": "22:00", "end": "08:00"})
    assert plan.plans[0]["fire_at"] == "2027-03-15T20:59:00"


def test_plan_pushes_unproven_tier_a_never_displaces():
    due = date(2027, 3, 15)
    existing = [
        ExistingPush("low-lead", "lead", due - timedelta(days=1),
                     candidate_id="low", tier="C"),
        ExistingPush("low-main", "main", due,
                     candidate_id="low", tier="C"),
    ]
    # Bare tier A, no proven confidence/consequential: pushes are
    # a floor, displacement is not -- it defers counted.
    plan = plan_pushes(
        [PushCandidate("a", "Payroll", due, tier="A", push=True)],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        existing_pushes=existing)
    assert plan.plans == [] and plan.displaced == []
    assert plan.deferred[0]["reason"] == "cap"
    # Explicit flag on a provisional candidate does not bust cap
    # (silence is not consent; only ratified owner reminders do).
    plan = plan_pushes(
        [PushCandidate("p", "Maybe payroll", due, tier="B", push=True,
                       provisional=True, kind="provisional",
                       explicit=True, lead_days_before=1)],
        wake=time(7, 0), daily_cap=0, weekly_cap=0)
    assert plan.plans == []
    assert plan.deferred[0]["reason"] == "cap_zero"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_plan_owner_digest_today_is_already_planned_not_double(
        session, mock_user):
    now = datetime.now(UTC).replace(tzinfo=None)
    today = now.date()
    due = today + timedelta(days=1)
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC", quiet_hours={}))
    card = ReviewItem(
        user_id=mock_user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Confirm this task: Renew nursing licence",
        payload={"due_date": due.isoformat()},
        consequential=True, confidence=0.95)
    session.add(card)
    session.add(Notification(
        owner_user_id=mock_user.id, kind="inbox_escalation",
        title="Possible deadline", status="pending",
        scheduled_for=datetime.combine(today, time(9)),
        payload={"push_metadata": {"tier": "B", "push_kind": "digest",
                                   "member_ids": [str(card.id)]}}))
    await session.commit()
    plan = await plan_owner_pushes(
        session, mock_user.id, now=now, daily_cap=5, weekly_cap=10)
    assert plan.already_planned == [
        f"digest:{mock_user.id}:{today.isoformat()}"]
    assert plan.plans == []
    assert plan.allocated == {today: 1}  # counted once, not twice
    await session.refresh(card)
    assert card.status == "pending"  # planning ratifies nothing
