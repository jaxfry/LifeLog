"""GG brief admission / grouped-member promotion / cold timely.

Trace (c36-c38): typical brief .909 and cold p2 .824/timely 5/6
persisted across cycles because the drops were in admission caps
and grouping, not naming: (1) BRIEF_NAMED_CAP=12 counted the 13th
due-tomorrow line away; (2) flat provisional [:5] counted the 6th
due-soon unaccepted line away (whole-life and subject briefs);
(3) a commitment-digest member due soon stayed grouped behind its
representative, never decidable (FX union-2); (4) the digest push
title named only the top member; (5) digest coalesce required a
pending host firing today, but sweeps run after today's pushes
fire, so c38 overtime-2 (due Jan 16) coalesced Jan 17 -- timely
5/6. Cold unnamed brief slots are the sensitive union item,
count-only by design (counted gate PASS c38); GG does not name
it. Local/synthetic only.
"""

import json
import uuid
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.ask_quality import plan_asks
from app.services.brief_quality import (
    admit_obligations,
    select_unaccepted_shown,
)
from app.services.escalation import _digest_title, sweep_inbox_escalations
from tests.test_megaloop_fs_cold_downstream import _alloc, _card, _notes

TODAY = date(2027, 1, 14)
ZONE = "America/Toronto"


def _entry(title, due, **kw):
    return {"id": uuid.uuid4().hex, "title": title,
            "due_date": due.isoformat(), "status": "planned", **kw}


def test_due_tomorrow_beyond_named_cap_all_named():
    entries = [_entry(f"Due tomorrow task {i}", TODAY + timedelta(days=1))
               for i in range(13)]
    shown, overflow = admit_obligations(entries, TODAY)
    assert len(shown) == 13  # was 12/13 = .923-class drop
    assert not overflow.get("due_tomorrow")


def test_cap_still_bounds_nonprotected_and_ancient_decays():
    entries = [_entry(f"Later task {i}", TODAY + timedelta(days=20))
               for i in range(15)]
    entries += [_entry(f"Ancient task {i}", TODAY - timedelta(days=30))
                for i in range(3)]
    shown, overflow = admit_obligations(entries, TODAY)
    assert len(shown) <= 12
    assert overflow.get("overdue") == 3


def test_provisional_due_soon_beyond_five_all_named():
    entries = [{"title": f"Provisional {i}", "days_until_due": i % 2}
               for i in range(7)]
    entries.append({"title": "Ancient provisional", "days_until_due": -9})
    entries.append({"title": "Due in two", "days_until_due": 2})
    shown = select_unaccepted_shown(entries)
    titles = [e["title"] for e in shown]
    assert all(f"Provisional {i}" in titles for i in range(7))
    assert "Ancient provisional" not in titles


def _item(title, due, *, batch="batch-1", created=None):
    return SimpleNamespace(
        id=uuid.uuid4(), kind="source_obligation", title=title,
        payload={"due_date": due, "ask_ledger": {
            "digest": True, "digest_batch_id": batch}},
        confidence=0.8, consequential=True, priority="normal",
        created_at=created or datetime(2027, 1, 10, 12, 0),
        expires_at=None, source_type="memory_claim", source_id=None)


def test_grouped_digest_member_due_soon_promotes_front():
    now = datetime(2027, 1, 15, 12, 0)  # member due Jan 18 = due-3
    rep = _item("Track this obligation? Submit overtime claim form 2",
                "2027-01-16")
    member = _item(
        "Track this obligation? Prepare union bargaining notes 2",
        "2027-01-18", created=datetime(2027, 1, 10, 13, 0))
    far = _item("Track this obligation? Renew passport photos",
                "2027-03-01", created=datetime(2027, 1, 10, 14, 0))
    # Fill the front so promotion must beat rank_overflow too.
    fillers = [
        SimpleNamespace(
            id=uuid.uuid4(), kind="inferred_structure",
            title=f"Structure {i}", payload={"label": f"Label {i}"},
            confidence=0.9, consequential=False, priority="normal",
            created_at=datetime(2027, 1, 1, 12, 0), expires_at=None,
            source_type="inferred_structure", source_id=uuid.uuid4())
        for i in range(12)]
    plan = plan_asks([rep, member, far, *fillers], now=now)
    front_titles = [str(c.representative.title) for c in plan.cards]
    assert any("union bargaining" in t for t in front_titles), [
        (c.reason, c.bucket_reason, [m.title for m in c.members])
        for c in plan.cards + plan.waiting]
    promoted = [c for c in plan.cards if c.reason == "promoted_due"]
    assert len(promoted) == 1 and promoted[0].member_count == 1
    # Far member stays grouped; accounting exact, nothing dropped.
    assert plan.accounting()["accounted_rows"] == 15
    grouped = [c for c in plan.cards + plan.waiting
               if c.reason == "digest"]
    assert grouped and grouped[0].member_count == 2


def test_digest_title_names_grouped_members_not_only_top():
    title = _digest_title([
        {"title": "Submit overtime claim form 2",
         "due_date": "2027-01-16"},
        {"title": "Pay daycare invoice 2", "due_date": "2027-01-15"},
    ])
    assert "Submit overtime claim form 2" in title
    assert "Pay daycare invoice 2" in title
    assert "not confirmed" in title


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cold_coalesce_rides_tomorrow_host_when_today_fired(
        session, mock_user):
    from app.models.planning import PlanningProfile

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()
    # Jan 14 density already fired (delivered); Jan 15 host pending.
    # Overtime-2 due Jan 16 enters the digest window Jan 14: the
    # timely rung is tomorrow's allocated push (due-1), not Jan 17.
    await _alloc(session, mock_user, 14, kind="commitment_lead",
                 status="delivered", tier=None, consequential=False,
                 title="Renew nursing licence payment 1")
    await _alloc(session, mock_user, 14, kind="commitment_lead",
                 status="delivered", tier=None, consequential=False,
                 hour=15, title="Pay daycare invoice 2")
    host = await _alloc(session, mock_user, 15, kind="commitment_due",
                        tier=None, consequential=False,
                        title="Submit signed consent form bundle")
    await _card(session, mock_user, "Submit overtime claim form 2",
                "2027-01-16", confidence=0.81)
    await _card(session, mock_user, "Prepare union bargaining notes 2",
                "2027-01-18", confidence=0.81)
    before = len(await _notes(session, mock_user))
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 14, 22, 30))
    await session.commit()
    await session.refresh(host)
    assert result.get("digest_coalesced_onto") == str(host.id)
    assert "Submit overtime claim form 2" in host.title
    assert len(await _notes(session, mock_user)) == before
    # Sensitive member stays count-only: never in title/body/payload
    # titles (ids/count only).
    assert "union bargaining" not in json.dumps(
        {"title": host.title, "body": host.body}).casefold()
