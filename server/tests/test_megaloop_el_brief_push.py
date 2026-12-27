"""Megaloop lane EL: c29 brief/push regression (47f2663).

p2 push S1 named 3/4 + warranted .786 FAIL; p3 brief named .833 +
1 silent S1 (misdated duplicate tax instalment). Diagnosis:

- BN extraction dropped the instance number ("Pay daycare invoice"
  for "...invoice 1", same due); identity said no, a duplicate
  minted, pushed, then a merge card swallowed invoice 2 (S1,
  Jan 15) into the stale Jan-8 duplicate -- its pushes vanished.
- BN date phrase "due [phone] (Sunday)" resolved to the wrong
  week (Jan 10 vs tracked Jan 17): a weekday cannot pick its week,
  yet a misdated duplicate minted beside the tracked record.
- Brief trim named 4 overdue provisional lines while tracked
  due-tomorrow (day 12) / due-today (day 13) names counted away.
- Reminders minted before a stakes no-push verdict kept pushing
  (cancelled webinar, tier none, lead+due fired).

Fixes are deterministic gates; silence ratifies nothing (tracked
records untouched, provisional counts/names retained, merge stays
user-decided for exact-title pairs). Synthetic only.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment, Notification
from app.services.brief_quality import render_compact
from app.services.commitments import (
    ensure_due_reminder,
    obligation_identity_match,
)
from app.services.merge_adjudication import commitment_candidate_pairs
from app.services.model_layer import FakeModelClient
from app.services.model_wiring import _apply_extraction_result
from app.services.obligation_extraction import (
    ExtractionProposal,
    GatedProposal,
)
from app.services.stakes_gate import FakeStakesClient, run_nightly_stakes


def test_identity_numeric_drop_same_due_only():
    assert obligation_identity_match(
        "Pay daycare invoice 1", "2027-01-08",
        "Pay daycare invoice", "2027-01-08")
    # Differing instance numbers are distinct work, any due.
    assert not obligation_identity_match(
        "Pay daycare invoice 1", "2027-01-08",
        "Pay daycare invoice 2", "2027-01-08")
    # Numeric drop at a different due is not identity either.
    assert not obligation_identity_match(
        "Pay daycare invoice 1", "2027-01-08",
        "Pay daycare invoice", "2027-01-15")


async def _row(session, user, title, due, status="planned", data=None):
    row = Commitment(
        owner_user_id=user.id, title=title, status=status,
        data={"due_date": due, "deadline_timezone": "UTC",
              "date_status": "resolved", "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source",
              "reminder_default": "standard", **(data or {})})
    session.add(row)
    await session.commit()
    return row


@pytest.mark.asyncio
@pytest.mark.integration
async def test_merge_pairs_never_distinct_instances(
    session: AsyncSession, mock_user: User,
) -> None:
    await _row(session, mock_user, "Pay daycare invoice", "2027-01-08")
    await _row(session, mock_user, "Pay daycare invoice 2", "2027-01-15")
    await _row(session, mock_user, "File tax instalment", "2027-01-17")
    await _row(session, mock_user, "File tax instalment", "2027-01-10",
               status="suggested")
    pairs = await commitment_candidate_pairs(session, mock_user.id)
    titles = {(p.left["title"], p.right["title"]) for _, p, _ in pairs}
    # Exact-title moved-deadline pair still adjudicates (user decides).
    assert ("File tax instalment", "File tax instalment") in titles
    assert not any("daycare" in a + b for a, b in titles), titles


def _brief(today: date, open_due: date) -> dict:
    def bucket(due: date) -> str:
        return ("overdue" if due < today else
                "due_today" if due == today else "due_tomorrow")

    return render_compact(
        moment="wake",
        due=[{
            "id": str(uuid.uuid4()),
            "title": "File quarterly tax instalment 1",
            "status": "planned", "due_date": open_due.isoformat(),
            "due_at": None, "source_ref": str(uuid.uuid4()),
            "protected": True, "bucket": bucket(open_due),
        }, {
            "id": str(uuid.uuid4()),
            "title": "Submit signed consent form bundle",
            "status": "planned", "due_date": open_due.isoformat(),
            "due_at": None, "source_ref": str(uuid.uuid4()),
            "protected": True, "bucket": bucket(open_due),
        }],
        needs_review=[], unreadable_captures=0,
        pending_inbox_count=44, max_chars=900, today=today,
        adaptive=True, missed_reminders=[], missed_count=4,
        awaiting_phone_sync_count=2,
        unaccepted_due=[{
            "title": title, "due_date": due.isoformat(),
            "bucket": "overdue", "review_item_id": str(uuid.uuid4()),
        } for title, due in [
            ("Deliver Nova packaging mockups 1", date(2027, 1, 13)),
            ("Update portfolio case study", date(2027, 1, 13)),
            ("Update portfolio case study 1", date(2027, 1, 13)),
            ("File quarterly tax instalment 1", date(2027, 1, 10)),
        ]],
        unaccepted_due_count=4,
        inbox_review={"count": 14, "waiting": 21, "suppressed": 6,
                      "top": None},
        timezone="America/Toronto",
    )


def test_brief_tracked_tomorrow_and_today_outrank_stale_provisional():
    for today, open_due in [
            (date(2027, 1, 16), date(2027, 1, 17)),   # c29 day 12
            (date(2027, 1, 17), date(2027, 1, 17))]:   # c29 day 13
        brief = _brief(today, open_due)
        named = {e["title"] for e in brief["open_commitments"]}
        assert named == {
            "File quarterly tax instalment 1",
            "Submit signed consent form bundle"}, brief
        # Provisional pile is counted, at least one name retained:
        # silence ratifies nothing and nothing goes silent.
        assert brief["unaccepted_due_count"] == 4
        assert brief.get("unaccepted_due"), brief
        assert (brief.get("overflow") or {}).get("unaccepted_due"), brief


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nightly_stakes_no_push_cancels_existing_reminders(
    session: AsyncSession, mock_user: User,
) -> None:
    due = datetime.now(UTC).replace(tzinfo=None).date() + timedelta(days=5)
    row = await _row(
        session, mock_user, "Attend cancelled vendor webinar",
        due.isoformat())
    assert await ensure_due_reminder(session, row) is not None
    await session.commit()
    pending = list((await session.execute(select(Notification).where(
        Notification.commitment_id == row.id,
        Notification.status == "pending"))).scalars())
    assert pending  # lead+main minted before any stakes verdict

    fake = FakeStakesClient(json.dumps({"stakes": {
        str(row.id): {"tier": "none", "push": False}}}))
    await run_nightly_stakes(session, mock_user.id, fake)
    await session.commit()
    pending = list((await session.execute(select(Notification).where(
        Notification.commitment_id == row.id,
        Notification.status == "pending"))).scalars())
    assert pending == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bn_weekday_rival_and_terminal_twin_do_not_mint(
    session: AsyncSession, mock_user: User,
) -> None:
    tracked = await _row(
        session, mock_user, "File quarterly tax instalment 1",
        "2027-01-17")
    done = await _row(
        session, mock_user, "Pay daycare invoice 1", "2027-01-08",
        status="completed")
    capture = Capture(
        owner_user_id=mock_user.id, kind="note", title="synthetic",
        captured_at=datetime(2027, 1, 10, 14, 0))
    session.add(capture)
    await session.commit()

    def gated(title: str, due: str, phrase: str) -> GatedProposal:
        return GatedProposal(
            ExtractionProposal(
                title=title, status="active", date_phrase=phrase,
                date_candidates=[due], quote=f"{title} due {phrase}",
                responsible_party="self", confidence="certain"),
            "commit", committed_due_date=due,
            date_candidates=[due], date_status="resolved")

    prepared = {
        "capture": capture, "owner_id": mock_user.id,
        "text": "synthetic", "text_hash": "x",
        "model_client": FakeModelClient("{}"),
        "now": datetime(2027, 1, 11, 4, 50),
    }
    result = await _apply_extraction_result(session, prepared, {
        "status": "complete", "gated": [
            # Misdated duplicate beside the tracked Jan-17 record.
            gated("File quarterly tax instalment 1", "2027-01-10",
                  "[phone] (Sunday)"),
            # Resurrection of the completed invoice (number dropped).
            gated("Pay daycare invoice", "2027-01-08", "Friday"),
        ]})
    await session.commit()
    assert result["suggested_created"] == 0, result
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == mock_user.id))).scalars())
    assert {r.id for r in rows} == {tracked.id, done.id}
    # Tracked record untouched: silence ratified nothing.
    assert tracked.status == "planned"
    assert (tracked.data or {})["due_date"] == "2027-01-17"
