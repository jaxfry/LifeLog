"""Megaloop CYCLE8 impl AJ: push S1 + nurse closure + lemons.

Sim c3 (RESULTS-c3.md) evidence shapes under repair:
- Push S1 freelancer 0.83 / parent 0.5 / retiree 0.4: every missed
  S1 had a due-day reminder; coverage vanished when its missed
  catch-up card was dismissed (final schedule snapshot), and a 09:00
  due-day alert is too late to act on anyway. Fix: day-before lead
  companion alert (fire-and-forget, no catch-up card of its own).
- Cancelled nurse obligation still open: the cancellation quote
  named the webinar, a title-swapped read proposed unrelated tracked
  work, and two sources minted two contradictory closure cards.
  Fix: quote closure candidate governs matching; one pending closure
  card per obligation.
- Lemons freelancer 18d: the dead client's missed reminder (catch-up
  accepted Jan 9) was named in every wake brief through Jan 29.
  Fix: acknowledged / >7d missed reminders are counted, not named.

Synthetic data only.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.services.commitments import ensure_due_reminder
from app.services.inbox import review_source_obligation_claim
from app.services.mcp_server import compile_context_brief

NOW = datetime(2027, 1, 29, 15, 0)
TODAY = NOW.date()


async def _commitment(
    session: AsyncSession, user: User, title: str, due: date,
    data: dict | None = None,
) -> Commitment:
    row = Commitment(
        owner_user_id=user.id, title=title, status="planned",
        data={"due_date": due.isoformat(), "deadline_timezone": "UTC",
              "date_status": "resolved", "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source",
              "reminder_default": "standard", **(data or {})},
    )
    session.add(row)
    await session.commit()
    return row


async def _notices(session: AsyncSession, row: Commitment) -> list[Notification]:
    return list((await session.execute(select(Notification).where(
        Notification.commitment_id == row.id,
    ).order_by(Notification.scheduled_for))).scalars())


# ------------------------------------------------------------------ push

@pytest.mark.asyncio
@pytest.mark.integration
async def test_lead_reminder_day_before_main_and_idempotent(
    session: AsyncSession, mock_user: User,
) -> None:
    due = datetime.now(UTC).replace(tzinfo=None).date() + timedelta(days=5)
    row = await _commitment(session, mock_user,
                            "File quarterly tax instalment 1", due)
    main = await ensure_due_reminder(session, row)
    await session.commit()
    assert main is not None
    notices = await _notices(session, row)
    assert [n.kind for n in notices] == ["commitment_lead", "commitment_due"]
    lead, main_row = notices
    assert lead.scheduled_for == main_row.scheduled_for - timedelta(days=1)
    assert lead.title == row.title and lead.status == "pending"

    # Re-ensure (restatement, reconcile) mints no duplicates.
    await ensure_due_reminder(session, row)
    await session.commit()
    assert len(await _notices(session, row)) == 2

    # Dismissing the main reminder's missed catch-up (the c3 push-S1
    # loss) leaves the lead alert in the schedule.
    main_row.status = "dismissed"
    session.add(main_row)
    await session.commit()
    pending = [n for n in await _notices(session, row)
               if n.status == "pending"]
    assert [n.kind for n in pending] == ["commitment_lead"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_lead_reminder_respects_explicit_timing_and_dismissal(
    session: AsyncSession, mock_user: User,
) -> None:
    due = datetime.now(UTC).replace(tzinfo=None).date() + timedelta(days=5)
    # Owner chose previous-morning: that single alert is the lead.
    row = await _commitment(
        session, mock_user, "Submit Hartman Dental payroll summary 1", due,
        data={"reminder_default": "previous_morning",
              "reminder_lead_days": 1, "reminder_local_hour": 9})
    await ensure_due_reminder(session, row)
    await session.commit()
    assert [n.kind for n in await _notices(session, row)] == [
        "commitment_due"]

    # A dismissed lead is never resurrected by re-ensure.
    row2 = await _commitment(session, mock_user,
                             "Submit pension income statement 1", due)
    await ensure_due_reminder(session, row2)
    await session.commit()
    lead = next(n for n in await _notices(session, row2)
                if n.kind == "commitment_lead")
    lead.status = "dismissed"
    session.add(lead)
    await session.commit()
    await ensure_due_reminder(session, row2)
    await session.commit()
    leads = [n for n in await _notices(session, row2)
             if n.kind == "commitment_lead"]
    assert len(leads) == 1 and leads[0].status == "dismissed"

    # Closing the commitment retires both alerts.
    row2.status = "cancelled"
    session.add(row2)
    await session.commit()
    await ensure_due_reminder(session, row2)
    await session.commit()
    assert all(n.status in {"dismissed", "cancelled"}
               for n in await _notices(session, row2))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_lead_reminder_moves_with_deadline(
    session: AsyncSession, mock_user: User,
) -> None:
    due = datetime.now(UTC).replace(tzinfo=None).date() + timedelta(days=5)
    row = await _commitment(session, mock_user,
                            "Sign Ella field trip permission form 3", due)
    await ensure_due_reminder(session, row)
    await session.commit()
    row.data = {**row.data,
                "due_date": (due + timedelta(days=7)).isoformat()}
    session.add(row)
    await session.commit()
    await ensure_due_reminder(session, row)
    await session.commit()
    pending = [n for n in await _notices(session, row)
               if n.status == "pending"]
    assert [n.kind for n in pending] == ["commitment_lead", "commitment_due"]
    assert pending[0].scheduled_for == (
        pending[1].scheduled_for - timedelta(days=1))
    assert pending[1].scheduled_for.date() == due + timedelta(days=7)


# --------------------------------------------------------------- closure

async def _claim(
    session: AsyncSession, user: User, *, quote: str,
    action: dict | None = None, kind: str = "commitment",
) -> MemoryClaim:
    capture = Capture(user_id=user.id, kind="note", status="ready",
                      captured_at=NOW, text_content=quote)
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, reconciliation_status="accepted",
        conclusion_confidence=0.9,
        data={"statement": quote, "quote": quote, "grounding_exact": True,
              "observed_at": NOW.isoformat(), "timezone": "UTC",
              "capture_id": str(capture.id), "observation_kind": kind,
              "proposed_action": action},
    )
    session.add(claim)
    await session.commit()
    return claim


@pytest.mark.asyncio
@pytest.mark.integration
async def test_closure_quote_governs_over_swapped_title(
    session: AsyncSession, mock_user: User,
) -> None:
    """c3 nurse: quote names the webinar, read proposes other work."""
    webinar = await _commitment(session, mock_user,
                                "Attend cancelled vendor webinar",
                                TODAY + timedelta(days=2))
    other = await _commitment(session, mock_user,
                              "Submit invented quarterly report",
                              TODAY + timedelta(days=4))
    quote = ("cancelled and no longer required: "
             "Attend cancelled vendor webinar.")
    claim = await _claim(
        session, mock_user, quote=quote,
        action={"title": "Submit invented quarterly report",
                "intent": "completed", "operation": "cancelled"})
    item = await review_source_obligation_claim(
        session, owner=mock_user.id, claim=claim)
    assert item is not None
    assert item.payload["cancellation"]["commitment_id"] == str(webinar.id)
    assert item.payload["cancellation"]["commitment_id"] != str(other.id)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_duplicate_closure_announcements_one_pending_card(
    session: AsyncSession, mock_user: User,
) -> None:
    webinar = await _commitment(session, mock_user,
                                "Attend cancelled vendor webinar",
                                TODAY + timedelta(days=2))
    quote = ("cancelled and no longer required: "
             "Attend cancelled vendor webinar.")
    first = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, quote=quote, kind="statement"))
    second = await review_source_obligation_claim(
        session, owner=mock_user.id,
        claim=await _claim(session, mock_user, quote=quote, kind="statement"))
    await session.commit()
    assert first is not None and second is not None
    assert first.id == second.id
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == mock_user.id,
        ReviewItem.status == "pending",
    ))).scalars())
    closure_cards = [i for i in pending
                     if (i.payload or {}).get("cancellation")]
    assert len(closure_cards) == 1
    assert closure_cards[0].payload["cancellation"][
        "commitment_id"] == str(webinar.id)


# ---------------------------------------------------------------- lemons

@pytest.mark.asyncio
@pytest.mark.integration
async def test_missed_reminder_naming_decays_acknowledged_and_ancient(
    session: AsyncSession, mock_user: User,
) -> None:
    """c3 freelancer: acknowledged Jan-8 Acme miss named through Jan 29."""
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    rows = {}
    for title, missed_days_ago in (
            ("Send Acme logo revision pack 1", 21),   # acknowledged+ancient
            ("Deliver Nova packaging mockups 1", 16),  # ancient, unacked
            ("Invoice client retainer payment 3", 2)):  # recent, unacked
        row = await _commitment(session, mock_user, title,
                                TODAY - timedelta(days=missed_days_ago))
        notice = Notification(
            owner_user_id=mock_user.id, commitment_id=row.id,
            kind="commitment_due", status="pending",
            idempotency_key=f"due:{row.id}:test",
            scheduled_for=NOW - timedelta(days=missed_days_ago),
            title=title, body=f"Reminder: {title}",
            payload={"delivery": {"state": "scheduled"}})
        session.add(notice)
        rows[title] = notice
    await session.flush()
    # Owner acknowledged the Acme catch-up card ("Got it").
    session.add(ReviewItem(
        user_id=mock_user.id, kind="missed_reminder",
        source_type="missed_reminder",
        source_id=rows["Send Acme logo revision pack 1"].id,
        title="Missed reminder: Send Acme logo revision pack 1",
        status="accepted", decided_at=NOW - timedelta(days=20)))
    await session.commit()

    brief = await compile_context_brief(
        session, grant, moment="wake", mode="compact", max_chars=900,
        now=NOW, timezone="UTC")
    named = [m["title"] for m in brief["missed_reminders"]]
    assert named == ["Invoice client retainer payment 3"], brief
    # Counted, not named: the total still tells the truth.
    assert brief["missed_count"] == 3
    assert "Acme" not in str(brief["missed_reminders"])
