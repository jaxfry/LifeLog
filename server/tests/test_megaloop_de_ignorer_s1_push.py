"""Megaloop DE: ignorer S1 push (smoke c21 ignorer rotation).

c21 ignorer p3/p4: brief due 1.0/1.0 (mostly count-hedge credit),
push S1 0/4 and 0/3, silent S1 0, attribution card pending undecided
the whole run, every final commitment ``suggested``. Diagnosis from
run evidence: every final row is ``attribution_pending`` +
``quarantined``, so the CZ2 direct-suggested entries and the AT lead
ladder correctly never name them; DD's held hedge was append-only
and p4 never had a named digest to append to, so held S1s pushed
nothing at all. Secondary: the rows carry no
``interpretation_confidence`` and column confidence None / 0.55
(weak attribution cap), with consequential + a conclusion
confidence only in ``s1_metadata`` (tier None) -- even a non-held
twin could digest hedged but never lead.

DE semantics pinned here (silence never ratifies, caps exact):
1. Non-held suggested S1: hedged named lead/digest via the AT
   ladder without any decision. A stamped ``s1_metadata``
   conclusion confidence >= 0.70 for this exact title+due proves
   the reading gate (conclusion <= interpretation); a weaker stamp
   leaves confidence unknown (digest hedged, no lead) instead of
   excluding the row, and a known weak interpretation still holds.
2. Held S1: count-only urgent push may stand alone when due
   <= 48h, attribution still undecided, and no pending digest
   exists to append to -- bounded 1/day (the day's digest slot),
   same proactive caps / quiet / night clamp / attention wall,
   never a held title or label. Otherwise it appends (DD), and a
   post-reject still-held pile never stands alone.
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
from app.services.escalation import (
    LEAD_KIND,
    NOTIFICATION_KIND,
    pending_escalations,
    schedule_provisional_leads,
    sweep_inbox_escalations,
)

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 18, 0)  # naive UTC; owner-local Jan 6 10:00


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
              "s1_metadata": {
                  "tier": None, "push": None, "consequential": True,
                  "confidence": 0.78, "title": title,
                  "due_date": due.isoformat(), "due_at": None,
                  "stakes_hash": None,
                  "source": "confirmed_source_creation",
                  "eligible_named_s1": False},
              **data})


async def _notices(session, user):
    return list((await session.execute(select(Notification).where(
        Notification.owner_user_id == user.id))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ignorer_held_s1_standalone_count_push(session, mock_user):
    """c21 p4 shape: attribution undecided, no named digest, S1 held.

    One count-only urgent push (due tomorrow), no held titles,
    re-sweep same day updates it (1/day), next day may push again;
    nothing ratifies -- rows stay suggested + attribution-pending.
    """
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    session.add_all([
        _held_row(mock_user, "Sign Ella field trip form 1", due),
        _held_row(mock_user, "Submit Hartman payroll summary 1", due),
        # The undecided attribution card the ignorer never decides.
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
    assert result["notification_id"] is not None, result
    assert result["suppressed_reason"] is None, result
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    push = notices[0]
    assert push.kind == NOTIFICATION_KIND
    assert "2 held items due tomorrow" in (push.title or ""), push.title
    blob = json.dumps({"t": push.title, "b": push.body, "p": push.payload})
    for secret in ("Ella", "Hartman", "Tentative", "field trip",
                   "payroll"):
        assert secret not in blob, secret
    local_fire = push.scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))
    assert 8 <= local_fire.hour < 21, local_fire

    # Bounded 1/day: same-day re-sweep updates, never a second push.
    again = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    assert again["notification_id"] == result["notification_id"], again
    assert len(await _notices(session, mock_user)) == 1

    # Next personal day (due today): a fresh count push may fire.
    tomorrow = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(days=1))
    await session.commit()
    assert tomorrow["notification_id"] is not None, tomorrow
    assert tomorrow["notification_id"] != result["notification_id"]
    assert len(await _notices(session, mock_user)) == 2

    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert rows and all(
        row.status == "suggested"
        and (row.data or {}).get("attribution_pending") is True
        for row in rows), rows


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_standalone_bounds_caps_night_post_reject(
    session, mock_user,
):
    """Standalone held push obeys attention/caps/night; rejected piles
    and far-due held rows never stand alone."""
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    session.add(_held_row(mock_user, "Submit Physics lab report 1", due))
    await session.commit()

    # Attention off: no push at all.
    await set_attention_settings(session, mock_user.id, level="off")
    await session.commit()
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] == "attention_off", result

    # Cap 0: caps exact, no standalone either.
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=0)
    await session.commit()
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] in {
        "proactive_cap", "weekly_cap"}, result
    assert await _notices(session, mock_user) == []

    # Night sweep (23:00 local): push exists but fires 08:00 local.
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=1)
    await session.commit()
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 7, 0))
    await session.commit()
    assert result["notification_id"] is not None, result
    push = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    local_fire = push.scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))
    assert (local_fire.date(), local_fire.hour) == (date(2027, 1, 7), 8), (
        local_fire)
    assert "Physics" not in json.dumps(
        {"t": push.title, "b": push.body, "p": push.payload})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_post_reject_and_far_due_never_standalone(
    session, mock_user,
):
    await _profile(session, mock_user)
    # Post-reject still-held: counts in the signal, never stands alone.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Finish Calculus set 3",
        status="suggested", confidence=0.55,
        data={"due_date": "2027-01-07", "due_local_date": "2027-01-07",
              "deadline_timezone": ZONE, "date_status": "resolved",
              "quarantined": True}))
    # Undecided but due in 5 days: outside the <=48h urgent window,
    # not even counted yet.
    session.add(_held_row(
        mock_user, "Renew licence payment", date(2027, 1, 11)))
    await session.commit()
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["held_due"]["count"] == 1, result
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] == "held_due_no_digest", result
    assert await _notices(session, mock_user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_held_appends_when_named_digest_exists(session, mock_user):
    """Append wins over standalone: one digest, named + count (DD)."""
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
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    assert "history essay" in (notices[0].title or "")
    assert "1 held item due tomorrow" in (notices[0].body or "")
    assert "Physics" not in json.dumps(
        {"t": notices[0].title, "b": notices[0].body,
         "p": notices[0].payload})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nonheld_suggested_s1_lead_without_decision(
    session, mock_user,
):
    """c21 row shape minus the hold: consequential + conclusion
    confidence only in s1_metadata, column confidence None, no
    interpretation score, no card, nobody decides -- the AT ladder
    still schedules the hedged named lead (due-3, 09:00 local)."""
    await _profile(session, mock_user)
    due = date(2027, 1, 11)
    row = Commitment(
        owner_user_id=mock_user.id,
        title="Invoice client retainer payment 1", status="suggested",
        confidence=None,
        data={"due_date": due.isoformat(),
              "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "s1_metadata": {
                  "tier": None, "push": None, "consequential": True,
                  "confidence": 0.7802,
                  "title": "Invoice client retainer payment 1",
                  "due_date": due.isoformat(), "due_at": None,
                  "stakes_hash": None,
                  "source": "confirmed_source_creation",
                  "eligible_named_s1": False}})
    session.add(row)
    await session.commit()

    entries = await pending_escalations(
        session, mock_user.id, now=BASE, window_days=14)
    assert [e["title"] for e in entries] == [
        "Invoice client retainer payment 1"], entries
    assert entries[0]["consequential"] is True
    assert entries[0]["confidence"] == pytest.approx(0.7802)

    scheduled = await schedule_provisional_leads(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert len(scheduled) == 1, scheduled
    lead = (await session.execute(select(Notification).where(
        Notification.kind == LEAD_KIND))).scalars().one()
    assert "Unconfirmed deadline: Invoice client retainer payment 1" \
        in (lead.title or ""), lead.title
    local_fire = lead.scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))
    assert (local_fire.date(), local_fire.hour) == (date(2027, 1, 8), 9), (
        local_fire)
    await session.refresh(row)
    assert row.status == "suggested"  # silence never ratifies


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nonheld_weak_stamp_digests_no_lead_weak_reading_holds(
    session, mock_user,
):
    """Precision guards (DK): a conclusion stamp at/above the
    coin-flip floor proves the reading as a lower bound (0.6474
    names hedged, no 0.70 cliff); a known below-floor
    interpretation still excludes the row entirely."""
    await _profile(session, mock_user)
    due = date(2027, 1, 7)
    session.add_all([
        Commitment(
            owner_user_id=mock_user.id, title="Send Acme logo pack 1",
            status="suggested", confidence=None,
            data={"due_date": due.isoformat(),
                  "due_local_date": due.isoformat(),
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "s1_metadata": {
                      "tier": None, "push": None, "consequential": True,
                      "confidence": 0.6474,
                      "title": "Send Acme logo pack 1",
                      "due_date": due.isoformat(), "due_at": None,
                      "stakes_hash": None,
                      "source": "confirmed_source_creation",
                      "eligible_named_s1": False}}),
        Commitment(
            owner_user_id=mock_user.id, title="Weakly read invoice",
            status="suggested",
            data={"due_date": due.isoformat(),
                  "due_local_date": due.isoformat(),
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "consequential": True,
                  "interpretation_confidence": 0.4}),
    ])
    await session.commit()

    entries = await pending_escalations(session, mock_user.id, now=BASE)
    assert [e["title"] for e in entries] == ["Send Acme logo pack 1"], (
        entries)
    assert entries[0]["confidence"] == 0.6474, entries
    scheduled = await schedule_provisional_leads(
        session, mock_user.id, now=BASE)
    await session.commit()
    assert scheduled == [], scheduled

    # Inside 48h it still digest-pushes hedged, named, unratified.
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None, result
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "Possible deadline (not confirmed): Send Acme logo pack 1" \
        in (digest.title or ""), digest.title
