"""Cycle-3 fixable silents: L05 merge-span, V07a orphan date, L19
description-span, future fired_at, snooze-after-dismiss, snooze dedupe.

Pins the c3 packs/platform disprover verdicts. Synthetic data only;
dates relative to the run day.
"""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.context import ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Notification
from app.services.abstention import (
    orphan_date_lines,
    surface_coverage_hint,
    uncovered_obligation_lines,
)

ZONE = "America/Vancouver"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _day(offset: int):
    return datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date() + timedelta(days=offset)


def _phrase(day) -> str:
    return f"{day.strftime('%B')} {day.day}, {day.year}"


async def _capture(session: AsyncSession, user: User) -> Capture:
    capture = Capture(user_id=user.id, kind="photo", status="ready",
                      captured_at=_now(), timezone=ZONE)
    session.add(capture)
    await session.flush()
    return capture


async def _card(
    session: AsyncSession, user: User, capture: Capture, *,
    title: str, quote: str, due_expression: str,
    deadline_quote: str | None = None, confidence: float = 0.99,
    claim_data: dict | None = None,
) -> ReviewItem:
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=confidence,
        interpretation_confidence=confidence,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": _now().isoformat(), "timezone": ZONE,
            "capture_id": str(capture.id),
            "proposed_action": {
                "title": title, "context": "Physics", "intent": "obligation",
                "operation": "track", "due_expression": due_expression,
                "deadline_quote": deadline_quote or quote,
            },
            **(claim_data or {}),
        },
    )
    session.add(claim)
    await session.flush()
    item = ReviewItem(
        user_id=user.id, kind="source_obligation", source_type="memory_claim",
        source_id=claim.id, capture_id=capture.id,
        title=f"Track this obligation? {title}", summary=quote,
        payload={"claim_id": str(claim.id)}, consequential=True,
        choices=[{"id": "accept", "label": "Track obligation"}],
    )
    session.add(item)
    await session.commit()
    return item


async def _preview(async_client: AsyncClient, item: ReviewItem) -> dict:
    rows = (await async_client.get("/api/v1/inbox?limit=100")).json()
    return next(row["obligation"] for row in rows if row["id"] == str(item.id))


# --- (2) V07a orphan date line ----------------------------------------------


@pytest.mark.unit
def test_orphan_date_line_v07a_shape() -> None:
    text = "PHYS 12 - V07a\nLab report due Jan 12\nJan 14"
    proposal = {"title": "Lab report", "quote": "Lab report due Jan 12",
                "due_expression": "Jan 12"}
    assert orphan_date_lines(text, [proposal]) == ["Jan 14"]
    assert uncovered_obligation_lines(text, [proposal]) == ["Jan 14"]
    # The date a proposal actually uses is covered, either spelling.
    assert orphan_date_lines(text, [{**proposal, "due_expression": "January 14"}]) == []
    # A bare-date heading over its own obligation is covered.
    heading = "Jan 14\nLab report due Jan 14"
    assert orphan_date_lines(heading, [
        {"title": "Lab report", "quote": "Lab report due Jan 14",
         "due_expression": "Jan 14"}]) == []
    # No obligation context: a lone date note does not nag.
    assert orphan_date_lines("Jan 14", []) == []
    assert orphan_date_lines("Dentist\nJan 14", []) == []
    # Weekday-only residue, covered and uncovered.
    board = "Essay due Fri\nMonday"
    assert orphan_date_lines(board, [
        {"title": "Essay", "quote": "Essay due Fri", "due_expression": "Fri"}]
    ) == ["Monday"]
    assert orphan_date_lines("Essay due Fri\nFriday", [
        {"title": "Essay", "quote": "Essay due Fri", "due_expression": "Fri"}]
    ) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_coverage_hint_surfaces_orphan_date(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    item = await surface_coverage_hint(
        session, capture,
        text="PHYS 12\nLab report due Jan 12\nJan 14",
        proposals=[{"title": "Lab report", "quote": "Lab report due Jan 12",
                    "due_expression": "Jan 12"}])
    assert item is not None and item.status == "pending"
    assert (item.payload or {}).get("uncovered_lines") == ["Jan 14"]


# --- (1) L05 merge-span + coverage-hint bulk block ---------------------------


@pytest.mark.asyncio
@pytest.mark.integration
async def test_merge_span_card_is_bulk_blocked(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    first, second = _day(7), _day(14)
    quote = (f"Problem set 7 due {_phrase(first)}\n"
             f"Lab report due {_phrase(second)}")
    item = await _card(
        session, mock_user, capture, title="Problem set 7 and lab report",
        quote=quote, due_expression=_phrase(second))
    preview = await _preview(async_client, item)
    assert preview["confident"] is False
    assert "merged_span_quote" in preview["blockers"]
    bulk = (await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"capture_id": str(capture.id)})).json()
    assert bulk["accepted"] == []
    assert "merged_span_quote" in bulk["skipped"][0]["reasons"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_coverage_hint_pending_bulk_blocks_sibling_card(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    due = _day(10)
    item = await _card(
        session, mock_user, capture, title="Lab report",
        quote=f"Lab report due {_phrase(due)}", due_expression=_phrase(due))
    assert (await _preview(async_client, item))["confident"] is True
    # The reader demonstrably missed a dated line on this capture: the
    # otherwise-confident sibling must not bulk-accept past the hint.
    hint = await surface_coverage_hint(
        session, capture,
        text=f"Lab report due {_phrase(due)}\nJan 14",
        proposals=[{"title": "Lab report",
                    "quote": f"Lab report due {_phrase(due)}",
                    "due_expression": _phrase(due)}])
    assert hint is not None and hint.status == "pending"
    await session.commit()
    preview = await _preview(async_client, item)
    assert preview["confident"] is False
    assert "coverage_hint_pending" in preview["blockers"]
    bulk = (await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"capture_id": str(capture.id)})).json()
    assert bulk["accepted"] == []
    assert "coverage_hint_pending" in bulk["skipped"][0]["reasons"]


# --- (3) L19 description-derived proposals -----------------------------------


@pytest.mark.asyncio
@pytest.mark.integration
async def test_description_derived_card_flagged_at_any_confidence(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    due = _day(12)
    quote = f"A poster mentions a science fair due {_phrase(due)}"
    stamped = await _card(
        session, mock_user, capture, title="Science fair", quote=quote,
        due_expression=_phrase(due), confidence=0.99,
        claim_data={"evidence_origin": "model_description",
                    "source_parser": "vision_description"})
    preview = await _preview(async_client, stamped)
    assert preview["confident"] is False
    assert "description_derived" in preview["blockers"]
    bulk = (await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"capture_id": str(capture.id)})).json()
    assert bulk["accepted"] == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_description_span_locator_flags_legacy_claim(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    # Already-pending card from before the claim.data stamp existed: the
    # direct evidence span's locator still names the description parser.
    capture = await _capture(session, mock_user)
    due = _day(12)
    quote = f"A poster mentions a science fair due {_phrase(due)}"
    item = await _card(
        session, mock_user, capture, title="Science fair", quote=quote,
        due_expression=_phrase(due), confidence=0.99)
    document = EvidenceDocument(
        owner_user_id=mock_user.id, capture_id=capture.id, kind="image",
        full_text=quote, source_content_hash=uuid.uuid4().hex,
        parser="vision", parser_version="1", derivation_key=uuid.uuid4().hex)
    session.add(document)
    await session.flush()
    span = EvidenceSpan(
        document_id=document.id, sequence=0, text=quote, char_start=0,
        char_end=len(quote), content_hash=uuid.uuid4().hex,
        locator={"parser": "vision_description",
                 "evidence_origin": "model_description"})
    session.add(span)
    await session.flush()
    session.add(ClaimEvidence(claim_id=item.source_id, span_id=span.id, role="direct"))
    await session.commit()
    preview = await _preview(async_client, item)
    assert preview["confident"] is False
    assert "description_derived" in preview["blockers"]


# --- (5) future fired_at / snooze-after-dismiss / snooze dedupe --------------


async def _register(async_client: AsyncClient, client_id: str) -> None:
    response = await async_client.post(
        "/api/v1/notifications/clients/register",
        json={"client_id": client_id, "client_kind": "phone"})
    assert response.status_code == 200, response.text


async def _notice(
    session: AsyncSession, owner: uuid.UUID, *, status: str = "pending",
    scheduled_for: datetime | None = None,
) -> Notification:
    row = Notification(
        owner_user_id=owner, kind="commitment_due", title="Seeded",
        status=status, scheduled_for=scheduled_for or _now() + timedelta(hours=2),
        payload={}, idempotency_key=f"c3-{uuid.uuid4()}")
    session.add(row)
    await session.commit()
    return row


async def _ledger_entry(async_client: AsyncClient, notice_id: uuid.UUID) -> dict:
    ledger = (await async_client.get("/api/v1/notifications/ledger?limit=500")).json()
    return next(row for row in ledger["reminders"] if row["id"] == str(notice_id))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_future_fired_at_flagged_not_closing_ledger(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    notice = await _notice(session, mock_user.id)
    claimed = _now() + timedelta(days=3)
    fired = await async_client.post(
        f"/api/v1/notifications/{notice.id}/fired",
        json={"client_id": "ios-phone-a", "client_kind": "phone",
              "fired_at": claimed.isoformat() + "Z"})
    assert fired.status_code == 200, fired.text
    assert fired.json()["status"] == "pending"
    entry = await _ledger_entry(async_client, notice.id)
    assert entry["state"] != "fired"
    assert entry["fired_at"] is None
    assert entry["future_fired_claim"]["client_id"] == "ios-phone-a"
    assert entry["future_fired_claim"]["clock_skew"] is True
    assert "fired_future_claim" in [e["event"] for e in entry["events"]]
    # A later honest report still closes the ledger.
    honest = await async_client.post(
        f"/api/v1/notifications/{notice.id}/fired",
        json={"client_id": "ios-phone-a", "client_kind": "phone"})
    assert honest.status_code == 200
    entry = await _ledger_entry(async_client, notice.id)
    assert entry["state"] == "fired"
    assert entry["fired_at"] is not None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_skew_within_hour_still_closes_flagged(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    notice = await _notice(session, mock_user.id,
                           scheduled_for=_now() - timedelta(minutes=5))
    claimed = _now() + timedelta(minutes=30)
    fired = await async_client.post(
        f"/api/v1/notifications/{notice.id}/fired",
        json={"client_id": "ios-phone-a", "client_kind": "phone",
              "fired_at": claimed.isoformat() + "Z"})
    assert fired.status_code == 200, fired.text
    entry = await _ledger_entry(async_client, notice.id)
    assert entry["state"] == "fired"
    assert entry["clock_skew"] is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_snooze_after_dismiss_is_409(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    notice = await _notice(session, mock_user.id, status="dismissed",
                           scheduled_for=_now() - timedelta(hours=1))
    refused = await async_client.post(
        f"/api/v1/notifications/{notice.id}/snooze",
        json={"minutes": 10, "client_id": "ios-phone-a", "client_kind": "phone",
              "idempotency_key": "snooze:dismissed:10"})
    assert refused.status_code == 409, refused.text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_snooze_dedupe_window_across_different_keys(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _register(async_client, "ios-phone-a")
    notice = await _notice(session, mock_user.id, status="delivered",
                           scheduled_for=_now() - timedelta(minutes=5))
    first = await async_client.post(
        f"/api/v1/notifications/{notice.id}/snooze",
        json={"minutes": 10, "client_id": "ios-phone-a", "client_kind": "phone",
              "idempotency_key": "snooze:tap:10:111"})
    assert first.status_code == 201, first.text
    # Second tap straddling a second boundary minted a different key:
    # same snooze row back, no duplicate alert.
    second = await async_client.post(
        f"/api/v1/notifications/{notice.id}/snooze",
        json={"minutes": 10, "client_id": "ios-phone-a", "client_kind": "phone",
              "idempotency_key": "snooze:tap:10:112"})
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]
    # A genuinely different snooze length is not deduped away.
    longer = await async_client.post(
        f"/api/v1/notifications/{notice.id}/snooze",
        json={"minutes": 60, "client_id": "ios-phone-a", "client_kind": "phone",
              "idempotency_key": "snooze:tap:60:112"})
    assert longer.status_code == 201, longer.text
    assert longer.json()["id"] != first.json()["id"]
