"""Megaloop DF: held-push lead timing (smoke c22 ignorer/typical).

c22 ignorer: DE's count-only held push fired, but overdue-framed
on/after the due day (p4 standalone d8 evening for a d8 due, d13
23:55 local delivered d14 for a d13 due; p3 first append d12, five
days after invoice-1's d7 due) -- no warning by due-48h. c22
typical: the same rung fired once in p1 where the actor was already
deciding attribution piles, costing precision 1.0 -> 0.917.

Diagnosis: (1) ``held_due_signal`` only counted overdue..tomorrow,
so a due-3/due-2 warning could not exist; (2) the CM scheduler
only sweeps when a named provisional/digest is planned, so a
held-only owner was never swept on the 15-minute cadence -- sweeps
rode irregular surface opens, hence evening/night-clamped fires;
(3) the digest fire time is ``clamp(sweep moment)``, no 09:00 lead
slot, so a 23:55 sweep delivered next morning, past due.

DF semantics pinned here (held titles never leak, silence never
ratifies, caps exact):
1. Standalone/append count timing opens at due-3d: due in 2-3 days
   reads "due soon" (never "overdue"), nominal fire 09:00
   owner-local (quiet/night clamped); a lead-afternoon sweep defers
   to the due-48h 09:00 slot, a first sighting at/inside due-48h
   fires at once (clamped) rather than waiting past the deadline.
2. Bounded 1/day on the *firing* day, same proactive caps; a
   pending standalone whose pile got decided is cancelled, never
   delivered stale.
3. Post-reject still-held piles never stand alone (DE), far-due
   (>3d) held rows are not counted yet.
4. Already-deciding suppression: an attribution decision in the
   last 48h suppresses the *lead* rung only (typical precision);
   the urgent rung (due tomorrow or sooner) still fires.
5. The CM plan carries a count-only held digest candidate so the
   scheduler materializes the sweep for a held-only owner.
Synthetic only; ``now`` injected.
"""

import json
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.attention import set_attention_settings
from app.services.escalation import NOTIFICATION_KIND, sweep_inbox_escalations
from app.services.push_plan_scheduler import run_push_plan_sweep

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 18, 0)  # naive UTC; owner-local Jan 6 11:00


async def _profile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()


def _held_row(user, title, due, **data):
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        confidence=0.55,
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "attribution_pending": True, "quarantined": True,
              **data})


async def _notices(session, user):
    return list((await session.execute(select(Notification).where(
        Notification.owner_user_id == user.id))).scalars())


def _local(moment):
    return moment.replace(tzinfo=ZoneInfo("UTC")).astimezone(
        ZoneInfo(ZONE))


def _assert_no_leak(push, *secrets):
    blob = json.dumps({"t": push.title, "b": push.body, "p": push.payload})
    for secret in secrets:
        assert secret not in blob, secret


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ignorer_held_due_in_2d_warns_due_soon(session, mock_user):
    """Red shape: ignorer, held S1 due in 2 days, no named digest.

    The count push must fire by due-48h, due-soon framed, count
    only; 1/day on re-sweep; nothing ratifies.
    """
    await _profile(session, mock_user)
    due = date(2027, 1, 8)
    session.add_all([
        _held_row(mock_user, "Submit Hartman payroll summary 1", due),
        _held_row(mock_user, "Sign Ella field trip form 1", due),
        ReviewItem(
            user_id=mock_user.id, kind="attribution_correction",
            source_type="attribution_pile", source_id=uuid.uuid4(),
            title="Are these yours? 2 held items addressed to Tentative",
            payload={"guessed_label": "Tentative"},
            consequential=True, confidence=0.55, priority="high"),
    ])
    await session.commit()

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["held_due"]["count"] == 2, result
    assert result["held_due"]["window"] == "due_soon", result
    assert result["notification_id"] is not None, result
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    push = notices[0]
    assert push.kind == NOTIFICATION_KIND
    assert push.payload.get("standalone_held_due") is True
    assert "2 held items due soon" in (push.title or ""), push.title
    assert "overdue" not in (push.title or "").casefold()
    _assert_no_leak(push, "Ella", "Hartman", "Tentative", "payroll")
    fire = _local(push.scheduled_for)
    # Fires on the due-48h day, inside the day guard -- not on/after due.
    assert fire.date() == date(2027, 1, 6), fire
    assert 8 <= fire.hour < 21, fire

    again = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(hours=3))
    await session.commit()
    assert again["notification_id"] == result["notification_id"], again
    assert len(await _notices(session, mock_user)) == 1

    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert rows and all(
        row.status == "suggested"
        and (row.data or {}).get("attribution_pending") is True
        for row in rows), rows


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_lead_slot_0900_morning_and_afternoon(session, mock_user):
    """Due-3 morning sweep defers to 09:00 local same day."""
    await _profile(session, mock_user)
    session.add(_held_row(
        mock_user, "Submit Physics lab report 1", date(2027, 1, 9)))
    await session.commit()
    # Jan 6 08:00 local.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 6, 15, 0))
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user))[0]
    fire = _local(push.scheduled_for)
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 6), 9, 0), fire
    assert "1 held item due soon" in (push.title or ""), push.title


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_lead_afternoon_defers_to_due48h_slot(session, mock_user):
    """Due-3 afternoon sweep: next slot is due-48h 09:00, and the
    firing day still gets exactly one standalone even at cap 2."""
    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=2)
    session.add(_held_row(
        mock_user, "Submit Physics lab report 1", date(2027, 1, 9)))
    await session.commit()
    # Jan 6 16:00 local (due-3 afternoon).
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 6, 23, 0))
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user))[0]
    fire = _local(push.scheduled_for)
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 7), 9, 0), fire

    # Firing-day morning re-sweep updates the same push, never a second.
    again = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 16, 0))
    await session.commit()
    assert again["notification_id"] == result["notification_id"], again
    assert len(await _notices(session, mock_user)) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_pending_standalone_cancelled_when_decided(
    session, mock_user,
):
    """A lead standalone scheduled for 09:00 must not deliver stale
    after the pile is decided (precision bound)."""
    await _profile(session, mock_user)
    row = _held_row(
        mock_user, "Submit Physics lab report 1", date(2027, 1, 9))
    session.add(row)
    await session.commit()
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 6, 15, 0))
    await session.commit()
    assert result["notification_id"] is not None, result

    # Attribution decided before the slot: row leaves the held set.
    row.data = {**(row.data or {}), "attribution_pending": False,
                "quarantined": False}
    row.status = "planned"
    session.add(row)
    await session.commit()
    again = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 6, 16, 0))
    await session.commit()
    push = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert push.status == "cancelled", push
    assert again["notification_id"] is None, again


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_append_due_soon_and_bounds(session, mock_user):
    """Append opens at due-3 too; post-reject / far-due never alone."""
    await _profile(session, mock_user)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1",
                  date(2027, 1, 9)),
        Commitment(
            owner_user_id=mock_user.id, title="Submit history essay",
            status="suggested",
            data={"due_date": "2027-01-07", "due_local_date": "2027-01-07",
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "interpretation_confidence": 0.9}),
    ])
    await session.commit()
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None, result
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    assert "history essay" in (notices[0].title or "")
    assert "1 held item due soon" in (notices[0].body or ""), notices[0].body
    _assert_no_leak(notices[0], "Physics")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_post_reject_due2d_and_far_due_no_standalone(
    session, mock_user,
):
    await _profile(session, mock_user)
    session.add_all([
        # Post-reject still-held, due in 2d: counts, never stands alone.
        Commitment(
            owner_user_id=mock_user.id, title="Finish Calculus set 3",
            status="suggested", confidence=0.55,
            data={"due_date": "2027-01-08", "due_local_date": "2027-01-08",
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "quarantined": True}),
        # Undecided but due in 4d: outside the lead window, uncounted.
        _held_row(mock_user, "Renew licence payment", date(2027, 1, 10)),
    ])
    await session.commit()
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["held_due"]["count"] == 1, result
    assert result["held_due"]["undecided_count"] == 0, result
    assert result["notification_id"] is None, result
    assert await _notices(session, mock_user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_recently_deciding_suppresses_lead_not_urgent(
    session, mock_user,
):
    """Typical actor already deciding: no lead standalone; the
    urgent rung still protects if the pile stays undecided."""
    await _profile(session, mock_user)
    decided = ReviewItem(
        user_id=mock_user.id, kind="attribution_correction",
        source_type="attribution_pile", source_id=uuid.uuid4(),
        title="Are these yours? 1 held item addressed to Tentative",
        payload={"guessed_label": "Tentative", "resolved_by": "attribution_owner"},
        consequential=True, confidence=0.55, priority="high",
        status="accepted", decided_at=BASE - timedelta(hours=2))
    session.add_all([
        decided,
        _held_row(mock_user, "Submit Physics lab report 1",
                  date(2027, 1, 9)),
    ])
    await session.commit()

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] == "held_due_recently_deciding", result
    assert await _notices(session, mock_user) == []

    # Due tomorrow, another decision two hours ago: urgent still fires.
    decided.decided_at = datetime(2027, 1, 8, 16, 0)
    session.add(decided)
    await session.commit()
    urgent = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 8, 18, 0))
    await session.commit()
    assert urgent["notification_id"] is not None, urgent
    push = (await _notices(session, mock_user))[0]
    assert "1 held item due tomorrow" in (push.title or ""), push.title
    _assert_no_leak(push, "Physics", "Tentative")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scheduler_sweeps_held_only_owner_in_lead_window(
    session, mock_user,
):
    """CM cadence: held-only owner, due in 2d, no surface open --
    the push-plan scheduler materializes the count push itself."""
    await _profile(session, mock_user)
    session.add(_held_row(
        mock_user, "Submit Hartman payroll summary 1", date(2027, 1, 8)))
    await session.commit()

    result = await run_push_plan_sweep(
        session, now=BASE, owner_ids=[mock_user.id])
    assert result["errors"] == 0, result
    assert result["materialized"] == 1, result
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    assert "1 held item due soon" in (notices[0].title or ""), notices[0].title
    _assert_no_leak(notices[0], "Hartman", "payroll")

    again = await run_push_plan_sweep(
        session, now=BASE + timedelta(minutes=15),
        owner_ids=[mock_user.id])
    assert again["errors"] == 0, again
    assert len(await _notices(session, mock_user)) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_lead_slot_quiet_hours_clamp(session, mock_user):
    """09:00 slot inside quiet hours defers to quiet end, same day."""
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE,
        quiet_hours={"start": "08:30", "end": "10:00"}))
    session.add(_held_row(
        mock_user, "Submit Physics lab report 1", date(2027, 1, 9)))
    await session.commit()
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 6, 15, 0))
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user))[0]
    fire = _local(push.scheduled_for)
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 6), 10, 0), fire


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_deferred_slot_charged_to_firing_day_cap(
    session, mock_user,
):
    """Caps exact: tomorrow's budget already spent at cap 1, so a
    standalone deferred to tomorrow 09:00 is suppressed, not
    charged to today's free slot."""
    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=1)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1",
                  date(2027, 1, 9)),
        Notification(
            owner_user_id=mock_user.id, kind="commitment_due",
            idempotency_key="df-existing-tomorrow", channel="local",
            title="Existing reminder", body="Existing",
            scheduled_for=datetime(2027, 1, 7, 19, 0),  # Jan 7 12:00 local
            payload={"items": []}),
    ])
    await session.commit()
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 6, 23, 0))
    await session.commit()
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] == "proactive_cap", result
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    assert notices[0].kind == "commitment_due"
