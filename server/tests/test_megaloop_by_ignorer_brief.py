"""Megaloop BY (cycle 15): ignorer / student-brief regressions from c7.

c7 evidence (RESULTS-c7.md finding 1 + 5):
- Ignorer nurse silent S1 = 2, freelancer = 1: every silent item was
  cleanly read (interpretation 0.78-0.80) but its *conclusion*
  confidence (interpretation x 0.83 third-party authority = 0.647-
  0.664) fell under the 0.70 provisional gate, so no lead, no digest,
  no brief naming. The gate now reads interpretation confidence --
  hedged naming already prices in authority -- threshold unchanged.
- One ignorer night push: the digest rung scheduled for the sweep
  moment with no quiet-hours/night guard (the lead rung had both).
- Stale completed mentions up (39/35 ignorer, 33 typical student):
  tracked work with a pending closure card ("Done? Stop tracking?")
  was named daily until the owner verdict. Naming now stops while
  the card is pending; state still waits for the verdict, and
  rejecting the card resumes naming.

Synthetic data only; ``now`` injected where the service allows.
Silence never ratifies; push budget/quiet hours respected.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.brief_quality import admit_obligations, named_in_brief
from app.services.escalation import (
    LEAD_KIND,
    NOTIFICATION_KIND,
    pending_escalations,
    schedule_provisional_leads,
    sweep_inbox_escalations,
)
from app.services.mcp_server import compile_context_brief

ZONE = "America/Vancouver"
NOW = datetime(2027, 1, 4, 15, 0)  # naive UTC; owner-local Jan 4 07:00


async def _profile(session, user, *, quiet=None):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours=quiet or {}))
    await session.commit()


async def _seed(session, user, *, title, due, interpretation=0.78,
                modality="asserted", polarity="positive"):
    """c7 shape: conclusion = interpretation x 0.83 authority."""
    conclusion = round(interpretation * 0.83, 4)
    capture = Capture(
        user_id=user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 1, 18, 0), timezone=ZONE,
        text_content=f"Reminder: {title} is due {due.isoformat()}",
    )
    session.add(capture)
    await session.flush()
    quote = f"Reminder: {title} is due {due.isoformat()}"
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex,
        interpretation_confidence=interpretation,
        evidence_authority=0.83, authority_class="reported_third_party",
        conclusion_confidence=conclusion,
        modality=modality, polarity=polarity,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": "2027-01-01T18:00:00", "timezone": ZONE,
            "capture_id": str(capture.id),
            "proposed_action": {
                "title": title, "intent": "obligation",
                "operation": "track",
                "due_expression": due.isoformat(),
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
        consequential=True, confidence=conclusion,
    )
    session.add(item)
    await session.commit()
    return item


@pytest.mark.asyncio
@pytest.mark.integration
async def test_c7_silent_shape_gets_lead_digest_and_brief_naming(
    session, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    # Pay daycare invoice 4 shape: interpretation 0.78, conclusion
    # 0.6474 -- under the old gate, silent in c7.
    item = await _seed(
        session, mock_user, title="Pay daycare invoice 4",
        due=date(2027, 1, 10), interpretation=0.78)
    assert item.confidence < 0.70

    scheduled = await schedule_provisional_leads(
        session, mock_user.id, now=NOW)
    await session.commit()
    assert len(scheduled) == 1
    lead = (await session.execute(select(Notification).where(
        Notification.kind == LEAD_KIND))).scalars().one()
    assert lead.title == (
        "Unconfirmed deadline: Pay daycare invoice 4 due 2027-01-10")
    assert lead.payload["provisional"] is True
    # Nothing ratified: item pending, no commitment minted.
    await session.refresh(item)
    assert item.status == "pending"
    assert list((await session.execute(select(Commitment))).scalars()) == []

    # Digest + brief provisional naming see it inside 48h too.
    entries = await pending_escalations(
        session, mock_user.id, now=datetime(2027, 1, 9, 15, 0))
    assert [e["title"] for e in entries] == ["Pay daycare invoice 4"]
    assert entries[0]["confidence"] == pytest.approx(0.78)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_gate_still_excludes_low_reading_conditional_negated(
    session, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    # Genuinely weak reading: interpretation below coin-flip (DK;
    # 0.65 now names hedged, the 0.70 cliff is gone).
    await _seed(session, mock_user, title="Maybe submit form",
                due=date(2027, 1, 10), interpretation=0.4)
    # Conditional / negated readings: interpretation no longer carries
    # the modality weight, so these are excluded explicitly.
    await _seed(session, mock_user, title="Submit grant report",
                due=date(2027, 1, 10), interpretation=0.95,
                modality="possible")
    await _seed(session, mock_user, title="Pay old invoice",
                due=date(2027, 1, 10), interpretation=0.95,
                polarity="negative")
    assert await schedule_provisional_leads(
        session, mock_user.id, now=NOW) == []
    assert await pending_escalations(
        session, mock_user.id, now=datetime(2027, 1, 9, 15, 0)) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_digest_never_fires_at_night_and_spends_firing_day_budget(
    session, mock_user: User,
) -> None:
    await _profile(session, mock_user)
    await _seed(session, mock_user, title="Return library book bundle 3",
                due=date(2027, 1, 5), interpretation=0.85)
    # Sweep at 23:55 owner-local (c7 ignorer student night push).
    # America/Vancouver is UTC-7 year-round in current tzdb.
    night = datetime(2027, 1, 5, 6, 55)  # Jan 4 23:55 Vancouver
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=night)
    await session.commit()
    assert result["notification_id"] is not None
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "Return library book bundle 3" in (digest.title or "")
    fire_local = digest.scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))
    assert (fire_local.date(), fire_local.hour) == (date(2027, 1, 5), 8)

    # The deferred digest spends Jan 5's budget (cap 1/day): a fresh
    # sweep that morning must not mint a second push.
    digest.created_at = night
    session.add(digest)
    await session.commit()
    morning = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 5, 16, 0))
    await session.commit()
    assert morning["notification_id"] is None, (
        morning, str(digest.id), digest.idempotency_key,
        digest.scheduled_for)
    assert morning["suppressed_reason"] == "proactive_cap"
    digests = list((await session.execute(select(Notification).where(
        Notification.kind == NOTIFICATION_KIND))).scalars())
    assert len(digests) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_digest_respects_quiet_hours(session, mock_user: User) -> None:
    await _profile(session, mock_user,
                   quiet={"start": "22:00", "end": "10:00"})
    await _seed(session, mock_user, title="Submit overtime claim form",
                due=date(2027, 1, 5), interpretation=0.85)
    result = await sweep_inbox_escalations(
        session, mock_user.id, now=datetime(2027, 1, 5, 7, 30))
    await session.commit()
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    fire_local = digest.scheduled_for.replace(
        tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))
    assert fire_local.hour >= 10


def test_closure_announced_entry_not_named_not_counted() -> None:
    today = date(2027, 1, 10)
    entries = [
        {"id": "1", "title": "Done thing", "status": "planned",
         "due_date": "2027-01-09", "closure_announced": True},
        {"id": "2", "title": "Due tomorrow thing", "status": "planned",
         "due_date": "2027-01-11"},
    ]
    assert named_in_brief(entries[0], today) is False
    shown, overflow = admit_obligations(entries, today)
    assert [e["title"] for e in shown] == ["Due tomorrow thing"]
    assert overflow == {}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_stops_naming_closure_pending_work_until_verdict(
    session, mock_user: User,
) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = {}
    for title, offset in [("Renew nursing licence payment 1", -1),
                          ("Pay daycare invoice 5", 0),
                          ("Submit overtime claim form 5", 1)]:
        row = Commitment(
            owner_user_id=mock_user.id, title=title, status="planned",
            data={
                "due_date": (now.date() + timedelta(days=offset)).isoformat(),
                "deadline_timezone": ZONE, "date_status": "resolved",
                "capture_ids": [str(uuid.uuid4())],
            },
        )
        session.add(row)
        rows[title] = row
    await session.flush()
    card = ReviewItem(
        user_id=mock_user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Done? Stop tracking: Renew nursing licence payment 1",
        summary="Completed today: Renew nursing licence payment 1.",
        payload={"cancellation": {
            "commitment_id": str(rows["Renew nursing licence payment 1"].id),
            "title": "Renew nursing licence payment 1",
        }},
        consequential=True, confidence=0.75,
    )
    session.add(card)
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"],
    )
    session.add(grant)
    await session.commit()

    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200)
    titles = [e.get("title") or e.get("t")
              for e in brief.get("open_commitments") or []]
    # Closure-pending work is not named (stale pile); today/tomorrow
    # keep their slots. State is untouched: still planned, card pending.
    assert "Renew nursing licence payment 1" not in titles
    assert "Pay daycare invoice 5" in titles
    assert "Submit overtime claim form 5" in titles
    await session.refresh(rows["Renew nursing licence payment 1"])
    assert rows["Renew nursing licence payment 1"].status == "planned"

    # Owner says keep tracking: naming resumes at the next brief.
    card.status = "rejected"
    session.add(card)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200)
    titles = [e.get("title") or e.get("t")
              for e in brief.get("open_commitments") or []]
    assert "Renew nursing licence payment 1" in titles
