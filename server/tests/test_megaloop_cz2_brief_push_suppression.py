"""Megaloop CZ2: brief/push suppression regression (RESULTS-c8).

c7->c8: BW digest budgeting closed the ask-load caps (30/mo -> 4) but
brief due recall (.95-1.0 -> .19-.79) and push S1 (1.0 -> 0-.67)
collapsed in every cell. BY fixed the provisional gate quantity for
source_obligation previews only. The same obligation arriving as a
claim_confirmation / commitment_acceptance card still gated hedged
naming on conclusion confidence (interpretation x 0.83 authority),
and a suggested commitment with no card at all (BU/BN extraction)
had no push rung: ensure_due_reminder skips suggested, plan_owner
only planned, provisional only cards. Brief/push must read
committed+provisional obligations directly; digest members brief/
push hedged even when the ask budget is exhausted.

Synthetic only; ``now`` injected. Silence never ratifies.
"""

import json
import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.amendments import (
    ask_load_summary,
    charge_review_item_ask,
    record_ask_verdict,
)
from app.services.escalation import (
    LEAD_KIND,
    NOTIFICATION_KIND,
    pending_escalations,
    schedule_provisional_leads,
    sweep_inbox_escalations,
)
from app.services.mcp_server import compile_context_brief
from app.services.stakes_gate import plan_owner_pushes

ZONE = "America/Vancouver"
BASE = datetime(2027, 1, 6, 15, 0)  # naive UTC; owner-local Jan 6 07:00


async def _profile(session, user):
    session.add(PlanningProfile(
        owner_user_id=user.id, timezone=ZONE, quiet_hours={}))
    await session.commit()


async def _exhaust_bw_budget(session, user):
    """Steady account, 3 digest cards spent/decided over 30d (BW)."""
    user.created_at = BASE - timedelta(days=270)
    session.add(user)
    await session.commit()
    for day in (0, 10, 20):
        at = BASE + timedelta(days=day)
        item = ReviewItem(
            user_id=user.id, kind="source_obligation",
            source_type="memory_claim", source_id=uuid.uuid4(),
            title=f"Digest filler {day}",
            payload={"due_date": (at + timedelta(days=4)).date().isoformat()},
            consequential=True, confidence=0.9)
        session.add(item)
        await session.flush()
        entry, reason = await charge_review_item_ask(session, item, now=at)
        assert entry is not None, reason
        await record_ask_verdict(
            session, user.id, subject_type="review_item",
            subject_id=item.id, verdict="ratified",
            now=at + timedelta(hours=1))
    await session.commit()
    return BASE + timedelta(days=30)  # digest window closed, cap full


async def _grant(session, user):
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return grant


def _brief_titles(brief):
    titles = [e.get("title") or e.get("t")
              for e in brief.get("open_commitments") or []]
    titles += [e.get("title") for e in brief.get("unaccepted_due") or []]
    return titles


@pytest.mark.asyncio
@pytest.mark.integration
async def test_claim_card_digest_member_briefs_and_pushes_hedged(
    session, mock_user,
):
    """c7 silent shape as claim_confirmation, BW budget exhausted."""
    await _profile(session, mock_user)
    at = await _exhaust_bw_budget(session, mock_user)
    due = (at + timedelta(days=1)).date()
    claim = MemoryClaim(
        owner_user_id=mock_user.id, kind="commitment",
        predicate="obligation", extractor="test", extraction_version=1,
        ontology_version="test", derivation_key=uuid.uuid4().hex,
        interpretation_confidence=0.78, evidence_authority=0.83,
        authority_class="reported_third_party",
        conclusion_confidence=0.6474, modality="asserted",
        polarity="positive",
        value={"title": "Pay daycare invoice 4",
               "due_date": due.isoformat()},
        data={"quote": f"Pay daycare invoice 4 due {due.isoformat()}"})
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=mock_user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=claim.id,
        title="Confirm this task: Pay daycare invoice 4",
        payload={"claim_id": str(claim.id), "due_date": due.isoformat()},
        consequential=True, confidence=0.6474)
    session.add(item)
    await session.flush()
    entry, reason = await charge_review_item_ask(session, item, now=at)
    assert entry is None and reason == "commitment_monthly_cap"
    assert item.payload["ask_deferred"]["reason"] == reason
    await session.commit()

    # Ask caps intact: still 3 cards seen, deferred member uncharged.
    ledger = list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert ask_load_summary(ledger)["cards"] == 3

    # Provisional surface reads the obligation, not the ask card.
    entries = await pending_escalations(session, mock_user.id, now=at)
    assert [e["title"] for e in entries] == ["Pay daycare invoice 4"]
    assert entries[0]["provisional"] is True
    assert entries[0]["confidence"] == pytest.approx(0.78)

    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200, now=at)
    assert "Pay daycare invoice 4" in _brief_titles(brief)

    result = await sweep_inbox_escalations(session, mock_user.id, now=at)
    await session.commit()
    assert result["notification_id"] is not None, result
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert digest.kind == NOTIFICATION_KIND
    assert "Pay daycare invoice 4" in (digest.title or "")
    assert "not confirmed" in (digest.title or "")
    # Ignorer protection without ratification.
    await session.refresh(item)
    assert item.status == "pending"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_suggested_commitment_without_card_briefs_and_pushes(
    session, mock_user,
):
    """BU/BN extraction shape: suggested, no ask card ever minted."""
    await _profile(session, mock_user)
    at = await _exhaust_bw_budget(session, mock_user)
    due = (at + timedelta(days=1)).date()
    row = Commitment(
        owner_user_id=mock_user.id, title="Submit overtime claim form 4",
        status="suggested",
        data={"due_date": due.isoformat(), "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "source": "bn_extraction",
              "capture_id": str(uuid.uuid4()),
              "confidence_word": "high"})
    session.add(row)
    await session.commit()

    entries = await pending_escalations(session, mock_user.id, now=at)
    assert [e["title"] for e in entries] == ["Submit overtime claim form 4"]
    assert entries[0]["provisional"] is True
    assert entries[0].get("commitment_id") == str(row.id)

    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200, now=at)
    assert "Submit overtime claim form 4" in _brief_titles(brief)

    plan = await plan_owner_pushes(session, mock_user.id, now=at)
    member_ids = [
        member for p in plan.plans for member in p.get("member_ids") or []]
    assert f"commitment:{row.id}" in member_ids, plan

    result = await sweep_inbox_escalations(session, mock_user.id, now=at)
    await session.commit()
    assert result["notification_id"] is not None, result
    digest = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "Submit overtime claim form 4" in (digest.title or "")

    await session.refresh(row)
    assert row.status == "suggested"  # push never ratifies


@pytest.mark.asyncio
@pytest.mark.integration
async def test_commitment_acceptance_lead_and_no_double_naming(
    session, mock_user,
):
    """Suggested + card: one hedged entry, lead fires due-3d."""
    await _profile(session, mock_user)
    due = date(2027, 1, 10)
    row = Commitment(
        owner_user_id=mock_user.id, title="Renew nursing licence payment",
        status="suggested", confidence=0.6474,
        data={"due_date": due.isoformat(), "due_local_date": due.isoformat(),
              "deadline_timezone": ZONE, "date_status": "resolved",
              "consequential": True, "interpretation_confidence": 0.78})
    session.add(row)
    await session.flush()
    item = ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        source_type="commitment", source_id=row.id,
        title="Review discovered work: Renew nursing licence payment",
        payload={"commitment_id": str(row.id),
                 "due_date": due.isoformat()},
        consequential=True, confidence=0.6474)
    session.add(item)
    await session.commit()

    now = datetime(2027, 1, 4, 15, 0)
    entries = await pending_escalations(
        session, mock_user.id, now=now, window_days=14)
    assert [e["title"] for e in entries] == [
        "Renew nursing licence payment"]
    assert entries[0]["confidence"] == pytest.approx(0.78)

    scheduled = await schedule_provisional_leads(
        session, mock_user.id, now=now)
    await session.commit()
    assert len(scheduled) == 1, scheduled
    lead = (await session.execute(select(Notification).where(
        Notification.kind == LEAD_KIND))).scalars().one()
    assert "Renew nursing licence payment" in (lead.title or "")
    assert "Unconfirmed" in (lead.title or "")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_survives_pending_rescue_hint(session, mock_user):
    """c8 crash: compile_context_brief AttributeError on BaseRow.payload
    when a reader_abstention rescue card is pending."""
    await _profile(session, mock_user)
    now = datetime(2027, 1, 6, 15, 0)
    due = date(2027, 1, 7)
    from app.models.captures import Capture

    capture = Capture(
        user_id=mock_user.id, kind="photo", status="ready",
        captured_at=datetime(2027, 1, 5, 18, 0), timezone=ZONE,
        text_content="Return library book bundle 3 due 2027-01-07")
    session.add(capture)
    await session.flush()
    item = ReviewItem(
        user_id=mock_user.id, kind="reader_abstention",
        source_type="capture", source_id=capture.id,
        capture_id=capture.id,
        title="Saved, nothing tracked — check?",
        payload={"rescue_obligations": [{
            "title": "Return library book bundle 3",
            "due_date": due.isoformat()}]},
        consequential=False, confidence=None)
    session.add(item)
    await session.commit()
    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=1200, now=now)
    assert "Return library book bundle 3" in _brief_titles(brief)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_direct_suggested_guards_quarantine_and_low_reading(
    session, mock_user,
):
    """Direct reading must not launder held/weak obligations."""
    await _profile(session, mock_user)
    now = datetime(2027, 1, 6, 15, 0)
    due = date(2027, 1, 7)
    for title, data in [
        ("Held other person invoice",
         {"due_date": due.isoformat(), "attribution_pending": True,
          "quarantined": True}),
        ("Weakly read invoice",
         {"due_date": due.isoformat(), "interpretation_confidence": 0.4}),
        ("Unresolved date invoice",
         {"due_date": due.isoformat(), "date_status": "conflict"}),
    ]:
        session.add(Commitment(
            owner_user_id=mock_user.id, title=title, status="suggested",
            data={**data, "deadline_timezone": ZONE}))
    await session.commit()
    assert await pending_escalations(session, mock_user.id, now=now) == []
    result = await sweep_inbox_escalations(session, mock_user.id, now=now)
    # DC/DD/DE: the held row still never names; DE allows one
    # standalone count-only urgent push (undecided, due tomorrow,
    # no digest to append to) -- weak/unresolved rows contribute
    # nothing, not even to the count.
    assert result["held_due"]["count"] == 1
    assert result["notification_id"] is not None, result
    push = await session.get(
        Notification, uuid.UUID(result["notification_id"]))
    assert "1 held item due tomorrow" in (push.title or ""), push.title
    blob = json.dumps({"t": push.title, "b": push.body, "p": push.payload})
    for secret in ("Held other person", "Weakly read", "Unresolved"):
        assert secret not in blob, secret
