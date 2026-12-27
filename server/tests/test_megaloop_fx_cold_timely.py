"""FX cold timely + counted gate (c35 panel, base d69464b).

c35 cold p2: push named 6/6 but timely 4/6 -- daycare-1 (due
Jan 8) and overtime-1 (due Jan 9) lost their Jan 7/8 lead pushes,
due-day only. FS displacement victim rule treated an unstamped
cold ratified lead (tier null, consequential false -- no model
stamp in the never-ratified lane) as "lower-warranted", so a
consequential provisional digest displaced the S1 timely rung
itself. Unstamped is not proven-low.

FX: displacement victims must be proven lower-warranted (stamped
tier C/none). A named consequential digest that is daily-full
with no proven-low victim coalesces onto an already-allocated
pending push firing today (one interruption, both named in the
title, marker + strip on decide) instead of eating a timely
lead or starving. Privacy/cap-0 walls unchanged; sensitive
entries stay count-only and never ride the named coalesce.
Local/synthetic only.
"""

import json
import uuid
from datetime import date, datetime, time

import pytest
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.files import Notification
from app.models.planning import PlanningProfile
from app.services.escalation import sweep_inbox_escalations
from app.services.stakes_gate import ExistingPush, PushCandidate, plan_pushes
from tests.test_megaloop_fs_cold_downstream import _alloc, _card, _notes

ZONE = "America/Toronto"


async def _profile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()


def test_plan_unstamped_lead_is_not_a_displacement_victim():
    fire_day = date(2027, 1, 7)
    # Cold shape: ratified S1 lead, never model-stamped.
    existing = [ExistingPush(
        "daycare-lead", "lead", fire_day, candidate_id="daycare",
        tier=None, consequential=False)]
    plan = plan_pushes(
        [PushCandidate(
            "digest:o", "Submit overtime claim form 1",
            date(2027, 1, 9), tier=None, kind="digest",
            fire_date=fire_day, consequential=True,
            confidence=0.67, member_ids=("overtime",))],
        wake=time(7, 0), daily_cap=1, weekly_cap=5,
        existing_pushes=existing)
    # No displacement of the unstamped timely lead; the digest
    # coalesces onto it instead (allocated unchanged).
    assert plan.displaced == []
    assert len(plan.plans) == 1
    assert plan.plans[0].get("coalesced") is True
    assert plan.allocated == {fire_day: 1}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cold_digest_coalesces_keeps_timely_lead(session, mock_user):
    await _profile(session, mock_user)
    # Jan 7: daycare-1 lead (due Jan 8) is the day's one allocated
    # push, unstamped cold shape. Overtime-1 card due Jan 9 enters
    # the 48h digest window; union-1 sensitive due Jan 9 count-only.
    lead = await _alloc(
        session, mock_user, 7, kind="commitment_lead", tier=None,
        consequential=False, title="Pay daycare invoice 1",
        body="Pay daycare invoice 1 by 2027-01-08.")
    await _card(session, mock_user, "Submit overtime claim form 1",
                "2027-01-09", confidence=0.81)
    await _card(session, mock_user, "Prepare union bargaining notes 1",
                "2027-01-09", confidence=0.81)
    before = len(await _notes(session, mock_user))
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 17, 30))
    await session.commit()
    await session.refresh(lead)
    # Timely lead survives; no new interruption minted.
    assert lead.status == "pending"
    assert len(await _notes(session, mock_user)) == before
    # Digest coalesced onto the lead: both named, sensitive absent.
    assert result.get("digest_coalesced_onto") == str(lead.id)
    assert "Pay daycare invoice 1" in lead.title
    assert "Submit overtime claim form 1" in lead.title
    assert "union bargaining" not in json.dumps(
        {"title": lead.title, "body": lead.body,
         "payload": lead.payload}).casefold()
    # Re-sweep idempotent: title line exactly once.
    await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 18, 30))
    await session.commit()
    await session.refresh(lead)
    assert lead.title.count("Submit overtime claim form 1") == 1
    assert lead.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cold_jan14_digest_coalesces_overtime_timely(
        session, mock_user):
    await _profile(session, mock_user)
    # Jan 14 cold density: renew + daycare-2 timely leads (due
    # Jan 15, unstamped) already allocate the day; overtime-2
    # card due Jan 16 enters digest window. Coalesce names it
    # timely (due-2) without displacing either lead.
    renew = await _alloc(
        session, mock_user, 14, kind="commitment_lead", tier=None,
        consequential=False, title="Renew nursing licence payment 1")
    daycare = await _alloc(
        session, mock_user, 14, kind="commitment_lead", tier=None,
        consequential=False, title="Pay daycare invoice 2", hour=15)
    await _card(session, mock_user, "Submit overtime claim form 2",
                "2027-01-16", confidence=0.6723)
    before = len(await _notes(session, mock_user))
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 14, 22, 30))
    await session.commit()
    assert result.get("digest_coalesced_onto") in {
        str(renew.id), str(daycare.id)}
    assert len(await _notes(session, mock_user)) == before
    for row in (renew, daycare):
        await session.refresh(row)
        assert row.status == "pending"
    host = renew if result["digest_coalesced_onto"] == str(renew.id) \
        else daycare
    assert "Submit overtime claim form 2" in host.title


@pytest.mark.asyncio
@pytest.mark.integration
async def test_digest_coalesce_cap_zero_strips(session, mock_user):
    from app.services.attention import set_attention_settings

    await _profile(session, mock_user)
    lead = await _alloc(
        session, mock_user, 7, kind="commitment_lead", tier=None,
        consequential=False, title="Pay daycare invoice 1")
    await _card(session, mock_user, "Submit overtime claim form 1",
                "2027-01-09", confidence=0.81)
    await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 17, 30))
    await session.commit()
    await session.refresh(lead)
    assert "Submit overtime claim form 1" in lead.title
    await set_attention_settings(
        session, mock_user.id,
        level="interrupt_for_consequences", proactive_daily_cap=0)
    await session.commit()
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 18, 30))
    await session.commit()
    await session.refresh(lead)
    assert result["notification_id"] is None
    assert not result.get("digest_coalesced_onto")
    assert lead.title == "Pay daycare invoice 1"
    assert "digest_coalesce" not in (lead.payload or {})
