"""Integration-22 cross-walls: DE x CZ2/DD/AT/CA/BY/scoped.

DE (smoke c21 ignorer) lets a held-due count push stand alone --
undecided pile, due <=48h, no pending digest to append to, bounded
1/day in the digest slot -- and lets a non-held suggested S1 lead
named/hedged when a title+due-matched ``s1_metadata`` conclusion
stamp >= 0.70 proves the reading gate. Pinned against the walls it
touches, beyond DE's own tests: sensitive/weak held rows never
inflate the standalone count and a scoped grant sees neither count
nor title; the weekly cap and custom quiet hours (daytime and
night+quiet) bind the standalone exactly; a dismissed standalone
is never resurrected or doubled the same day; a standalone
converts in-slot to named+count when a named entry appears (no
second push); cap-full standalone preempts only a non-P1 digest,
net firing that day still cap-exact; a mismatched stamp (wrong
title or wrong due) confers neither confidence nor consequential,
so no lead; a strong matched stamp never names a held row
(quarantine beats stamp); repeated sweeps under silence ratify
nothing and charge no further asks. One semantic conflict found
and fixed here: the sweep ensures an acceptance card before the
ladder, and the card entry (confidence None) replaced DE's direct
entry, so the c21-shape row still never led in the real sweep
flow -- the card preview/mint now apply DE's reading quantity.
Synthetic only; ``now`` injected.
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
from app.services.escalation import (
    LEAD_KIND,
    NOTIFICATION_KIND,
    pending_escalations,
    schedule_provisional_leads,
    sweep_inbox_escalations,
)
from app.services.mcp_server import compile_context_brief

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 18, 0)  # naive UTC; owner-local Jan 6 10:00
DUE = date(2027, 1, 7)


async def _profile(session, user, *, quiet=None):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours=quiet or {}))
    await session.commit()


def _held_row(user, title, due=DUE, **data):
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


async def _notices(session, user, kind=None):
    rows = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == user.id))).scalars())
    return [r for r in rows if kind is None or r.kind == kind]


def _blob(notice):
    return json.dumps(
        {"t": notice.title, "b": notice.body, "p": notice.payload})


def _local(notice):
    return notice.scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_standalone_count_excludes_sensitive_weak_scoped(
        session, mock_user):
    """DE x CZ2/scoped + DL: undecided countable held rows count,
    sensitive included count-only (no title/category in the push);
    weak-reading held rows never inflate the push, and an
    areas-scoped grant sees neither the count nor any title."""
    await _profile(session, mock_user)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1"),
        _held_row(mock_user, "Therapy Tuesdays booking"),
        _held_row(mock_user, "Weak reading obligation",
                  interpretation_confidence=0.4),
    ])
    area = LifeArea(user_id=mock_user.id, slug="work", name="Work")
    session.add(area)
    await session.commit()

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["held_due"]["count"] == 2, result
    assert result["held_due"]["undecided_count"] == 2, result
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user, NOTIFICATION_KIND))[0]
    assert push.payload.get("standalone_held_due") is True
    assert not push.payload.get("items")
    for secret in ("Physics lab", "Therapy", "Weak reading", "health"):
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
        for secret in ("held item", "Physics lab", "Therapy",
                       "Weak reading"):
            assert secret not in blob, (mode_kwargs, secret, blob)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_standalone_weekly_cap_exact(session, mock_user):
    """DE x CA: daily cap 1 -> weekly ceiling 5; five proactive
    creations in the rolling week suppress the standalone with
    weekly_cap even though today itself is unspent."""
    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=1)
    session.add(_held_row(mock_user, "Submit Physics lab report 1"))
    for days_ago in range(1, 6):
        session.add(AgentAuditEvent(
            owner_user_id=mock_user.id, actor_type="proactive",
            action="proactive_created", target_type="notification",
            target_id=str(uuid.uuid4()),
            created_at=BASE - timedelta(days=days_ago)))
    await session.commit()

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["held_due"]["undecided_count"] == 1, result
    assert result["notification_id"] is None, result
    assert result["suppressed_reason"] == "weekly_cap", result
    assert await _notices(session, mock_user) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_standalone_daytime_quiet_hours(session, mock_user):
    """DE x BY: custom daytime quiet hours defer the standalone to
    quiet end, same local day, count-only."""
    await _profile(session, mock_user,
                   quiet={"start": "09:00", "end": "17:00"})
    session.add(_held_row(mock_user, "Submit Physics lab report 1"))
    await session.commit()

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user, NOTIFICATION_KIND))[0]
    fire = _local(push)
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 6), 17, 0), fire
    assert "Physics lab" not in _blob(push)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_standalone_night_plus_quiet_hours(session, mock_user):
    """DE x BY: a 23:00-local sweep with quiet 22:00-10:00 fires at
    quiet end 10:00 next local day -- quiet wins over the 08:00
    night-guard floor, never at night."""
    await _profile(session, mock_user,
                   quiet={"start": "22:00", "end": "10:00"})
    session.add(_held_row(mock_user, "Submit Physics lab report 1"))
    await session.commit()

    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 7, 7, 0))
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user, NOTIFICATION_KIND))[0]
    fire = _local(push)
    assert (fire.date(), fire.hour, fire.minute) == (
        date(2027, 1, 7), 10, 0), fire
    assert "Physics lab" not in _blob(push)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_standalone_dismissed_never_resurrected(session, mock_user):
    """DE x DD 1/day: dismissing today's standalone spends the slot;
    a re-sweep neither resurrects nor doubles it."""
    await _profile(session, mock_user)
    session.add(_held_row(mock_user, "Submit Physics lab report 1"))
    await session.commit()
    first = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert first["notification_id"] is not None, first
    push = (await _notices(session, mock_user, NOTIFICATION_KIND))[0]
    body_before = push.body
    push.status = "dismissed"
    session.add(push)
    await session.commit()

    again = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(hours=2))
    await session.commit()
    assert again["held_due"]["undecided_count"] == 1, again
    assert again["notification_id"] is None, again
    assert again["suppressed_reason"] == "held_due_no_digest", again
    notices = await _notices(session, mock_user)
    assert len(notices) == 1, notices
    await session.refresh(push)
    assert push.status == "dismissed" and push.body == body_before


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_standalone_converts_to_named_append_in_slot(
        session, mock_user):
    """DE x DD append: a named entry appearing after the standalone
    converts the same slot to named+count -- one push total, held
    title still absent, standalone flag gone."""
    await _profile(session, mock_user)
    session.add(_held_row(mock_user, "Submit Physics lab report 1"))
    await session.commit()
    first = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert first["notification_id"] is not None, first

    session.add(Commitment(
        owner_user_id=mock_user.id, title="Submit history essay",
        status="suggested",
        data={"due_date": DUE.isoformat(),
              "due_local_date": DUE.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "interpretation_confidence": 0.9}))
    await session.commit()
    second = await sweep_inbox_escalations(
        session, mock_user.id, now=BASE + timedelta(hours=1))
    await session.commit()
    assert second["notification_id"] == first["notification_id"], second
    notices = await _notices(session, mock_user, NOTIFICATION_KIND)
    assert len(notices) == 1, notices
    push = notices[0]
    assert "history essay" in _blob(push)
    assert "1 held item due tomorrow" in (push.body or ""), push.body
    assert "Physics lab" not in _blob(push)
    assert push.payload.get("standalone_held_due") is not True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_standalone_preempts_only_non_p1_cap_exact(
        session, mock_user):
    """DE x CA priority: with the daily cap spent by a pending
    non-P1 memory digest, the held standalone takes the slot by
    preemption -- net pushes firing today stay at the cap."""
    await _profile(session, mock_user)
    await set_attention_settings(
        session, mock_user.id, level="digest", proactive_daily_cap=1)
    low = Notification(
        owner_user_id=mock_user.id, kind="memory_digest",
        title="Low digest", status="pending", scheduled_for=BASE,
        payload={"items": [{"priority": "P3", "title": "Low item"}]})
    session.add(low)
    await session.flush()
    session.add(AgentAuditEvent(
        owner_user_id=mock_user.id, actor_type="proactive",
        action="proactive_created", target_type="notification",
        target_id=str(low.id), created_at=BASE))
    session.add(_held_row(mock_user, "Submit Physics lab report 1"))
    await session.commit()

    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None, result
    await session.refresh(low)
    assert low.status == "cancelled", low.status
    assert (low.payload or {}).get("suppressed_reason") == (
        "preempted_by_p1"), low.payload
    pending = [n for n in await _notices(session, mock_user)
               if n.status == "pending"]
    assert len(pending) == 1, pending
    assert pending[0].kind == NOTIFICATION_KIND
    assert "Physics lab" not in _blob(pending[0])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_mismatched_stamp_never_leads(session, mock_user):
    """DE x AT precision: a stamp for another title, or the same
    title at another due date, confers neither confidence nor
    consequential -- digest hedged at most, never a lead."""
    await _profile(session, mock_user)
    stamp = {"tier": "A", "push": True, "consequential": True,
             "confidence": 0.95, "due_at": None, "stakes_hash": None,
             "source": "confirmed_source_creation",
             "eligible_named_s1": True}
    session.add_all([
        Commitment(
            owner_user_id=mock_user.id, title="Send Acme logo pack 1",
            status="suggested", confidence=None,
            data={"due_date": DUE.isoformat(),
                  "due_local_date": DUE.isoformat(),
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "s1_metadata": {**stamp,
                                  "title": "Send Acme logo pack 2",
                                  "due_date": DUE.isoformat()}}),
        Commitment(
            owner_user_id=mock_user.id,
            title="Invoice client retainer 1",
            status="suggested", confidence=None,
            data={"due_date": DUE.isoformat(),
                  "due_local_date": DUE.isoformat(),
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "s1_metadata": {**stamp,
                                  "title": "Invoice client retainer 1",
                                  "due_date": "2027-01-12"}}),
    ])
    await session.commit()

    entries = await pending_escalations(session, mock_user.id, now=BASE)
    assert {e["title"] for e in entries} == {
        "Send Acme logo pack 1", "Invoice client retainer 1"}, entries
    assert all(e["confidence"] is None for e in entries), entries
    assert all(e["consequential"] is False for e in entries), entries
    assert await schedule_provisional_leads(
        session, mock_user.id, now=BASE) == []
    await session.commit()
    assert await _notices(session, mock_user, LEAD_KIND) == []

    # Through the real sweep (acceptance cards ensured first): the
    # mismatched stamp still confers nothing -- hedged digest at
    # most, no lead, cards minted non-consequential/unknown.
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["leads"] == [], result
    assert await _notices(session, mock_user, LEAD_KIND) == []
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "commitment_acceptance"))).scalars())
    # Minted unknown/non-consequential; the only consequential a
    # card may show afterwards is the sweep's own priority flip,
    # payload-stamped escalation_consequential (preview override
    # keeps it out of lead eligibility, asserted above).
    assert cards and all(
        card.confidence is None
        and (not card.consequential
             or (card.payload or {}).get("escalation_consequential"))
        for card in cards), cards


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_strong_stamp_never_names_held_row(session, mock_user):
    """DE x CZ2 quarantine: even a tier-A eligible matched stamp
    never names a held row -- no entry, no lead, count-only push."""
    await _profile(session, mock_user)
    session.add(_held_row(
        mock_user, "Submit Physics lab report 1",
        s1_metadata={
            "tier": "A", "push": True, "consequential": True,
            "confidence": 0.95,
            "title": "Submit Physics lab report 1",
            "due_date": DUE.isoformat(), "due_at": None,
            "stakes_hash": None,
            "source": "confirmed_source_creation",
            "eligible_named_s1": True}))
    await session.commit()

    assert await pending_escalations(
        session, mock_user.id, now=BASE) == []
    assert await schedule_provisional_leads(
        session, mock_user.id, now=BASE) == []
    result = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert result["notification_id"] is not None, result
    push = (await _notices(session, mock_user, NOTIFICATION_KIND))[0]
    assert push.payload.get("standalone_held_due") is True
    assert "Physics lab" not in _blob(push)
    assert await _notices(session, mock_user, LEAD_KIND) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_de_silence_ratifies_nothing_charges_nothing_further(
        session, mock_user):
    """DE silence: held standalone + non-held lead in one sweep,
    repeated same/next day -- rows stay suggested (held still
    attribution-pending), no further ask charges after the first
    sweep's card ensures, pushes stay bounded."""
    await _profile(session, mock_user)
    lead_due = date(2027, 1, 11)
    session.add_all([
        _held_row(mock_user, "Submit Physics lab report 1"),
        Commitment(
            owner_user_id=mock_user.id,
            title="Invoice client retainer payment 1",
            status="suggested", confidence=None,
            data={"due_date": lead_due.isoformat(),
                  "due_local_date": lead_due.isoformat(),
                  "deadline_timezone": ZONE, "date_status": "resolved",
                  "s1_metadata": {
                      "tier": None, "push": None, "consequential": True,
                      "confidence": 0.7802,
                      "title": "Invoice client retainer payment 1",
                      "due_date": lead_due.isoformat(), "due_at": None,
                      "stakes_hash": None,
                      "source": "confirmed_source_creation",
                      "eligible_named_s1": False}}),
    ])
    await session.commit()

    first = await sweep_inbox_escalations(session, mock_user.id, now=BASE)
    await session.commit()
    assert first["notification_id"] is not None, first
    assert len(first["leads"]) == 1, first
    ledger_after_first = len(list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id))).scalars()))

    for offset in (timedelta(hours=3), timedelta(days=1)):
        result = await sweep_inbox_escalations(
            session, mock_user.id, now=BASE + offset)
        await session.commit()
        assert result["notification_id"] is not None, result

    ledger_final = len(list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id))).scalars()))
    assert ledger_final == ledger_after_first, (
        ledger_after_first, ledger_final)
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert len(rows) == 2
    assert all(row.status == "suggested" for row in rows), rows
    held = [r for r in rows if "Physics" in r.title][0]
    assert (held.data or {}).get("attribution_pending") is True
    assert (held.data or {}).get("quarantined") is True
    # Bounded: 2 standalone days + 1 lead, nothing else.
    notices = await _notices(session, mock_user)
    assert len(notices) == 3, [(n.kind, n.title) for n in notices]
    for notice in notices:
        assert "Physics lab" not in _blob(notice)
