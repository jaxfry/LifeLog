"""Megaloop AT (cycle 11): ignorer provisional S1 lead protection.

CLOSENESS: ignorer nurse S1 silent 7, pushes 0, committed recall 0.
AB's digest fired only inside 48h, only on a sweep, and its title
named nobody. AT adds a named, explicitly unconfirmed lead alert
(due-3d, quiet/night clamped, push-budget allocated on firing day,
cancelled on decision, decayed after due) ahead of the digest rung.

Synthetic data only; ``now`` injected. Silence never ratifies.
"""

import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.escalation import (
    LEAD_KIND,
    prune_escalation_digests,
    schedule_provisional_leads,
    sweep_inbox_escalations,
)

ZONE = "America/Vancouver"
NOW = datetime(2027, 1, 4, 15, 0)  # naive UTC; owner-local Jan 4 07:00


async def _profile(session, user, *, quiet=None):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours=quiet or {}))
    await session.commit()


async def _seed(session, user, *, title, due, confidence=0.95,
                consequential=True):
    capture = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 1, 18, 0), timezone=ZONE,
        text_content=f"{title} due {due.isoformat()}",
    )
    session.add(capture)
    await session.flush()
    quote = f"{title} due {due.strftime('%B')} {due.day}, {due.year}."
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=confidence,
        interpretation_confidence=confidence,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": "2027-01-01T18:00:00", "timezone": ZONE,
            "capture_id": str(capture.id),
            "proposed_action": {
                "title": title, "intent": "obligation",
                "operation": "track",
                "due_expression": f"due {due.strftime('%B')} {due.day}",
                "deadline_quote": quote,
            },
        },
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        capture_id=capture.id, title=f"Track this obligation? {title}",
        summary=quote, payload={"claim_id": str(claim.id)},
        consequential=consequential, confidence=confidence,
    )
    session.add(item)
    await session.commit()
    return item


async def _leads(session):
    return list((await session.execute(select(Notification).where(
        Notification.kind == LEAD_KIND))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ignorer_gets_named_unconfirmed_lead_then_digest(
    session, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    item = await _seed(
        session, mock_user, title="Renew nursing licence payment",
        due=date(2027, 1, 10))
    asks_before = len(list((await session.execute(
        select(AskLedgerEntry))).scalars()))

    scheduled = await schedule_provisional_leads(
        session, mock_user.id, now=NOW)
    await session.commit()
    assert len(scheduled) == 1
    leads = await _leads(session)
    assert len(leads) == 1
    lead = leads[0]
    # Named + hedged in the title itself; explicit unconfirmed framing.
    assert lead.title == (
        "Unconfirmed deadline: Renew nursing licence payment "
        "due 2027-01-10")
    assert "Not confirmed" in (lead.body or "")
    assert "Silence will not confirm it" in (lead.body or "")
    assert lead.payload["provisional"] is True
    assert lead.payload["items"][0]["why_now"]["gate"]["verified"] is False
    # Fires 09:00 owner-local three days before due, never at night.
    fire_local = lead.scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))
    assert (fire_local.date(), fire_local.hour) == (date(2027, 1, 7), 9)
    # Idempotent: re-scheduling mints no second push.
    assert await schedule_provisional_leads(
        session, mock_user.id, now=NOW) == []
    # Ask budget not burned; nothing ratified/materialized.
    assert len(list((await session.execute(
        select(AskLedgerEntry))).scalars())) == asks_before
    await session.refresh(item)
    assert item.status == "pending"
    assert list((await session.execute(select(Commitment))).scalars()) == []

    # Ladder rung 2: inside 48h the digest fires and names the item.
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 9, 15, 0))
    await session.commit()
    assert result["notification_id"] is not None
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "Renew nursing licence payment" in (digest.title or "")
    assert digest.title.startswith("Possible deadline (not confirmed):")
    await session.refresh(item)
    assert item.status == "pending"  # still silence != consent


@pytest.mark.asyncio
@pytest.mark.integration
async def test_typical_user_decision_cancels_lead_before_it_fires(
    session, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    item = await _seed(
        session, mock_user, title="Pay daycare invoice",
        due=date(2027, 1, 10))
    await schedule_provisional_leads(session, mock_user.id, now=NOW)
    await session.commit()
    assert len(await _leads(session)) == 1
    # Triage (either verdict) cancels the pending lead immediately.
    await prune_escalation_digests(
        session, mock_user.id, remove_review_item_ids={str(item.id)})
    await session.commit()
    leads = await _leads(session)
    assert leads[0].status == "cancelled"
    # A dismissed lead is never resurrected by later sweeps.
    leads[0].status = "dismissed"
    session.add(leads[0])
    await session.commit()
    assert await schedule_provisional_leads(
        session, mock_user.id, now=NOW) == []
    assert len(await _leads(session)) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_lead_gates_low_confidence_and_nonconsequential(
    session, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    # DK: a measured weak reading (< coin-flip) holds; 0.65 would
    # now lead hedged -- the replicated 0.70 cliff is gone.
    await _seed(session, mock_user, title="Maybe submit form",
                due=date(2027, 1, 10), confidence=0.4)
    await _seed(session, mock_user, title="Water the plants",
                due=date(2027, 1, 10), consequential=False)
    await _seed(session, mock_user, title="Therapy appointment",
                due=date(2027, 1, 10))
    assert await schedule_provisional_leads(
        session, mock_user.id, now=NOW) == []
    assert await _leads(session) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_push_budget_shared_across_firing_days(
    session, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    # Six high-stakes items due the same day: default cap is 1 push/day,
    # 5/week. Rungs shift earlier, but no firing day exceeds the cap
    # and the week never exceeds five provisional pushes.
    for index in range(6):
        await _seed(session, mock_user, title=f"Pay invoice {index}",
                    due=date(2027, 1, 12))
    await schedule_provisional_leads(session, mock_user.id, now=NOW)
    await session.commit()
    leads = [lead for lead in await _leads(session)
             if lead.status == "pending"]
    assert 1 <= len(leads) <= 5
    fire_days = [
        lead.scheduled_for.replace(tzinfo=ZoneInfo("UTC"))
        .astimezone(ZoneInfo(ZONE)).date()
        for lead in leads
    ]
    assert len(fire_days) == len(set(fire_days))  # <=1/day at cap 1
    assert all(day < date(2027, 1, 12) for day in fire_days)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_late_surfacing_compresses_to_digest_and_decay_stops_leads(
    session, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    await _seed(session, mock_user, title="Submit overtime claim form",
                due=date(2027, 1, 5))
    # Surfaced at 23:30 owner-local the night before due: no lead
    # (inside the digest window; an unconfirmed item never earns a
    # night push), the digest rung names it instead.
    night = datetime(2027, 1, 5, 7, 30)  # Jan 4 23:30 Vancouver
    assert await schedule_provisional_leads(
        session, mock_user.id, now=night) == []
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=night)
    await session.commit()
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "Submit overtime claim form" in (digest.title or "")

    # Decay: an item already >1d overdue gets no lead push (digest /
    # brief rungs carry overdue, then counted-not-named after 7d).
    await _seed(session, mock_user, title="Pay old invoice",
                due=date(2027, 1, 1))
    assert await schedule_provisional_leads(
        session, mock_user.id, now=NOW + timedelta(days=3)) == []
    titles = [lead.title for lead in await _leads(session)]
    assert not any("old invoice" in (t or "") for t in titles)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_quiet_hours_clamp_lead(session, mock_user: User) -> None:
    await _profile(session, mock_user,
                   quiet={"start": "22:00", "end": "10:00"})
    await _seed(session, mock_user, title="File tax instalment",
                due=date(2027, 1, 10))
    await schedule_provisional_leads(session, mock_user.id, now=NOW)
    await session.commit()
    fire_local = (await _leads(session))[0].scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))
    assert fire_local.hour >= 10
