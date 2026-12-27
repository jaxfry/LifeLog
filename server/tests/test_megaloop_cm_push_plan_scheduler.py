"""Megaloop CM (cycle 16): scheduler caller for the CA push plan.

CA residual: ``plan_owner_pushes`` was the whole-schedule planning
contract with no timer applying its plans/displacements, so
automatic tier-A displacement awaited a scheduler and
provisional/digest minting waited for owner activity. CM applies
the plan bounded per owner through the existing delivery paths
(ensure_due_reminder / escalation sweep), idempotently, with
quiet/night, cap-0, explicit-bypass-counted, delivered-never-
displaced, audit/deferred reasons, and per-owner failure
isolation. Silence is not consent: provisional materialization
ratifies nothing.
"""

import json
import uuid
from datetime import UTC, datetime, time, timedelta

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.push_plan_scheduler import (
    register_push_plan_scheduler,
    run_push_plan_sweep,
)
from app.services.stakes_gate import (
    PushPlan,
    apply_push_displacements,
    stakes_hash,
)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _profile(session, owner_id, *, quiet=None):
    session.add(PlanningProfile(
        owner_user_id=owner_id, timezone="UTC",
        quiet_hours=quiet or {}))
    await session.commit()


def _commitment(owner_id, title, due, *, tier="B", confidence=0.95,
                **data):
    return Commitment(
        owner_user_id=owner_id, title=title, status="planned",
        confidence=confidence,
        due_at=datetime.combine(due, time(23, 59)),
        data={
            "due_date": due.isoformat(), "user_confirmed": True,
            "stakes": {"tier": tier, "push": True,
                       "hash": stakes_hash(title, due.isoformat())},
            **data,
        })


async def _notifications(session, owner_id):
    return list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_id))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scheduler_materializes_ratified_and_rerun_idempotent(
        session, mock_user):
    now = _now()
    due = now.date() + timedelta(days=3)
    await _profile(session, mock_user.id)
    commitment = _commitment(
        mock_user.id, "Submit payroll summary", due)
    session.add(commitment)
    await session.commit()

    result = await run_push_plan_sweep(
        session, now=now, owner_ids=[mock_user.id],
        daily_cap=5, weekly_cap=10)
    assert result["owners"] == 1 and result["errors"] == 0
    assert result["planned_fires"] == 2  # lead + main, one budget
    assert result["materialized"] == 1
    rows = await _notifications(session, mock_user.id)
    assert sorted(r.kind for r in rows) == [
        "commitment_due", "commitment_lead"]
    assert all(r.status == "pending" for r in rows)
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.action == "push_plan_applied"))).scalars())
    assert len(audits) == 1
    assert audits[0].detail["planned_fires"] == 2
    # Audit is content-free: no title anywhere in the detail.
    assert "payroll" not in json.dumps(audits[0].detail).casefold()

    again = await run_push_plan_sweep(
        session, now=now, owner_ids=[mock_user.id],
        daily_cap=5, weekly_cap=10)
    assert again["planned_fires"] == 0
    assert again["materialized"] == 0
    assert again["already_planned"] == 1
    assert len(await _notifications(session, mock_user.id)) == 2
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.action == "push_plan_applied"))).scalars())
    assert len(audits) == 1  # identical no-op re-plan does not re-audit
    await session.refresh(commitment)
    assert commitment.status == "planned"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scheduler_displaces_pending_low_tier_for_tier_a(
        session, mock_user):
    now = _now()
    due = now.date() + timedelta(days=3)
    await _profile(session, mock_user.id)
    session.add(_commitment(
        mock_user.id, "Renew nursing licence payment", due, tier="A"))
    low = Notification(
        owner_user_id=mock_user.id, kind="memory_digest",
        title="Low digest", status="pending",
        scheduled_for=datetime.combine(due - timedelta(days=1), time(9)),
        payload={"push_metadata": {"tier": "C", "push_kind": "digest"}})
    session.add(low)
    await session.commit()

    result = await run_push_plan_sweep(
        session, now=now, owner_ids=[mock_user.id],
        daily_cap=1, weekly_cap=5)
    assert result["displaced"] == 1
    assert result["materialized"] == 1
    await session.refresh(low)
    assert low.status == "cancelled"
    assert low.payload["push_displaced"]["reason"] == \
        "tier_a_displacement"
    kinds = sorted(
        r.kind for r in await _notifications(session, mock_user.id)
        if r.status == "pending")
    assert kinds == ["commitment_due", "commitment_lead"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_delivered_and_explicit_never_displaced(
        session, mock_user):
    now = _now()
    due = now.date() + timedelta(days=3)
    await _profile(session, mock_user.id)
    session.add(_commitment(
        mock_user.id, "Renew nursing licence payment", due, tier="A"))
    delivered = Notification(
        owner_user_id=mock_user.id, kind="memory_digest",
        title="Delivered digest", status="delivered",
        scheduled_for=datetime.combine(due - timedelta(days=1), time(9)),
        payload={"push_metadata": {"tier": "C", "push_kind": "digest"}})
    explicit = Notification(
        owner_user_id=mock_user.id, kind="commitment_due",
        title="Owner reminder", status="pending",
        scheduled_for=datetime.combine(due, time(9)),
        payload={"push_metadata": {
            "tier": "C", "push_kind": "main", "explicit": True}})
    session.add_all([delivered, explicit])
    await session.commit()

    result = await run_push_plan_sweep(
        session, now=now, owner_ids=[mock_user.id],
        daily_cap=1, weekly_cap=5)
    # Tier A defers counted rather than busting the cap or
    # cancelling delivered/explicit pushes; nothing materializes.
    assert result["displaced"] == 0
    assert result["materialized"] == 0
    assert result["deferred_reasons"].get("cap") == 1
    await session.refresh(delivered)
    await session.refresh(explicit)
    assert delivered.status == "delivered"
    assert explicit.status == "pending"

    # A stale/hand-built plan cannot cancel them at apply either,
    # including explicit intent recorded only on the commitment.
    owner_commitment = _commitment(
        mock_user.id, "Owner timed reminder", due,
        explicit_reminder_requested=True)
    session.add(owner_commitment)
    await session.flush()
    explicit_via_commitment = Notification(
        owner_user_id=mock_user.id, commitment_id=owner_commitment.id,
        kind="commitment_due", title="Owner timed", status="pending",
        scheduled_for=datetime.combine(due, time(10)), payload={})
    session.add(explicit_via_commitment)
    await session.commit()
    stale = PushPlan(displaced=[
        {"id": str(delivered.id), "displaced_by": "x",
         "reason": "tier_a_displacement"},
        {"id": str(explicit.id), "displaced_by": "x",
         "reason": "tier_a_displacement"},
        {"id": str(explicit_via_commitment.id), "displaced_by": "x",
         "reason": "tier_a_displacement"},
    ])
    assert await apply_push_displacements(
        session, mock_user.id, stale) == 0
    await session.refresh(explicit_via_commitment)
    assert explicit_via_commitment.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cap_zero_defers_proactive_explicit_bypass_counted(
        session, mock_user):
    now = _now()
    due = now.date() + timedelta(days=3)
    await _profile(session, mock_user.id)
    explicit = _commitment(
        mock_user.id, "My own reminder task", due,
        explicit_reminder_requested=True)
    proactive = _commitment(
        mock_user.id, "Renew nursing licence payment", due, tier="A")
    session.add_all([explicit, proactive])
    await session.commit()

    result = await run_push_plan_sweep(
        session, now=now, owner_ids=[mock_user.id],
        daily_cap=0, weekly_cap=0)
    assert result["deferred_reasons"].get("cap_zero") == 1
    # Explicit bypass fires are planned over cap 0 and counted in
    # the allocation/audit, never invisible.
    assert result["explicit_bypass_fires"] == 2  # lead + main
    assert result["materialized"] == 1
    rows = await _notifications(session, mock_user.id)
    assert {r.commitment_id for r in rows} == {explicit.id}
    audit = (await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.action == "push_plan_applied"))).scalars().first()
    assert audit.detail["explicit_bypass_fires"] == 2
    assert audit.detail["deferred_reasons"] == {"cap_zero": 1}
    assert sum(audit.detail["allocated"].values()) == 2


@pytest.mark.asyncio
@pytest.mark.integration
async def test_night_digest_defers_to_morning_and_ratifies_nothing(
        session, mock_user):
    # BY shape: sweep at 23:55 local inside quiet hours. The plan
    # allocates the digest; materialization clamps to 08:00 next
    # morning -- never a night push, never after the due day.
    now = datetime(2027, 1, 6, 23, 55)
    due = now.date() + timedelta(days=1)
    await _profile(
        session, mock_user.id,
        quiet={"start": "22:00", "end": "08:00"})
    card = ReviewItem(
        user_id=mock_user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Confirm this task: Renew nursing licence",
        payload={"due_date": due.isoformat()},
        consequential=True, confidence=0.95)
    session.add(card)
    await session.commit()

    result = await run_push_plan_sweep(
        session, now=now, owner_ids=[mock_user.id],
        daily_cap=5, weekly_cap=10)
    assert result["materialized"] == 1
    rows = await _notifications(session, mock_user.id)
    assert len(rows) == 1
    assert rows[0].kind == "inbox_escalation"
    assert rows[0].scheduled_for == datetime(2027, 1, 7, 8, 0)
    assert "not confirmed" in rows[0].title.casefold()
    await session.refresh(card)
    assert card.status == "pending"  # silence is not consent


@pytest.mark.asyncio
@pytest.mark.integration
async def test_failure_isolation_and_per_owner_bound(
        session, mock_user, monkeypatch):
    now = _now()
    due = now.date() + timedelta(days=3)
    bad = User(id=uuid.uuid4(), username="bad-owner", is_active=True,
               hashed_password="x")
    bad_id, owner_id = bad.id, mock_user.id
    session.add(bad)
    await session.commit()
    await _profile(session, owner_id)
    session.add_all([
        _commitment(owner_id, "Submit payroll summary", due),
        _commitment(owner_id, "Pay transit pass renewal", due),
    ])
    await session.commit()

    import app.services.stakes_gate as stakes_gate

    original = stakes_gate.plan_owner_pushes

    async def flaky(session_, candidate_owner_id, **kwargs):
        if candidate_owner_id == bad_id:
            raise RuntimeError("synthetic owner failure")
        return await original(session_, candidate_owner_id, **kwargs)

    monkeypatch.setattr(stakes_gate, "plan_owner_pushes", flaky)
    result = await run_push_plan_sweep(
        session, now=now, owner_ids=[bad_id, owner_id],
        per_owner_plan_limit=1, daily_cap=5, weekly_cap=10)
    assert result["errors"] == 1
    assert result["owners"] == 1  # bad owner never blocks the rest
    assert result["materialized"] == 1
    # Bound: one planned fire handed to delivery this run; the
    # overflow defers counted for the next interval.
    assert result["planned_fires"] == 1
    assert result["deferred_reasons"].get("scheduler_bound") == 3
    rows = await _notifications(session, owner_id)
    assert len({r.commitment_id for r in rows}) == 1


def test_register_push_plan_scheduler_config_interval():
    calls = []

    class FakeScheduler:
        def add_job(self, runner, trigger, **kwargs):
            calls.append((runner, trigger, kwargs))

    runner = object()
    assert register_push_plan_scheduler(
        FakeScheduler(), enabled=False, interval_minutes=15,
        runner=runner) is False
    assert calls == []
    assert register_push_plan_scheduler(
        FakeScheduler(), enabled=True, interval_minutes=1,
        runner=runner) is True
    _runner, trigger, kwargs = calls[0]
    assert trigger == "interval"
    assert kwargs["minutes"] == 5  # floor, never a hot loop
    assert kwargs["id"] == "push_plan_scheduler"
    assert kwargs["max_instances"] == 1
    assert kwargs["coalesce"] is True
