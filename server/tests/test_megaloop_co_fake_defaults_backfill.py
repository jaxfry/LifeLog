"""CO: fake defaults demoted to unknown/inferred/proposed, and the
CB sweep gains a paged backfill cursor beyond 500 captures/user.

Synthetic only. Unknown capacity/planned minutes must stay unknown in
every recorded surface while planning/focus keep working; the sweep
must reach captures older than the recent window, bounded per pass
and idempotent, with shared/established evidence carried across
pages.
"""

import uuid
from datetime import datetime, time, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.api.commitments import FocusStart, PlanGenerate
from app.models.auth import User
from app.models.captures import Capture
from app.models.config import Extension
from app.models.files import Commitment
from app.models.planning import (
    AvailabilityWindow,
    PlannerRun,
    PlanningProfile,
    WorkSession,
)
from app.models.sources import SourceConnection
from app.services.next_steps import suggest_next_step
from app.services.planning import generate_plan, regenerate_current_plan
from app.services.shared_device import sweep_shared_sources
from app.services.tools import GeneratePlanArgs, execute_tool

BASE = datetime(2026, 9, 7, 9, 0)  # a Monday


def _commitment(user_id, title="Essay", estimate=90, **kw) -> Commitment:
    kw.setdefault("due_at", BASE + timedelta(days=4))
    return Commitment(
        owner_user_id=user_id, title=title, status="planned",
        data={"estimated_minutes": estimate}, **kw)


async def _latest_run(session: AsyncSession) -> PlannerRun:
    runs = list((await session.execute(
        select(PlannerRun).order_by(PlannerRun.created_at))).scalars())
    assert runs
    return runs[-1]


@pytest.mark.unit
def test_api_and_tool_defaults_are_unknown_not_invented():
    plan = PlanGenerate(start_at=BASE, end_at=BASE + timedelta(days=1))
    assert plan.daily_capacity_minutes is None
    focus = FocusStart(commitment_id=uuid.uuid4())
    assert focus.planned_minutes is None
    assert GeneratePlanArgs().daily_capacity_minutes is None


@pytest.mark.integration
async def test_unknown_capacity_proposed_labelled_planning_works(
    session: AsyncSession, mock_user: User,
):
    session.add(_commitment(mock_user.id))
    await session.commit()
    blocks = await generate_plan(
        session, BASE, BASE + timedelta(days=2),
        owner_user_id=mock_user.id, block_minutes=30)
    await session.commit()
    # Planning is unbroken: the proposed capacity schedules as the
    # old silent default did (90 estimate minutes in 30-minute blocks).
    assert len(blocks) == 3
    assert all("Daily capacity unknown; proposed 120" in b.rationale
               for b in blocks)
    run = await _latest_run(session)
    assert run.inputs["daily_capacity_minutes"] is None
    assert run.inputs["daily_capacity"] == {
        "known_minutes": None, "effective_minutes": 120,
        "source": "proposed", "evidence": "unknown",
        "profile_weekday_overrides": False}
    assert run.output["daily_capacity"]["source"] == "proposed"
    # The proposal was never written back as the owner's capacity.
    assert (await session.execute(
        select(PlanningProfile))).scalars().first() is None

    # Regeneration re-resolves instead of hardening the proposal:
    # once profile evidence exists, capacity is inferred from it.
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        daily_capacity_minutes={"monday": 30}, buffer_days=0))
    await session.commit()
    await regenerate_current_plan(
        session, mock_user.id, changed_at=BASE + timedelta(hours=1))
    await session.commit()
    run = await _latest_run(session)
    assert run.inputs["daily_capacity_minutes"] is None
    assert run.inputs["daily_capacity"]["source"] == "inferred"
    assert run.inputs["daily_capacity"]["effective_minutes"] == 30


@pytest.mark.integration
async def test_capacity_inferred_from_profile_weekdays(
    session: AsyncSession, mock_user: User,
):
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="UTC",
        daily_capacity_minutes={"monday": 30, "tuesday": 60},
        preferred_block_minutes=[30], buffer_days=0))
    session.add(_commitment(mock_user.id))
    await session.commit()
    blocks = await generate_plan(
        session, BASE, BASE + timedelta(days=3), owner_user_id=mock_user.id)
    await session.commit()
    run = await _latest_run(session)
    capacity = run.inputs["daily_capacity"]
    assert capacity["source"] == "inferred"
    assert capacity["evidence"] == "planning_profile_weekday_capacity"
    assert capacity["known_minutes"] is None
    assert capacity["effective_minutes"] == 45  # median of 30/60
    per_day: dict[str, int] = {}
    for block in blocks:
        key = block.start_at.date().isoformat()
        per_day[key] = per_day.get(key, 0) + int(
            (block.end_at - block.start_at).total_seconds() // 60)
    # Stated weekday capacities still govern their own days.
    assert per_day["2026-09-07"] == 30
    assert per_day["2026-09-08"] == 60
    assert all("inferred as 45" in b.rationale for b in blocks)


@pytest.mark.integration
async def test_capacity_inferred_from_availability_and_history(
    session: AsyncSession, mock_user: User,
):
    session.add_all([
        AvailabilityWindow(owner_user_id=mock_user.id, weekday=0,
                           starts_at=time(16), ends_at=time(17),
                           kind="available"),
        AvailabilityWindow(owner_user_id=mock_user.id, weekday=1,
                           starts_at=time(16), ends_at=time(18),
                           kind="available"),
        _commitment(mock_user.id),
    ])
    await session.commit()
    blocks = await generate_plan(
        session, BASE, BASE + timedelta(days=3),
        owner_user_id=mock_user.id, block_minutes=30)
    await session.commit()
    assert blocks
    capacity = (await _latest_run(session)).inputs["daily_capacity"]
    assert capacity["source"] == "inferred"
    assert capacity["evidence"] == "availability_windows"
    assert capacity["effective_minutes"] == 90  # median of 60/120


@pytest.mark.integration
async def test_capacity_inferred_from_observed_work_sessions(
    session: AsyncSession, mock_user: User,
):
    commitment = _commitment(mock_user.id, estimate=120)
    session.add(commitment)
    await session.flush()
    for days_ago, minutes in ((3, 40), (2, 80)):
        start = BASE - timedelta(days=days_ago)
        session.add(WorkSession(
            owner_user_id=mock_user.id, commitment_id=commitment.id,
            started_at=start, ended_at=start + timedelta(minutes=minutes),
            planned_minutes=None, status="completed"))
    await session.commit()
    blocks = await generate_plan(
        session, BASE, BASE + timedelta(days=3),
        owner_user_id=mock_user.id, block_minutes=30)
    await session.commit()
    capacity = (await _latest_run(session)).inputs["daily_capacity"]
    assert capacity["source"] == "inferred"
    assert capacity["evidence"] == "observed_work_sessions"
    assert capacity["sample_days"] == 2
    assert capacity["effective_minutes"] == 60  # median of 40/80
    per_day: dict[str, int] = {}
    for block in blocks:
        key = block.start_at.date().isoformat()
        per_day[key] = per_day.get(key, 0) + int(
            (block.end_at - block.start_at).total_seconds() // 60)
    assert per_day and all(value <= 60 for value in per_day.values())


@pytest.mark.integration
async def test_explicit_capacity_still_explicit_and_validated(
    session: AsyncSession, mock_user: User,
):
    session.add(_commitment(mock_user.id, estimate=60))
    await session.commit()
    blocks = await generate_plan(
        session, BASE, BASE + timedelta(days=2),
        owner_user_id=mock_user.id, daily_capacity_minutes=60,
        block_minutes=30)
    await session.commit()
    assert len(blocks) == 2
    assert all("capacity unknown" not in b.rationale for b in blocks)
    capacity = (await _latest_run(session)).inputs["daily_capacity"]
    assert capacity == {"known_minutes": 60, "effective_minutes": 60,
                        "source": "explicit", "evidence": "caller",
                        "profile_weekday_overrides": False}
    # A block larger than a *stated* capacity is still contradictory.
    with pytest.raises(ValueError, match="daily capacity"):
        await generate_plan(
            session, BASE, BASE + timedelta(days=1),
            owner_user_id=mock_user.id, daily_capacity_minutes=30,
            block_minutes=45)
    await session.rollback()


@pytest.mark.integration
async def test_tool_plan_without_capacity_discloses_proposal(
    session: AsyncSession, mock_user: User,
):
    session.add(_commitment(
        mock_user.id, estimate=30, due_at=datetime.now() + timedelta(days=2)))
    await session.commit()
    result = await execute_tool(
        session, user_id=mock_user.id, area_id=None, name="generate_plan",
        arguments={"horizon_days": 1})
    assert result["blocks"]
    assert result["daily_capacity"]["source"] == "proposed"
    assert result["daily_capacity"]["known_minutes"] is None


@pytest.mark.integration
async def test_focus_unknown_planned_minutes_and_step_token(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
):
    created = await async_client.post("/api/v1/commitments", json={
        "title": "Physics lab", "due_at": "2026-09-11T20:00:00Z"})
    assert created.status_code == 201, created.text
    commitment_id = created.json()["id"]
    commitment = await session.get(Commitment, uuid.UUID(commitment_id))

    # Unknown duration: labelled proposal, token independent of it.
    unknown = await suggest_next_step(session, commitment, None)
    assert unknown["start_minutes"] == 25
    assert unknown["start_minutes_source"] == "proposed"
    assert unknown["start_minutes_evidence"] == "unknown"
    stated = await suggest_next_step(session, commitment, 15)
    assert stated["start_minutes_source"] == "explicit"
    assert stated["token"] == unknown["token"]

    # Adopting the step without stating a plan records no fake plan.
    started = await async_client.post("/api/v1/focus/start", json={
        "commitment_id": commitment_id, "step_token": unknown["token"]})
    assert started.status_code == 201, started.text
    assert started.json()["planned_minutes"] is None
    work = await session.get(WorkSession, uuid.UUID(started.json()["id"]))
    assert work.planned_minutes is None
    assert work.data["suggested_step"]["start_minutes_source"] == "proposed"
    finished = await async_client.post(
        f"/api/v1/focus/{started.json()['id']}/finish",
        json={"status": "completed"})
    assert finished.status_code == 200, finished.text

    # An explicitly stated plan is still recorded as stated.
    started = await async_client.post("/api/v1/focus/start", json={
        "commitment_id": commitment_id, "planned_minutes": 5})
    assert started.status_code == 201, started.text
    assert started.json()["planned_minutes"] == 5


@pytest.mark.integration
async def test_suggested_start_inferred_from_estimate(
    session: AsyncSession, mock_user: User,
):
    commitment = _commitment(mock_user.id, estimate=10)
    session.add(commitment)
    await session.commit()
    step = await suggest_next_step(session, commitment, None)
    assert step["start_minutes"] == 10
    assert step["start_minutes_source"] == "inferred"
    assert step["start_minutes_evidence"] == "commitment_estimate"


# --- backfill cursor ---------------------------------------------------

def _capture(user_id, captured_at, *, text="Notes about groceries.",
             intent="Note", **kw) -> Capture:
    values = dict(
        user_id=user_id, kind="note", captured_at=captured_at,
        intent=intent, text_content=text, context_hints={},
        actor_kind="owner", subject_kind="self",
        attribution_source="owner_authored", attribution_confidence=1.0)
    values.update(kw)
    return Capture(**values)


def _legacy_robin(user_id, captured_at, n) -> Capture:
    return _capture(
        user_id, captured_at, intent=f"Renew Robin Ashford licence {n}",
        text=(f"Hi Robin Ashford,\n\nReminder: renew licence {n} "
              f"due 2026-09-25. This is for Robin Ashford."),
        context_hints={"source": "clip", "source_app": "Mail"},
        attribution_source="default", attribution_confidence=None)


@pytest.mark.integration
async def test_backfill_reaches_beyond_500_in_one_bounded_pass(
    session: AsyncSession, mock_user: User,
):
    base = datetime(2026, 9, 20, 12, 0)
    rows = [_capture(mock_user.id, base - timedelta(minutes=n))
            for n in range(504)]
    legacy = _legacy_robin(mock_user.id, base - timedelta(minutes=504), 1)
    explicit = _legacy_robin(mock_user.id, base - timedelta(minutes=505), 2)
    explicit.attribution_source = "explicit"
    explicit.attribution_confidence = 1.0
    session.add_all([*rows, legacy, explicit])
    await session.commit()

    result = await sweep_shared_sources(
        session, mock_user.id, owner_labels=["regular"])
    # Recent window (500) + one backfill page: the legacy row older
    # than every recent capture is finally reached, in one pass.
    assert result["recent_scanned"] == 500
    assert result["backfill_scanned"] == 6
    assert result["scanned"] == 506
    assert result["backfill_wrapped"] is True
    assert result["quarantined"] >= 1 and result["backfilled"] >= 1
    await session.refresh(legacy)
    await session.refresh(explicit)
    assert legacy.actor_kind == "unknown"
    # Explicit owner confirmation in the backfill page stands.
    assert (explicit.actor_kind, explicit.attribution_source) == (
        "owner", "explicit")

    again = await sweep_shared_sources(
        session, mock_user.id, owner_labels=["regular"])
    assert again["quarantined"] == 0 and again["backfilled"] == 0


@pytest.mark.integration
async def test_backfill_cursor_pages_wraps_and_new_arrivals_do_not_starve(
    session: AsyncSession, mock_user: User,
):
    base = datetime(2026, 9, 20, 12, 0)
    fillers = [_capture(mock_user.id, base - timedelta(days=n))
               for n in range(3)]
    legacy = [_legacy_robin(mock_user.id, base - timedelta(days=3 + n), n)
              for n in range(4)]
    session.add_all([*fillers, *legacy])
    await session.commit()

    first = await sweep_shared_sources(
        session, mock_user.id, owner_labels=["regular"], limit=3)
    assert first["recent_scanned"] == 3
    assert first["backfill_scanned"] == 3
    assert first["backfill_wrapped"] is False
    assert first["backfill_cursor"] is not None
    assert first["quarantined"] == 3

    # A new arrival shifts the recent window; the keyset cursor does
    # not move, so the oldest legacy row is still reached next pass.
    session.add(_capture(mock_user.id, base + timedelta(days=1)))
    await session.commit()
    second = await sweep_shared_sources(
        session, mock_user.id, owner_labels=["regular"], limit=3)
    assert second["backfill_scanned"] == 1
    assert second["backfill_wrapped"] is True
    assert second["backfill_cursor"] is None
    assert second["quarantined"] == 1
    for row in legacy:
        await session.refresh(row)
        assert row.actor_kind == "unknown"

    # Rescanning the same pages is idempotent.
    third = await sweep_shared_sources(
        session, mock_user.id, owner_labels=["regular"], limit=3)
    assert third["quarantined"] == 0 and third["backfilled"] == 0


@pytest.mark.integration
async def test_shared_evidence_carries_across_backfill_pages(
    session: AsyncSession, mock_user: User,
):
    base = datetime(2026, 9, 20, 12, 0)
    fillers = [_capture(mock_user.id, base - timedelta(days=n))
               for n in range(3)]
    # Page 1 (older than recent): cue-less mail, not yet known shared.
    cueless = [_capture(
        mock_user.id, base - timedelta(days=3 + n),
        intent=f"Pay deposit {n}",
        text=f"Reminder: pay deposit {n} due 2026-09-25.",
        context_hints={"source": "clip", "source_app": "Mail"},
        attribution_source="clip", attribution_confidence=0.65)
        for n in range(3)]
    # Page 2: the same mailbox names both the owner and Robin.
    evidence_page = [
        _capture(mock_user.id, base - timedelta(days=6),
                 intent="Renew Robin Ashford licence",
                 text="Hi Robin Ashford,\n\nReminder: renew licence "
                      "due 2026-09-25.",
                 context_hints={"source": "clip", "source_app": "Mail"},
                 attribution_source="clip", attribution_confidence=0.65),
        _capture(mock_user.id, base - timedelta(days=7),
                 intent="Renew library card",
                 text="Hi regular,\n\nReminder: renew library card "
                      "due 2026-09-25.",
                 context_hints={"source": "clip", "source_app": "Mail"},
                 attribution_source="clip", attribution_confidence=0.65),
        _capture(mock_user.id, base - timedelta(days=8)),
    ]
    session.add_all([*fillers, *cueless, *evidence_page])
    await session.commit()

    async def sweep():
        return await sweep_shared_sources(
            session, mock_user.id, owner_labels=["regular"], limit=3)

    await sweep()  # recent + cue-less page: sharing not yet known
    for row in cueless:
        await session.refresh(row)
        assert row.actor_kind == "owner"
    await sweep()  # evidence page: mailbox proved shared
    await sweep()  # wrap: evidence becomes the previous cycle
    result = await sweep()  # cue-less page again, evidence carried
    # DH: carried shared evidence tags cue-less items weak
    # (inference ceiling); it never quarantines them. Only the
    # Robin belonging-cue row itself held, on its own page.
    assert result["quarantined"] == 0
    assert result["weak_tagged"] >= 3
    for row in cueless:
        await session.refresh(row)
        assert row.actor_kind == "owner"
        assert row.context_hints["attribution_weak"]["reason"] == \
            "shared_source"
        assert "attribution_proposal" not in row.context_hints
    await session.refresh(evidence_page[0])
    assert evidence_page[0].actor_kind == "unknown"
    assert (await sweep())["quarantined"] == 0


@pytest.mark.integration
async def test_established_evidence_releases_provisional_across_pages(
    session: AsyncSession, mock_user: User,
):
    session.add(Extension(id="com.test.mail", version="1", config={}))
    await session.flush()
    connection = SourceConnection(
        user_id=mock_user.id, extension_id="com.test.mail",
        name="Mailbox", config={})
    session.add(connection)
    await session.flush()
    base = datetime(2026, 9, 20, 12, 0)
    fillers = [_capture(mock_user.id, base - timedelta(days=n))
               for n in range(3)]
    provisional = _capture(
        mock_user.id, base - timedelta(days=3),
        intent="Pay retreat deposit",
        text="Reminder: pay the retreat deposit due 2026-09-25.",
        source_connection_id=connection.id,
        context_hints={"attribution_proposal": {
            "reason": "unestablished_source", "guessed_label": None,
            "quarantined": True}},
        actor_kind="unknown", subject_kind="unknown",
        attribution_source="inferred", attribution_confidence=0.55)
    page_one_rest = [_capture(mock_user.id, base - timedelta(days=4 + n))
                     for n in range(2)]
    # Page 2: three owner-named items establish the mailbox.
    owner_page = [_capture(
        mock_user.id, base - timedelta(days=6 + n),
        intent=f"Renew library card {n}",
        text=f"Hi regular,\n\nReminder: renew library card {n} "
             f"due 2026-09-25.",
        source_connection_id=connection.id,
        attribution_source="source", attribution_confidence=0.65)
        for n in range(3)]
    session.add_all([*fillers, provisional, *page_one_rest, *owner_page])
    await session.commit()

    async def sweep():
        return await sweep_shared_sources(
            session, mock_user.id, owner_labels=["regular"], limit=3)

    # DH: a manufactured unestablished-source hold needs no
    # establishment evidence to release -- it never had belonging
    # evidence. First sweep that reaches its page releases it.
    result = await sweep()
    assert result["released"] == 1
    await session.refresh(provisional)
    assert (provisional.actor_kind, provisional.subject_kind) == (
        "owner", "self")
    assert "attribution_proposal" not in (provisional.context_hints or {})
