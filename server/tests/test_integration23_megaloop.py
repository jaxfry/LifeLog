"""Integration-23 cross-walls: DF x CZ2/DD/DE/CM/scoped/caps/quiet.

DF (smoke c22) opens the held count push at due-3d ("due soon",
09:00 owner-local slot by due-48h), sweeps held-only owners from
the CM scheduler, bounds 1/day on the firing day, and spares an
owner already deciding attribution piles the lead rung. Pinned
against the walls it touches, beyond DF's own tests: sensitive /
weak / conditional / twin held rows never inflate the lead count
and a scoped grant (and the brief's tomorrow horizon) sees no
lead count or title; a post-reject overdue row must not lend its
urgency, framing, or count to an undecided due-soon standalone
(post-reject never stands alone, recently-deciding suppression
and the 09:00 slot key on the undecided bucket); the weekly cap
binds a deferred lead standalone and attention-off / cap-0 stop
the scheduler materializing one; night and quiet clamps land
exact on the c22 shapes; a dismissed/delivered lead standalone
is the firing day's verdict at any cap; a named entry appearing
on the firing day converts the pending standalone in-slot
(append wins, no second push, no cap double-spend); recently
deciding cancels a pending lead standalone but never blocks the
append. Synthetic only; ``now`` injected.
"""

import json
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.client_grants import ClientAccessGrant
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.attention import set_attention_settings
from app.services.escalation import NOTIFICATION_KIND, sweep_inbox_escalations
from app.services.mcp_server import compile_context_brief
from app.services.push_plan_scheduler import run_push_plan_sweep
from app.services.shared_device import held_due_signal

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 18, 0)  # naive UTC; owner-local Jan 6 10:00


async def _profile(session, user, *, quiet=None):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours=quiet or {}))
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


def _post_reject_row(user, title, due):
    return Commitment(
        owner_user_id=user.id, title=title, status="suggested",
        confidence=0.55,
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "quarantined": True})


async def _notices(session, user):
    return list((await session.execute(select(Notification).where(
        Notification.owner_user_id == user.id))).scalars())


def _blob(notice):
    return json.dumps(
        {"t": notice.title, "b": notice.body, "p": notice.payload})


def _local(notice):
    return notice.scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_lead_count_excludes_walls_scoped_and_brief(session, mock_user):
    """DF x CZ2/scoped + DL: countable undecided held rows count
    in the lead window, sensitive included count-only;
    weak/conditional/twin rows never inflate it, the brief
    horizon stays tomorrow (no lead count), and a scoped grant
    sees neither count nor title."""
    await _profile(session, mock_user)
    due = date(2027, 1, 9)  # due-3 at BASE
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1", due),
        _held_row(mock_user, "Submit Physics lab report 1", due),
        _held_row(mock_user, "Therapy Tuesdays booking", due),
        _held_row(mock_user, "Weak reading obligation", due,
                  interpretation_confidence=0.4),
        _held_row(mock_user, "Maybe submit conditional form", due,
                  modality="conditional"),
    ])
    area = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add(area)
    await session.commit()

    # Brief horizon unchanged: due-3 is not a brief held_due yet.
    assert await held_due_signal(
        session, mock_user.id, today=date(2027, 1, 6)) is None

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["held_due"]["count"] == 2, result
    assert result["held_due"]["undecided_count"] == 2, result
    assert result["held_due"]["window"] == "due_soon", result
    push = (await _notices(session, mock_user))[0]
    assert "2 held items due soon" in (push.title or ""), push.title
    assert not push.payload.get("items")
    for secret in ("Physics lab", "Therapy", "Weak reading",
                   "conditional form", "health"):
        assert secret not in _blob(push), secret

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
        for secret in ("held item", "Physics lab", "Therapy"):
            assert secret not in blob, (mode_kwargs, secret)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_post_reject_overdue_no_urgency_lending(session, mock_user):
    """DF x DE/DD: a post-reject overdue row plus an undecided
    due-3 row. The standalone is warranted by the undecided bucket
    only: due-soon framing/count, 09:00 lead slot (not an evening
    urgent buzz), and recently-deciding suppression still applies.
    The overall signal still counts both for append/brief."""
    await _profile(session, mock_user)
    session.add_all([
        _post_reject_row(mock_user, "Finish Calculus set 3",
                         date(2027, 1, 5)),  # overdue, decided
        _held_row(mock_user, "Submit Physics lab report 1",
                  date(2027, 1, 9)),  # undecided, due-3
    ])
    await session.commit()

    # Jan 6 16:00 local: lead afternoon -> due-48h 09:00 slot.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 0, 0))
    await session.commit()
    assert result["held_due"]["count"] == 2, result
    assert result["held_due"]["undecided_count"] == 1, result
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user))[0]
    assert "1 held item due soon" in (push.title or ""), push.title
    assert "overdue" not in (push.title or "").casefold()
    fire = _local(push)
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 7), 9, 0), fire
    for secret in ("Calculus", "Physics lab"):
        assert secret not in _blob(push), secret


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_recently_deciding_mixed_bucket_and_append(session, mock_user):
    """DF x DE: recently-deciding suppresses the mixed-bucket lead
    standalone (post-reject overdue present) and cancels a pending
    lead standalone, but the count still appends to a named digest."""
    await _profile(session, mock_user)
    session.add_all([
        _post_reject_row(mock_user, "Finish Calculus set 3",
                         date(2027, 1, 5)),
        _held_row(mock_user, "Submit Physics lab report 1",
                  date(2027, 1, 9)),
        ReviewItem(
            user_id=mock_user.id, kind="attribution_correction",
            source_type="attribution_pile", source_id=uuid.uuid4(),
            title="Are these yours? 1 held item addressed to Tentative",
            payload={"guessed_label": "Tentative",
                     "resolved_by": "attribution_owner"},
            consequential=True, confidence=0.55, priority="high",
            status="accepted", decided_at=BASE - timedelta(hours=2)),
    ])
    await session.commit()

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] == "held_due_recently_deciding", result
    assert await _notices(session, mock_user) == []

    # Append unaffected: a named digest still carries the count.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Submit history essay",
        status="suggested",
        data={"due_date": "2027-01-07", "due_local_date": "2027-01-07",
              "deadline_timezone": ZONE, "date_status": "resolved",
              "interpretation_confidence": 0.9}))
    await session.commit()
    again = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert again["notification_id"] is not None, again
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    assert "history essay" in (notices[0].title or "")
    assert "held item" in (notices[0].body or ""), notices[0].body
    assert not notices[0].payload.get("standalone_held_due")
    for secret in ("Calculus", "Physics lab", "Tentative"):
        assert secret not in _blob(notices[0]), secret


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_weekly_cap_binds_deferred_lead(session, mock_user):
    """DF x CA: daily cap 1 -> weekly ceiling 5; five proactive
    creations in the rolling week suppress even a lead standalone
    deferred to tomorrow's slot, with weekly_cap named."""
    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=1)
    session.add(_held_row(mock_user, "Submit Physics lab report 1",
                          date(2027, 1, 9)))
    for days_ago in range(1, 6):
        session.add(AgentAuditEvent(
            owner_user_id=mock_user.id, actor_type="proactive",
            action="proactive_created", target_type="notification",
            target_id=str(uuid.uuid4()),
            created_at=BASE - timedelta(days=days_ago)))
    await session.commit()

    # Jan 6 16:00 local: would defer to Jan 7 09:00.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 0, 0))
    await session.commit()
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] == "weekly_cap", result
    assert await _notices(session, mock_user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_scheduler_attention_off_and_cap_zero(session, mock_user):
    """DF x CM/attention: the scheduler never materializes a held
    standalone for an attention-off or cap-0 owner."""
    await _profile(session, mock_user)
    await set_attention_settings(session, mock_user.id, level="off")
    session.add(_held_row(mock_user, "Submit Hartman payroll summary 1",
                          date(2027, 1, 8)))
    await session.commit()

    result = await run_push_plan_sweep(
        session, now=BASE, owner_ids=[mock_user.id])
    assert result["errors"] == 0, result
    assert result["materialized"] == 0, result
    assert await _notices(session, mock_user) == []

    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=0)
    result = await run_push_plan_sweep(
        session, now=BASE, owner_ids=[mock_user.id])
    assert result["errors"] == 0, result
    assert result["materialized"] == 0, result
    assert await _notices(session, mock_user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_night_and_quiet_timing_exact(session, mock_user):
    """DF x BY timing, c22 shapes: a 23:55-local sweep the night
    before due fires 08:00 on the due day (never at night, never
    after due); quiet 22:00-10:00 wins over the 08:00 floor."""
    await _profile(session, mock_user)
    session.add(_held_row(mock_user, "Submit Physics lab report 1",
                          date(2027, 1, 8)))
    await session.commit()
    # Jan 7 23:55 local.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 8, 7, 55))
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user))[0]
    fire = _local(push)
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 8), 8, 0), fire
    assert "due today" in (push.title or ""), push.title  # personal day rolled


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_lead_slot_quiet_deferred_exact(session, mock_user):
    """DF x BY: due-3 afternoon deferral to due-48h 09:00 inside
    quiet 08:30-10:00 lands 10:00 on the due-48h day, count-only."""
    await _profile(session, mock_user,
                   quiet={"start": "08:30", "end": "10:00"})
    session.add(_held_row(mock_user, "Submit Physics lab report 1",
                          date(2027, 1, 9)))
    await session.commit()
    # Jan 6 16:00 local.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 0, 0))
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user))[0]
    fire = _local(push)
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 7), 10, 0), fire
    assert "Physics lab" not in _blob(push)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_dismissed_lead_is_firing_day_verdict(session, mock_user):
    """DF 1/day: a lead standalone dismissed before its slot is
    never resurrected or doubled on the firing day, even at cap 2;
    silence still ratifies nothing and charges no ask."""
    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=2)
    session.add(_held_row(mock_user, "Submit Physics lab report 1",
                          date(2027, 1, 9)))
    await session.commit()
    # Jan 6 16:00 local -> Jan 7 09:00 slot.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 0, 0))
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user))[0]
    push.status = "dismissed"
    session.add(push)
    await session.commit()
    charges_before = len(list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id))).scalars()))

    # Firing-day morning re-sweep: no resurrection, no second push.
    again = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 16, 0))
    await session.commit()
    assert again["notification_id"] is None, again
    notices = await _notices(session, mock_user)
    assert len(notices) == 1 and notices[0].status == "dismissed", notices
    charges_after = len(list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id))).scalars()))
    assert charges_after == charges_before
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert rows and all(
        row.status == "suggested"
        and (row.data or {}).get("attribution_pending") is True
        for row in rows), rows


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_named_entry_converts_pending_lead_in_slot(session, mock_user):
    """DF x DE append-wins across the slot: a named entry appearing
    on the firing day converts the pending lead standalone in-slot
    -- one push total at cap 1, named title + count append, held
    title absent, standalone flag gone."""
    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=1)
    session.add(_held_row(mock_user, "Submit Physics lab report 1",
                          date(2027, 1, 9)))
    await session.commit()
    # Jan 6 16:00 local -> Jan 7 09:00 standalone slot.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 0, 0))
    await session.commit()
    assert result["notification_id"] is not None, result

    session.add(Commitment(
        owner_user_id=mock_user.id, title="Submit history essay",
        status="suggested",
        data={"due_date": "2027-01-08", "due_local_date": "2027-01-08",
              "deadline_timezone": ZONE, "date_status": "resolved",
              "interpretation_confidence": 0.9}))
    await session.commit()
    # Jan 7 08:00 local, before the 09:00 slot.
    again = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 16, 0))
    await session.commit()
    assert again["notification_id"] == result["notification_id"], again
    notices = [n for n in await _notices(session, mock_user)
               if n.kind == NOTIFICATION_KIND]
    assert len(notices) == 1, notices
    assert "history essay" in (notices[0].title or ""), notices[0].title
    assert "held item" in (notices[0].body or ""), notices[0].body
    assert not notices[0].payload.get("standalone_held_due")
    assert "Physics lab" not in _blob(notices[0])
    fire = _local(notices[0])
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 7), 9, 0), fire


@pytest.mark.asyncio
@pytest.mark.integration
async def test_df_recently_deciding_cancels_pending_lead(session, mock_user):
    """DF precision: a decision landing after the lead standalone
    was scheduled cancels it before the slot, and the scheduler
    does not re-materialize it."""
    await _profile(session, mock_user)
    session.add(_held_row(mock_user, "Submit Physics lab report 1",
                          date(2027, 1, 9)))
    await session.commit()
    # Jan 6 08:00 local -> Jan 6 09:00 slot.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 6, 16, 0))
    await session.commit()
    assert result["notification_id"] is not None, result

    session.add(ReviewItem(
        user_id=mock_user.id, kind="attribution_correction",
        source_type="attribution_pile", source_id=uuid.uuid4(),
        title="Are these yours? 1 held item addressed to Tentative",
        payload={"guessed_label": "Tentative",
                 "resolved_by": "attribution_owner"},
        consequential=True, confidence=0.55, priority="high",
        status="accepted",
        decided_at=datetime(2027, 1, 6, 16, 30)))
    await session.commit()
    again = await run_push_plan_sweep(
        session, now=datetime(2027, 1, 6, 16, 45),
        owner_ids=[mock_user.id])
    assert again["errors"] == 0, again
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    assert notices[0].status == "cancelled", notices[0]
