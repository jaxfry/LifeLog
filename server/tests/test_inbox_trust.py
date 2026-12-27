"""Inbox trust surface: preview before accept, correction at accept, bulk, undo/edit.

Synthetic claims only. Dates are relative to the run day so the past-date
flag stays deterministic whenever the suite runs.
"""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact
from app.models.claims import MemoryClaim
from app.models.context import ReviewDecision, ReviewItem
from app.models.files import Commitment, FileAttachment, Notification

ZONE = "America/Vancouver"


def _today():
    return datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date()


def _phrase(day) -> str:
    return f"due {day.strftime('%B')} {day.day}, {day.year}"


async def seed_obligation(
    session: AsyncSession,
    user: User,
    *,
    title: str,
    due_expression: str | None,
    confidence: float | None = 0.95,
    context: str | None = "Physics",
    with_photo: bool = True,
) -> ReviewItem:
    now = datetime.now(UTC).replace(tzinfo=None)
    capture = Capture(
        user_id=user.id, kind="photo", status="ready", captured_at=now, timezone=ZONE,
    )
    session.add(capture)
    await session.flush()
    if with_photo:
        attachment = FileAttachment(
            owner_user_id=user.id, filename="board.png", stored_path="board.png",
            mime_type="image/png", content_hash=uuid.uuid4().hex,
        )
        session.add(attachment)
        await session.flush()
        session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id, role="original"))
    quote = f"{title} {due_expression}." if due_expression else f"{title}."
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=confidence,
        data={
            "quote": quote, "grounding_exact": True, "observed_at": now.isoformat(),
            "timezone": ZONE, "capture_id": str(capture.id),
            "proposed_action": {
                "title": title, "context": context, "intent": "obligation",
                "operation": "track", "due_expression": due_expression,
                "deadline_quote": quote if due_expression else None,
            },
        },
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


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbox_preview_shows_parsed_date_phrase_confidence_and_photo(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = _today() + timedelta(days=14)
    item = await seed_obligation(session, mock_user, title="Physics problem set 7",
                                 due_expression=_phrase(due))
    ambiguous = await seed_obligation(session, mock_user, title="English essay",
                                      due_expression="due 1/9", context="English")
    past = await seed_obligation(session, mock_user, title="Quiz corrections",
                                 due_expression=_phrase(_today() - timedelta(days=2)))
    unresolved = await seed_obligation(session, mock_user, title="Lab report",
                                       due_expression="due after the break")

    response = await async_client.get("/api/v1/inbox")
    assert response.status_code == 200, response.text
    # BW: commitment asks present as one digest card; expand it to
    # inspect member previews (already charged as one card).
    cards = response.json()
    assert len(cards) == 1
    batch = cards[0]["payload"]["digest_card"]["batch_id"]
    expanded = await async_client.get(
        "/api/v1/inbox", params={"digest_batch_id": batch})
    by_id = {row["id"]: row for row in expanded.json()}

    preview = by_id[str(item.id)]["obligation"]
    assert preview["title"] == "Physics problem set 7"
    assert preview["context"] == "Physics"
    assert preview["due_phrase"] == _phrase(due)
    assert preview["due_date"] == due.isoformat()
    assert preview["due_at"] is None
    assert preview["date_status"] == "resolved"
    assert preview["date_precision"] == "date"
    assert preview["flags"] == []
    assert preview["confidence"] == 0.95
    assert preview["capture_id"] == str(item.capture_id)
    assert preview["capture_kind"] == "photo"
    assert preview["photo_file_id"]
    assert preview["photo_download_path"] == f"/api/v1/files/{preview['photo_file_id']}/download"
    assert preview["timezone"] == ZONE
    assert preview["confident"] is True
    assert preview["blockers"] == []

    amb = by_id[str(ambiguous.id)]["obligation"]
    assert amb["date_status"] == "ambiguous"
    assert "ambiguous" in amb["flags"] and "ambiguous_numeric" in amb["flags"]
    # Provisional reading is shown (it is what accept would store), with
    # every candidate — never presented as settled, never bulk-accepted.
    assert amb["due_date"] in amb["date_candidates"] and len(amb["date_candidates"]) == 2
    assert amb["confident"] is False and "ambiguous_date" in amb["blockers"]

    old = by_id[str(past.id)]["obligation"]
    assert old["due_date"] == (_today() - timedelta(days=2)).isoformat()
    assert old["date_status"] == "past"
    assert "past" in old["flags"] and "past_date" in old["blockers"]
    assert old["confident"] is False

    un = by_id[str(unresolved.id)]["obligation"]
    assert un["date_status"] == "unknown" and un["due_date"] is None
    assert "unresolved" in un["flags"] and "unresolved_date" in un["blockers"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accept_with_due_date_correction_applies_and_audits(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    extracted = _today() + timedelta(days=14)
    corrected = _today() + timedelta(days=21)
    item = await seed_obligation(session, mock_user, title="Physics problem set 7",
                                 due_expression=_phrase(extracted))
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision",
        json={"decision": "accept",
              "value": {"due_date": corrected.isoformat(), "title": "Physics PS7 (corrected)"}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "accepted"
    assert body["payload"]["correction"]["due_date"] == corrected.isoformat()
    assert body["payload"]["correction"]["original"]["due_date"] == extracted.isoformat()
    assert body["payload"]["correction"]["original"]["due_phrase"] == _phrase(extracted)

    commitment = (await session.execute(select(Commitment))).scalars().one()
    assert commitment.title == "Physics PS7 (corrected)"
    assert commitment.due_at is None
    assert commitment.data["due_date"] == corrected.isoformat()
    assert commitment.data["user_correction"]["original"]["title"] == "Physics problem set 7"
    assert commitment.data["original_due_phrase"] == _phrase(extracted)

    decision = (await session.execute(select(ReviewDecision))).scalars().one()
    assert decision.value["due_date"] == corrected.isoformat()

    # Reminder follows the corrected date, not the extracted one.
    notices = (await async_client.get("/api/v1/notifications/schedule")).json()
    # AJ lead+main pair for source obligations; main is last.
    assert [n["kind"] for n in notices] == ["commitment_lead", "commitment_due"]
    scheduled_local = datetime.fromisoformat(notices[-1]["scheduled_for"]).astimezone(ZoneInfo(ZONE))
    assert scheduled_local.date() <= corrected
    assert scheduled_local.date() != extracted or corrected == extracted


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accept_correction_can_supply_date_for_unresolved_item(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    corrected = _today() + timedelta(days=9)
    item = await seed_obligation(session, mock_user, title="English essay",
                                 due_expression="due 1/9", context="English")
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision",
        json={"decision": "accept", "value": {"due_date": corrected.isoformat()}},
    )
    assert response.status_code == 200, response.text
    commitment = (await session.execute(select(Commitment))).scalars().one()
    assert commitment.data["due_date"] == corrected.isoformat()
    # Audit keeps the provisional ambiguous reading the user overrode, and
    # the corrected date carries no stale ambiguity flags.
    assert commitment.data["user_correction"]["original"]["due_date"] is not None
    assert commitment.data["date_status"] == "resolved"
    assert commitment.data["date_flags"] == [] and commitment.data["date_needs_review"] is False
    notices = (await async_client.get("/api/v1/notifications/schedule")).json()
    assert [n["kind"] for n in notices] == ["commitment_lead", "commitment_due"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accept_rejects_invalid_or_unknown_corrections_loudly(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    item = await seed_obligation(session, mock_user, title="Physics problem set 7",
                                 due_expression=_phrase(_today() + timedelta(days=14)))
    for value in (
        {"due_date": "2027-13-40"},
        {"due_date": "next Friday"},
        {"due_dat": "2027-01-09"},
        {"due_date": "2027-01-09", "due_at": "2027-01-09T15:00:00Z"},
        {"title": "   "},
        {"deadline_timezone": "Mars/Olympus"},
    ):
        response = await async_client.post(
            f"/api/v1/inbox/{item.id}/decision",
            json={"decision": "accept", "value": value},
        )
        assert response.status_code == 409, (value, response.text)
    # Nothing was silently accepted along the way.
    inbox = (await async_client.get("/api/v1/inbox")).json()
    assert [row["id"] for row in inbox] == [str(item.id)]
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_accept_only_confident_items_and_reports_the_rest(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    good_a = await seed_obligation(session, mock_user, title="Physics problem set 7",
                                   due_expression=_phrase(_today() + timedelta(days=14)))
    good_b = await seed_obligation(session, mock_user, title="Chemistry lab report",
                                   due_expression=_phrase(_today() + timedelta(days=7)),
                                   context="Chemistry")
    ambiguous = await seed_obligation(session, mock_user, title="English essay",
                                      due_expression="due 1/9", context="English")
    past = await seed_obligation(session, mock_user, title="Quiz corrections",
                                 due_expression=_phrase(_today() - timedelta(days=2)))
    low = await seed_obligation(session, mock_user, title="History reading",
                                due_expression=_phrase(_today() + timedelta(days=5)),
                                confidence=0.5, context="History")
    undated = await seed_obligation(session, mock_user, title="Send the draft",
                                    due_expression=None, context=None)

    response = await async_client.post("/api/v1/inbox/bulk-accept", json={})
    assert response.status_code == 200, response.text
    body = response.json()
    accepted_ids = {row["item_id"] for row in body["accepted"]}
    assert accepted_ids == {str(good_a.id), str(good_b.id)}
    assert all(row["commitment_id"] and row["due_date"] for row in body["accepted"])
    skipped = {row["item_id"]: row["reasons"] for row in body["skipped"]}
    assert "ambiguous_date" in skipped[str(ambiguous.id)]
    assert "past_date" in skipped[str(past.id)]
    assert "low_confidence" in skipped[str(low.id)]
    assert "no_due_date" in skipped[str(undated.id)]
    assert body["failed"] == []

    # Skipped items are still pending (BW: as members of the one digest
    # card); accepted ones are gone from the inbox.
    cards = (await async_client.get("/api/v1/inbox")).json()
    assert len(cards) == 1
    pending = set(cards[0]["payload"]["digest_card"]["member_ids"])
    assert pending == {str(ambiguous.id), str(past.id), str(low.id), str(undated.id)}
    commitments = (await session.execute(select(Commitment))).scalars().all()
    assert {c.title for c in commitments} == {"Physics problem set 7", "Chemistry lab report"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_accept_with_explicit_ids_never_accepts_unconfident(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    ambiguous = await seed_obligation(session, mock_user, title="English essay",
                                      due_expression="due 1/9", context="English")
    response = await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"item_ids": [str(ambiguous.id), str(uuid.uuid4())]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["accepted"] == []
    reasons = {row["item_id"]: row["reasons"] for row in body["skipped"]}
    assert "ambiguous_date" in reasons[str(ambiguous.id)]
    assert "not_found" in list(reasons.values())[1] or any(
        "not_found" in r for r in reasons.values()
    )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_accepted_obligation_date_can_be_edited_and_undone_without_deleting_capture(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    due = _today() + timedelta(days=14)
    moved = _today() + timedelta(days=28)
    item = await seed_obligation(session, mock_user, title="Physics problem set 7",
                                 due_expression=_phrase(due))
    sibling = await seed_obligation(session, mock_user, title="Chemistry lab report",
                                    due_expression=_phrase(due), context="Chemistry")
    for target in (item, sibling):
        result = await async_client.post(
            f"/api/v1/inbox/{target.id}/decision", json={"decision": "accept"},
        )
        assert result.status_code == 200, result.text
    commitments = {
        c.title: c for c in (await session.execute(select(Commitment))).scalars().all()
    }
    physics = commitments["Physics problem set 7"]

    patched = await async_client.patch(
        f"/api/v1/commitments/{physics.id}", json={"due_date": moved.isoformat()},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["data"]["due_date"] == moved.isoformat()
    assert patched.json()["due_at"] is None
    history = patched.json()["data"].get("due_history") or []
    assert history and history[-1]["due_date"] == due.isoformat()

    bad = await async_client.patch(
        f"/api/v1/commitments/{physics.id}", json={"due_date": "2027-02-30"},
    )
    assert bad.status_code in (400, 422), bad.text
    both = await async_client.patch(
        f"/api/v1/commitments/{physics.id}",
        json={"due_date": moved.isoformat(), "due_at": "2027-01-09T15:00:00Z"},
    )
    assert both.status_code in (400, 422), both.text

    # Undo = cancel the one obligation; capture and sibling survive.
    undone = await async_client.patch(
        f"/api/v1/commitments/{physics.id}", json={"status": "cancelled"},
    )
    assert undone.status_code == 200, undone.text
    capture = await session.get(Capture, item.capture_id)
    assert capture is not None
    notices = (await session.execute(
        select(Notification).where(Notification.status == "pending")
    )).scalars().all()
    assert {n.commitment_id for n in notices} == {commitments["Chemistry lab report"].id}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bulk_accept_isolates_per_item_failures(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    # Two existing planned tasks with the extracted title make the match
    # ambiguous: bulk must skip it up front (never attempt-and-fail), and
    # the neighbouring confident item must still be accepted.
    for _ in range(2):
        session.add(Commitment(owner_user_id=mock_user.id, title="Physics problem set 7",
                               status="planned", data={}))
    await session.commit()
    blocked = await seed_obligation(session, mock_user, title="Physics problem set 7",
                                    due_expression=_phrase(_today() + timedelta(days=14)))
    good = await seed_obligation(session, mock_user, title="Chemistry lab report",
                                 due_expression=_phrase(_today() + timedelta(days=7)),
                                 context="Chemistry")
    response = await async_client.post("/api/v1/inbox/bulk-accept", json={})
    assert response.status_code == 200, response.text
    body = response.json()
    assert [row["item_id"] for row in body["accepted"]] == [str(good.id)]
    assert body["failed"] == []
    assert [(row["item_id"], row["reasons"]) for row in body["skipped"]] == [
        (str(blocked.id), ["ambiguous_match"])]
    pending = {row["id"] for row in (await async_client.get("/api/v1/inbox")).json()}
    assert pending == {str(blocked.id)}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_correction_applies_to_existing_matched_commitment(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    extracted = _today() + timedelta(days=14)
    corrected = _today() + timedelta(days=21)
    existing = Commitment(
        owner_user_id=mock_user.id, title="Physics problem set 7", status="planned",
        data={"due_date": extracted.isoformat(), "date_precision": "date",
              "deadline_timezone": ZONE},
    )
    session.add(existing)
    await session.commit()
    item = await seed_obligation(session, mock_user, title="Physics problem set 7",
                                 due_expression=_phrase(extracted))
    response = await async_client.post(
        f"/api/v1/inbox/{item.id}/decision",
        json={"decision": "accept", "value": {"due_date": corrected.isoformat()}},
    )
    assert response.status_code == 200, response.text
    await session.refresh(existing)
    assert existing.data["due_date"] == corrected.isoformat()
    assert existing.data["user_correction"]["original"]["due_date"] == extracted.isoformat()
    assert existing.data["due_history"][-1]["due_date"] == extracted.isoformat()
    notices = (await async_client.get("/api/v1/notifications/schedule")).json()
    # Existing matched work was not source-activated: single alert.
    assert len(notices) == 1 and notices[0]["commitment_id"] == str(existing.id)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_weekday_conflict_preview_shows_candidates_and_bulk_skips(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    # Weekday token deliberately disagrees with the month/day reading.
    due = _today() + timedelta(days=14)
    wrong_weekday = (due + timedelta(days=1)).strftime("%a")
    phrase = f"due {wrong_weekday} {due.strftime('%B')} {due.day}, {due.year}"
    item = await seed_obligation(session, mock_user, title="Physics problem set 8",
                                 due_expression=phrase)
    preview = (await async_client.get("/api/v1/inbox")).json()[0]["obligation"]
    assert preview["date_status"] == "conflict"
    assert preview["due_date"] is None and preview["due_at"] is None
    assert due.isoformat() in preview["date_candidates"]
    assert "weekday_conflict" in preview["flags"]
    assert preview["confident"] is False and "date_conflict" in preview["blockers"]

    body = (await async_client.post("/api/v1/inbox/bulk-accept", json={})).json()
    assert body["accepted"] == []
    assert body["skipped"] == [{"item_id": str(item.id), "reasons": body["skipped"][0]["reasons"]}]
    assert "date_conflict" in body["skipped"][0]["reasons"]
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_capture_failure_item_has_no_obligation_preview_and_bulk_skips_it(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    failure = ReviewItem(
        user_id=mock_user.id, kind="capture_processing_failure",
        source_type="capture_failure", source_id=uuid.uuid4(),
        title="Couldn't read this photo — retake or type it in",
        summary="Vision model is not configured.",
        payload={"stage": "content_extraction"}, consequential=True,
        choices=[{"id": "retry", "label": "Retry"},
                 {"id": "manual_entry", "label": "Type it in"},
                 {"id": "dismiss", "label": "Dismiss"}],
    )
    session.add(failure)
    await session.commit()

    rows = (await async_client.get("/api/v1/inbox")).json()
    assert [row["obligation"] for row in rows] == [None]

    body = (await async_client.post(
        "/api/v1/inbox/bulk-accept", json={"item_ids": [str(failure.id)]},
    )).json()
    assert body["accepted"] == [] and body["failed"] == []
    assert body["skipped"] == [{"item_id": str(failure.id),
                                "reasons": ["not_source_obligation"]}]
    # Still pending for retry/manual entry; bulk never decides it.
    pending = {row["id"] for row in (await async_client.get("/api/v1/inbox")).json()}
    assert pending == {str(failure.id)}
