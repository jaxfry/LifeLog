"""B13: proven lived-sim (wave2) regressions must stay fixed.

1. Blurry board: failure item auto-resolved same instant by empty
   processing completing (brief unreadable=0) — silent again.
2. Stale reminder survives a moved deadline alongside the correct one.
3. Late-evening deadline (Jan 15 23:59-08:00) displays/buckets/reminds
   as Jan 16 (UTC) instead of the deadline-local Jan 15.
4. "on Monday" restatement after completion duplicates at +7d.

Synthetic data only; dates relative to run day unless a fixed sim date
is the point of the assertion.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from app.models.captures import Capture, CaptureArtifact
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, FileAttachment, Notification
from app.services.commitments import ensure_due_reminder, record_schedule_change
from app.services.date_phrases import (
    describe_resolution,
    resolve_obligation_deadline_detailed,
)
from app.services.incremental import record_evidence_change
from tests.reader_fixtures import obligation, read_batch

ZONE = "America/Vancouver"
pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _today() -> date:
    return datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date()


async def _photo(session, user):
    capture = Capture(
        user_id=user.id, kind="photo", status="processing", timezone=ZONE,
        captured_at=_now(), privacy={},
    )
    attachment = FileAttachment(
        owner_user_id=user.id, filename="board.jpg",
        stored_path=f"b13/{uuid.uuid4()}.jpg", mime_type="image/jpeg",
        size_bytes=10, content_hash=uuid.uuid4().hex,
    )
    session.add_all([capture, attachment])
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id, sequence=0))
    await session.flush()
    return capture, attachment


async def _failure_item(session, capture):
    return (await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "capture_processing_failure",
        ReviewItem.capture_id == capture.id,
    ))).scalars().one()


# --------------------------------------------------------------- 1. blurry

async def test_blurry_failure_not_resolved_by_empty_processing(session, mock_user):
    """Empty/low-quality extraction completing is not success."""
    from app.services.artifacts import record_extraction_quality
    from app.services.capture_failures import resolve_capture_failure

    capture, attachment = await _photo(session, mock_user)
    quality = await record_extraction_quality(
        session, owner_user_id=mock_user.id, attachment=attachment,
        capture_id=capture.id,
        blocks=[("[No usable visual content extracted.]", "ocr_status",
                 {"page": 1, "parser": "vision_ocr", "quality_state": "unusable"})],
    )
    assert quality == "unusable"
    item = await _failure_item(session, capture)
    assert item.status == "pending"

    # Interpretation of the empty transcript "completes" — the sim bug.
    resolved = await resolve_capture_failure(
        session, capture.id, resolved_by="successful_processing")
    assert resolved is False
    await session.refresh(item)
    assert item.status == "pending", "blurry photo must stay loud"

    # A later empty/not-applicable extraction pass must not clear it either.
    await record_extraction_quality(
        session, owner_user_id=mock_user.id, attachment=attachment,
        capture_id=capture.id, blocks=[],
    )
    await session.refresh(item)
    assert item.status == "pending"


async def test_failure_resolves_on_genuine_reread_with_obligations(session, mock_user):
    from app.services.artifacts import record_extraction_quality

    capture, attachment = await _photo(session, mock_user)
    await record_extraction_quality(
        session, owner_user_id=mock_user.id, attachment=attachment,
        capture_id=capture.id,
        blocks=[("[illegible]", "ocr_status",
                 {"page": 1, "parser": "vision_ocr", "quality_state": "unusable"})],
    )
    item = await _failure_item(session, capture)
    assert item.status == "pending"

    # Retry genuinely reads the board and an obligation is tracked from it.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Physics problem set 7",
        status="planned",
        data={"due_date": (_today() + timedelta(days=3)).isoformat(),
              "deadline_timezone": ZONE, "capture_id": str(capture.id)},
    ))
    await session.flush()
    await record_extraction_quality(
        session, owner_user_id=mock_user.id, attachment=attachment,
        capture_id=capture.id,
        blocks=[("Physics problem set 7 due Friday", "ocr_text",
                 {"page": 1, "parser": "vision_ocr", "quality_state": "unreviewed"})],
    )
    await session.refresh(item)
    assert item.status == "accepted"
    assert item.payload["resolved_by"] == "successful_processing"


# ------------------------------------------------------- 2. stale reminder

async def test_moved_deadline_cancels_stale_reminder_ledger_shows(
    session, async_client, mock_user,
):
    """Source-reported move (capture origin) must supersede the old reminder.

    Sim shape: user confirmed the original (reminder scheduled), then a
    later capture restates it with a new date. Exactly one active
    reminder may survive and the ledger must show the old one cancelled.
    """
    old_due, new_due = _today() + timedelta(days=5), _today() + timedelta(days=7)
    record = Commitment(
        owner_user_id=mock_user.id, title="Lab report: centripetal force",
        status="planned",
        data={"due_date": old_due.isoformat(), "date_precision": "date",
              "deadline_timezone": ZONE, "user_confirmed": True,
              "auto_activated": True, "source": "confirmed_source"},
    )
    session.add(record)
    await session.flush()
    await ensure_due_reminder(session, record)
    await session.commit()

    previous_due_date = record.data["due_date"]
    record.data = {**record.data, "due_date": new_due.isoformat()}
    session.add(record)
    await session.flush()
    await record_schedule_change(
        session, record, None, None, origin="capture",
        previous_due_date=previous_due_date,
    )
    await ensure_due_reminder(session, record)
    await session.commit()

    notices = list((await session.execute(select(Notification).where(
        Notification.commitment_id == record.id,
    ).order_by(Notification.scheduled_for))).scalars())
    pending = [n for n in notices if n.status == "pending"]
    cancelled = [n for n in notices if n.status == "cancelled"]
    # AJ lead+main pair: exactly one active pair survives the move.
    assert sorted(n.kind for n in pending) == [
        "commitment_due", "commitment_lead"], [
        (n.status, n.scheduled_for) for n in notices]
    assert len(cancelled) == 2
    assert max(n.scheduled_for for n in cancelled) < max(
        n.scheduled_for for n in pending)
    events = cancelled[0].payload["delivery"]["events"]
    assert any(e["event"] == "cancelled" for e in events)

    ledger = (await async_client.get(
        f"/api/v1/notifications/ledger?commitment_id={record.id}")).json()
    states = sorted(entry["state"] for entry in ledger["reminders"])
    assert "cancelled" in states, ledger


async def test_patch_edit_cancels_stale_reminder(session, async_client, mock_user):
    old_due, new_due = _today() + timedelta(days=5), _today() + timedelta(days=7)
    record = Commitment(
        owner_user_id=mock_user.id, title="Lab report: centripetal force",
        status="planned",
        data={"due_date": old_due.isoformat(), "date_precision": "date",
              "deadline_timezone": ZONE, "user_confirmed": True},
    )
    session.add(record)
    await session.flush()
    await ensure_due_reminder(session, record)
    await session.commit()

    response = await async_client.patch(
        f"/api/v1/commitments/{record.id}",
        json={"due_date": new_due.isoformat()},
    )
    assert response.status_code == 200, response.text
    notices = list((await session.execute(select(Notification).where(
        Notification.commitment_id == record.id))).scalars())
    assert len([n for n in notices if n.status == "pending"]) == 1
    assert len([n for n in notices if n.status == "cancelled"]) == 1


# ------------------------------------------------------------ 3. timezone

async def test_late_evening_deadline_displays_local_date():
    observed = datetime(2027, 1, 6, 20, 0)  # naive UTC
    result = resolve_obligation_deadline_detailed(
        "2027-01-15T23:59:00-08:00", observed_at=observed, timezone_name=ZONE)
    assert result.due_at == datetime(2027, 1, 16, 7, 59)  # instant preserved
    assert result.candidates == ("2027-01-15",)
    assert "Due 2027-01-15" in describe_resolution(
        result, "2027-01-15T23:59:00-08:00")

    board = resolve_obligation_deadline_detailed(
        "due Jan 14 @ 11:59pm", observed_at=observed, timezone_name=ZONE)
    assert board.candidates == ("2027-01-14",)
    assert "Due 2027-01-14" in describe_resolution(board, "due Jan 14 @ 11:59pm")


async def _seed_source_item(session, user, title, due_expression, quote):
    now = _now()
    capture = Capture(
        user_id=user.id, kind="note", status="ready", captured_at=now,
        timezone=ZONE, intent="calendar", text_content=quote,
        context_hints={"source": "clip", "source_app": "Calendar"},
    )
    session.add(capture)
    await session.flush()
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.95,
        data={"quote": quote, "grounding_exact": True,
              "observed_at": now.isoformat(), "timezone": ZONE,
              "capture_id": str(capture.id),
              "proposed_action": {"title": title, "intent": "obligation",
                                  "operation": "track",
                                  "due_expression": due_expression,
                                  "deadline_quote": quote}},
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation", source_type="memory_claim",
        source_id=claim.id, capture_id=capture.id,
        title=f"Track this obligation? {title}", summary=quote,
        payload={"claim_id": str(claim.id)}, consequential=True,
        choices=[{"id": "accept", "label": "Track obligation"},
                 {"id": "reject", "label": "Keep as memory"}],
    )
    session.add(item)
    await session.commit()
    return item


async def test_late_evening_preview_accept_reminder_local_date(
    session, async_client, mock_user,
):
    due_day = _today() + timedelta(days=10)
    stamp = f"{due_day.isoformat()}T23:59:00-08:00"
    quote = f"UBC admission deadline\n{stamp} - {stamp}"
    item = await _seed_source_item(
        session, mock_user, "UBC admission deadline", stamp, quote)

    inbox = (await async_client.get("/api/v1/inbox")).json()
    row = next(r for r in inbox if r["id"] == str(item.id))
    preview = row["obligation"]
    assert preview["due_date"] == due_day.isoformat(), preview
    assert preview["days_until_due"] == 10, preview

    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision", json={"decision": "accept", "value": {}})
    assert response.status_code == 200, response.text
    session.expire_all()
    record = (await session.execute(select(Commitment))).scalars().one()
    assert record.data.get("due_local_date") == due_day.isoformat(), record.data

    # Morning-of reminder targets the deadline-local day, not UTC's next day.
    record.data = {**record.data, "reminder_lead_days": 0, "reminder_local_hour": 8}
    session.add(record)
    await session.flush()
    notice = await ensure_due_reminder(session, record)
    assert notice is not None
    local = notice.scheduled_for.replace(tzinfo=UTC).astimezone(ZoneInfo(ZONE))
    assert local.date() == due_day, local
    assert local.hour == 8


async def test_late_evening_brief_buckets_due_today(session, mock_user):
    from app.models.client_grants import ClientAccessGrant
    from app.models.planning import PlanningProfile
    from app.services.mcp_server import compile_context_brief

    session.add(PlanningProfile(owner_user_id=mock_user.id, timezone=ZONE))
    # Due Jan 15 23:59-08:00; brief compiled Jan 15 08:00 Vancouver.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="UBC admission deadline",
        status="planned", due_at=datetime(2027, 1, 16, 7, 59),
        data={"deadline_timezone": ZONE, "date_status": "resolved",
              "date_precision": "exact", "due_local_date": "2027-01-15",
              "capture_ids": [str(uuid.uuid4())]},
    ))
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"], scope_all_areas=True,
    )
    session.add(grant)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=datetime(2027, 1, 15, 15, 0))
    entries = [e for e in brief["open_commitments"]
               if e["title"] == "UBC admission deadline"]
    assert entries, brief["open_commitments"]
    assert entries[0]["due_date"] == "2027-01-15", entries[0]
    assert brief["counts"]["due_today"] == 1, brief["counts"]
    assert brief["counts"]["due_tomorrow"] == 0, brief["counts"]


# ------------------------------------------------------------- 4. Monday

async def test_on_monday_semantics():
    # Captured Sunday Jan 10 2027 (local) -> coming Monday Jan 11.
    sunday = resolve_obligation_deadline_detailed(
        "on Monday", observed_at=datetime(2027, 1, 10, 20, 0), timezone_name=ZONE)
    assert sunday.due_date == "2027-01-11"
    # Captured Monday itself -> today, not +7.
    monday = resolve_obligation_deadline_detailed(
        "on Monday", observed_at=datetime(2027, 1, 12, 2, 29), timezone_name=ZONE)
    assert monday.due_date == "2027-01-11"
    # Captured Wednesday -> the coming Monday.
    wednesday = resolve_obligation_deadline_detailed(
        "on Monday", observed_at=datetime(2027, 1, 14, 4, 56), timezone_name=ZONE)
    assert wednesday.due_date == "2027-01-18"


async def _voice_capture(session, user, text, *, captured_at):
    capture = Capture(
        user_id=user.id, kind="note", status="ready", captured_at=captured_at,
        timezone=ZONE, intent="voice_note", text_content=text,
    )
    session.add(capture)
    await session.flush()
    await record_evidence_change(
        session, owner=user.id, kind="capture", identifier=capture.id,
        occurred_at=captured_at, immediate=True,
    )
    await session.commit()
    return capture


async def test_restated_weekday_obligation_after_completion_not_duplicated(
    session, mock_user,
):
    session.add(mock_user)
    await session.commit()
    weekday = _today().strftime("%A")
    text = f"Remind me to check the scholarship bulletin board on {weekday}."
    await _voice_capture(session, mock_user, text, captured_at=_now())
    await read_batch(session, obligation(
        text, "Check scholarship bulletin board", f"on {weekday}"))
    records = list((await session.execute(select(Commitment))).scalars())
    assert len(records) == 1
    assert records[0].data["due_date"] == _today().isoformat()

    # Done that day; the same note restated two days later is the same
    # obligation echoed, not a silent new one a week out.
    records[0].status = "completed"
    records[0].completed_at = _now()
    session.add(records[0])
    await session.commit()

    await _voice_capture(
        session, mock_user, text, captured_at=_now() + timedelta(days=2))
    await read_batch(session, obligation(
        text, "Check scholarship bulletin board", f"on {weekday}"))
    records = list((await session.execute(select(Commitment))).scalars())
    assert len(records) == 1, [(r.title, r.data.get("due_date")) for r in records]
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.status == "pending"))).scalars())
    assert pending, "restatement must surface for review, not vanish or duplicate"
    # The review must say what accepting does: this restates work already
    # completed on its due day, and accepting creates a NEW occurrence a
    # week out — not a silent +7d duplicate (sim persona accepted blind).
    summary = "\n".join(item.summary or "" for item in pending)
    new_due = _today() + timedelta(days=7)
    assert "already completed" in summary, summary
    assert _today().isoformat() in summary, summary
    assert new_due.isoformat() in summary, summary
