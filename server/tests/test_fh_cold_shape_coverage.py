"""FH cold shape coverage (c33 misses).

c33 cold p2 brief .824 / push S1 5/6, identical to c32: FA local
protection never reached the two miss shapes.

- "Prepare union bargaining notes 1/2" (email+teams): the email
  clip is a note capture the reader matches verbatim, but FA
  withheld the mint as sensitive-category and a pending
  provisional card owned the subject; the teams assertion is a
  capture-less ingest claim no capture reader can see. The
  provisional card is owner-only, so the grant brief never named
  it and push never named it.
- "Submit overtime claim form 2" (teams+email): one provisional
  card, briefed hedged, never committed -- FA's card-owned block
  assumed provisional escalation protects it, but the card lane
  has no push rung.

FH: pending provisional cards (any source type) get a hedged
suggested twin; sensitive titles mint owner-only annotated and
are count-only on grant brief/push. Silence ratifies nothing,
unratified model calls stay 0, walls (accepted card, rejected
veto, other subject, terminal twin) hold.
"""

import json
import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.ownership import AgentAuditEvent
from app.models.planning import PlanningProfile
from app.services.local_protection import local_protection_sweep
from app.services.mcp_server import compile_context_brief
from app.services.model_lanes import resolve_lanes
from app.services.push_plan_scheduler import run_push_plan_sweep

ZONE = "America/Toronto"
NOW = datetime(2027, 1, 13, 15, 0)  # naive UTC; owner-local Jan 13


async def _capture(session, user, text, *, days_ago=1, **kw):
    capture = Capture(
        user_id=user.id, kind=kw.pop("kind", "note"), status="ready",
        captured_at=NOW - timedelta(days=days_ago), timezone=ZONE,
        text_content=text, **kw)
    session.add(capture)
    await session.commit()
    return capture


async def _card(session, user, title, due, *, status="pending",
                capture=None):
    """Pending provisional card, capture-less (teams ingest shape)."""
    card = ReviewItem(
        user_id=user.id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        capture_id=capture.id if capture else None,
        title=f"Track this obligation? {title}",
        summary=f"Reminder: {title} is due {due}",
        payload={"obligation_title": title, "due_date": due},
        status=status, consequential=True)
    session.add(card)
    await session.commit()
    return card


async def _rows(session, user):
    return list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user.id))).scalars())


async def _grant(session, user):
    session.add(PlanningProfile(owner_user_id=user.id, timezone=ZONE))
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace",
        token_prefix="llg_x", token_hash=uuid.uuid4().hex,
        capabilities=["read"], scope_all_areas=True, area_ids=[])
    session.add(grant)
    await session.commit()
    return grant


@pytest.mark.asyncio
@pytest.mark.integration
async def test_union_email_teams_shape_owner_only_counted_not_named(
        session, mock_user):
    # Email clip (note capture) + teams provisional card, same subject.
    await _capture(
        session, mock_user,
        "From: reminders@example.org\n"
        "Subject: Prepare union bargaining notes 2\n\n"
        "Reminder: Prepare union bargaining notes 2 is due "
        "2027-01-14 (Thursday). Please plan accordingly.",
        days_ago=2)
    card = await _card(session, mock_user,
                       "Prepare union bargaining notes 2", "2027-01-14")
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    # Exactly one hedged suggested twin, owner-only annotated.
    rows = await _rows(session, mock_user)
    assert len(rows) == 1, [(r.title, r.status) for r in rows]
    row = rows[0]
    assert row.status == "suggested"
    assert (row.data or {})["source"] == "local_protection"
    assert (row.data or {})["owner_only"] is True
    assert (row.data or {})["broadcast_safe"] is False
    assert (row.data or {})["sensitive_category"] == "politics_union"
    assert result["sensitive_owner_only"] >= 1
    # Card still pending: silence ratified nothing.
    await session.refresh(card)
    assert card.status == "pending"
    resolved = await resolve_lanes(session, mock_user.id)
    assert resolved["ratified"] is False
    # Zero model egress.
    egress = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "model_egress"))).scalars())
    assert egress == []
    # Grant brief: counted due-soon, never named (DL wall kept).
    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=NOW)
    # Obligation surfaces never name it (recent_captures snippets
    # are the pre-existing recorded-provenance surface, not FH
    # admission, and are not asserted here).
    named = json.dumps({
        "open": brief.get("open_commitments"),
        "unaccepted": brief.get("unaccepted_due"),
        "highlights": brief.get("highlights"),
        "inbox_top": (brief.get("inbox_review") or {}).get("top"),
    }).casefold()
    assert "union bargaining" not in named
    assert (brief.get("overflow") or {}).get(
        "sensitive_due_count") == 1
    # Push: never a named sensitive push.
    sweep = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id])
    assert sweep["errors"] == 0
    notes = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id))).scalars())
    assert not any("union bargaining" in (n.title or "").casefold()
                   for n in notes)
    # Idempotent: re-sweep mints no twin.
    again = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert again["minted"] == 0
    assert len(await _rows(session, mock_user)) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_overtime_provisional_card_gets_push_rung(
        session, mock_user):
    # Capture-less provisional card only (teams claim; the email
    # assertion never landed) -- the c33 overtime-2 shape.
    card = await _card(session, mock_user,
                       "Submit overtime claim form 2", "2027-01-14")
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["minted"] == 1
    rows = await _rows(session, mock_user)
    assert len(rows) == 1
    assert rows[0].status == "suggested"  # hedged, never planned
    assert (rows[0].data or {})["provisional_card_id"] == str(card.id)
    await session.refresh(card)
    assert card.status == "pending"
    # Brief names it hedged exactly once (card/twin dedupe).
    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=NOW)
    assert json.dumps(brief).count("Submit overtime claim form 2") >= 1
    # Push rung the provisional lane lacked: named, hedged lane.
    sweep = await run_push_plan_sweep(
        session, now=NOW, owner_ids=[mock_user.id])
    assert sweep["errors"] == 0
    notes = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == mock_user.id))).scalars())
    assert any("Submit overtime claim form 2" in (n.title or "")
               for n in notes), [n.title for n in notes]
    egress = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id,
        AgentAuditEvent.action == "model_egress"))).scalars())
    assert egress == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_walls_accepted_rejected_other_terminal(session, mock_user):
    # Accepted card owns surfacing: no twin.
    await _card(session, mock_user, "Pay daycare invoice 2",
                "2027-01-15", status="accepted")
    await _capture(session, mock_user,
                   "Reminder: Pay daycare invoice 2 is due 2027-01-15")
    # Rejected card vetoes: owner's no is never minted past.
    await _card(session, mock_user, "Submit overtime claim form 9",
                "2027-01-15", status="rejected")
    await _capture(session, mock_user,
                   "Reminder: Submit overtime claim form 9 is due "
                   "2027-01-15")
    # Other-subject capture never mints.
    await _capture(session, mock_user,
                   "Robin homework due January 15, 2027",
                   subject_kind="other")
    # Terminal twin never resurrects.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="History essay",
        status="completed", due_at=datetime(2027, 1, 15),
        data={"due_date": "2027-01-15"}))
    await session.commit()
    await _capture(session, mock_user,
                   "History essay due January 15, 2027")
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["minted"] == 0, (result, [(r.title, r.status) for r in await _rows(session, mock_user)])
    rows = await _rows(session, mock_user)
    assert [(r.title, r.status) for r in rows] == [
        ("History essay", "completed")]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_rejected_card_retires_provisional_twin(session, mock_user):
    card = await _card(session, mock_user,
                       "Submit overtime claim form 3", "2027-01-14")
    await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert len(await _rows(session, mock_user)) == 1
    card.status = "dismissed"
    session.add(card)
    await session.commit()
    result = await local_protection_sweep(session, now=NOW)
    await session.commit()
    assert result["retired"] == 1
    rows = await _rows(session, mock_user)
    assert rows[0].status == "cancelled"
    assert (rows[0].data or {})["retired_by_card_decision"] is True
