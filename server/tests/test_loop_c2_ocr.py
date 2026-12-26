"""Cycle-2 lane A regressions (loop/c2-ocr.md top fixes).

Cancellation against an accepted commitment surfaces and accept cancels
it + its reminder; PS7-style renames flag near-duplicate/moved instead
of silently duplicating; "next Fri" is ambiguous with both candidates;
French month phrases resolve and ground; semester-scale far dates with
course-outline siblings are flag-not-block; the bulk confidence gate
reads interpretation confidence, not authority-weighted conclusion;
accepting a dated card retires the superseded dateless split card.
"""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification

ZONE = "America/Vancouver"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _phrase(days: int) -> str:
    day = datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date() + timedelta(days=days)
    return f"{day.strftime('%B')} {day.day}, {day.year}"


async def _capture(session: AsyncSession, user: User) -> Capture:
    capture = Capture(user_id=user.id, kind="photo", status="ready",
                      captured_at=_now(), timezone=ZONE)
    session.add(capture)
    await session.flush()
    return capture


async def _claim(session: AsyncSession, user: User, capture: Capture, *,
                 quote: str, title: str, due: str | None,
                 intent: str = "obligation", operation: str = "track",
                 interpretation: float | None = None,
                 conclusion: float = 0.99,
                 normalized: str | None = None) -> MemoryClaim:
    action = {
        "title": title, "context": "Physics", "intent": intent,
        "operation": operation, "due_expression": due,
        "deadline_quote": quote if due else None,
    }
    if normalized:
        action["due_expression_normalized"] = normalized
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=conclusion,
        interpretation_confidence=interpretation,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": _now().isoformat(), "timezone": ZONE,
            "capture_id": str(capture.id), "observation_kind": "commitment",
            "proposed_action": action,
        },
    )
    session.add(claim)
    await session.flush()
    return claim


async def _surface(session: AsyncSession, user: User, capture: Capture,
                   claim: MemoryClaim) -> ReviewItem | None:
    from app.services.inbox import review_source_obligation_claim

    return await review_source_obligation_claim(
        session, owner=user.id, claim=claim, capture_id=capture.id)


async def _preview(session: AsyncSession, item: ReviewItem) -> dict:
    from app.services.inbox import obligation_previews

    return (await obligation_previews(session, [item]))[item.id]


async def _accepted(session: AsyncSession, user: User, *, title: str,
                    days: int = 10) -> Commitment:
    from app.services.inbox import decide_review_item

    capture = await _capture(session, user)
    quote = f"{title} due {_phrase(days)}"
    claim = await _claim(session, user, capture, quote=quote, title=title,
                         due=_phrase(days))
    item = await _surface(session, user, capture, claim)
    assert item is not None
    await decide_review_item(session, item, "accept", {})
    record = await session.get(
        Commitment, uuid.UUID(str(item.payload["commitment_id"])))
    assert record is not None and record.status == "planned"
    return record


# --- French + next-weekday (unit) -------------------------------------------

@pytest.mark.unit
def test_french_month_phrases_resolve_and_ground() -> None:
    from app.services.date_phrases import (
        normalized_is_grounded,
        resolve_obligation_deadline_detailed,
    )

    jan4 = datetime(2027, 1, 4, 18, 0)
    sep8 = datetime(2026, 9, 8, 17, 0)
    cases = [
        ("15 janv.", jan4, "2027-01-15", "January 15"),
        ("8 févr.", jan4, "2027-02-08", "February 8"),
        ("12 sept.", sep8, "2026-09-12", "September 12"),
        ("5 oct.", sep8, "2026-10-05", "October 5"),
        ("20 déc.", sep8, "2026-12-20", "December 20"),
        ("12 mars", jan4, "2027-03-12", "March 12"),
        ("3 mai", jan4, "2027-05-03", "May 3"),
        ("15 juin", jan4, "2027-06-15", "June 15"),
        ("vendredi 22 janv.", jan4, "2027-01-22", None),
        ("1er mai", jan4, "2027-05-01", None),
    ]
    for phrase, anchor, expected, normalized in cases:
        result = resolve_obligation_deadline_detailed(
            phrase, observed_at=anchor, timezone_name=ZONE,
            normalized_phrase=normalized)
        assert result.status == "resolved", (phrase, result)
        assert result.due_date == expected, (phrase, result)
        if normalized:
            assert normalized_is_grounded(phrase, normalized), phrase


@pytest.mark.unit
def test_next_weekday_ambiguous_with_both_candidates() -> None:
    from app.services.date_phrases import resolve_obligation_deadline_detailed

    monday = datetime(2027, 1, 4, 18, 0)
    result = resolve_obligation_deadline_detailed(
        "next Fri", observed_at=monday, timezone_name=ZONE)
    assert result.status == "ambiguous"
    assert "next_weekday_ambiguous" in result.flags
    assert result.candidates == ("2027-01-08", "2027-01-15")
    assert result.due_date == "2027-01-08"  # provisional: nearer
    # Said on Friday itself, "next Fri" is unambiguously +7.
    friday = datetime(2027, 1, 8, 18, 0)
    result = resolve_obligation_deadline_detailed(
        "next Fri", observed_at=friday, timezone_name=ZONE)
    assert result.status == "resolved" and result.due_date == "2027-01-15"
    # Bare weekday still means the coming occurrence.
    result = resolve_obligation_deadline_detailed(
        "Fri", observed_at=friday, timezone_name=ZONE)
    assert result.status == "resolved" and result.due_date == "2027-01-08"


@pytest.mark.unit
def test_rename_match_initials_and_number() -> None:
    from app.services.commitments import rename_match

    assert rename_match("PS7", "Problem set 7")
    assert rename_match("Problem set 7", "PS 7")
    assert not rename_match("PS8", "Problem set 7")
    assert not rename_match("PS7", "Problem set 8")
    assert not rename_match("Lab report", "Lab report 2")


# --- cancellation surfacing ---------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancellation_surfaces_and_accept_cancels_with_reminder(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.inbox import bulk_accept_confident, decide_review_item

    record = await _accepted(session, mock_user, title="Lab report")
    capture = await _capture(session, mock_user)
    claim = await _claim(
        session, mock_user, capture,
        quote="Lab report CANCELLED - do not hand in", title="Lab report",
        due=None, intent="completed", operation="finished")
    item = await _surface(session, mock_user, capture, claim)
    assert item is not None and item.status == "pending"
    assert (item.payload or {}).get("cancellation", {}).get(
        "commitment_id") == str(record.id)
    preview = await _preview(session, item)
    assert preview["confident"] is False
    assert "cancellation" in preview["flags"]
    # Bulk must never cancel tracked work.
    result = await bulk_accept_confident(session, user_id=mock_user.id)
    assert result["accepted"] == []
    await session.refresh(record)
    assert record.status == "planned"
    # Deliberate accept cancels the commitment and retires its reminder.
    await decide_review_item(session, item, "accept", {})
    await session.refresh(record)
    assert record.status == "cancelled"
    pending_notices = [
        notice for notice in (await session.execute(
            select(Notification).where(
                Notification.commitment_id == record.id))).scalars()
        if notice.status == "pending"
    ]
    assert pending_notices == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cancellation_without_tracked_match_stays_quiet(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    claim = await _claim(
        session, mock_user, capture,
        quote="Field trip CANCELLED", title="Field trip",
        due=None, intent="completed", operation="finished")
    assert await _surface(session, mock_user, capture, claim) is None


# --- rename-tolerant identity -------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_renamed_same_date_flags_possible_duplicate_not_bulk(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.inbox import bulk_accept_confident

    await _accepted(session, mock_user, title="Problem set 7", days=8)
    capture = await _capture(session, mock_user)
    quote = f"PS7 due {_phrase(8)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="PS7", due=_phrase(8))
    item = await _surface(session, mock_user, capture, claim)
    assert item is not None
    preview = await _preview(session, item)
    assert preview["confident"] is False
    assert "possible_duplicate" in preview["blockers"]
    result = await bulk_accept_confident(session, user_id=mock_user.id)
    assert result["accepted"] == []
    commitments = (await session.execute(select(Commitment))).scalars().all()
    assert len(commitments) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_renamed_and_moved_flags_moved_deadline(
    session: AsyncSession, mock_user: User,
) -> None:
    await _accepted(session, mock_user, title="Problem set 7", days=8)
    capture = await _capture(session, mock_user)
    quote = f"PS7 due {_phrase(11)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="PS7", due=_phrase(11))
    item = await _surface(session, mock_user, capture, claim)
    assert item is not None
    preview = await _preview(session, item)
    assert preview["confident"] is False
    assert "possible_duplicate" in preview["blockers"]
    assert "moved_deadline" in preview["flags"]
    assert preview["moved_deadline"]["date_changed"] is True


# --- far-future semester recalibration ----------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_semester_far_date_with_siblings_flag_not_block(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    near_quote = f"Midterm {_phrase(42)}"
    near = await _claim(session, mock_user, capture, quote=near_quote,
                        title="Midterm", due=_phrase(42))
    assert await _surface(session, mock_user, capture, near) is not None
    final_quote = f"Final project due {_phrase(150)}"
    final = await _claim(session, mock_user, capture, quote=final_quote,
                         title="Final project", due=_phrase(150))
    item = await _surface(session, mock_user, capture, final)
    assert item is not None
    preview = await _preview(session, item)
    assert "far_future" in preview["flags"]
    assert "far_future" not in preview["blockers"], preview
    assert preview["confident"] is True, preview


@pytest.mark.asyncio
@pytest.mark.integration
async def test_lone_far_date_and_beyond_semester_flagged_not_blocked(
    session: AsyncSession, mock_user: User,
) -> None:
    # Lone 150d photo date: flagged, not blocked (audit D7).
    capture = await _capture(session, mock_user)
    quote = f"Final project due {_phrase(150)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="Final project", due=_phrase(150))
    item = await _surface(session, mock_user, capture, claim)
    assert item is not None
    preview = await _preview(session, item)
    assert "far_future" in preview["flags"]
    assert "far_future" not in preview["blockers"]
    assert preview["confident"] is True, preview
    # 250d even with a nearer sibling: flagged, not blocked.
    capture = await _capture(session, mock_user)
    near_quote = f"Midterm {_phrase(42)}"
    near = await _claim(session, mock_user, capture, quote=near_quote,
                        title="Midterm", due=_phrase(42))
    assert await _surface(session, mock_user, capture, near) is not None
    far_quote = f"Capstone due {_phrase(250)}"
    far = await _claim(session, mock_user, capture, quote=far_quote,
                       title="Capstone", due=_phrase(250))
    item = await _surface(session, mock_user, capture, far)
    assert item is not None
    preview = await _preview(session, item)
    assert "far_future" in preview["flags"]
    assert "far_future" not in preview["blockers"]
    assert preview["confident"] is True, preview


# --- confidence gate ------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_honest_point_nine_reader_can_bulk_accept(
    session: AsyncSession, mock_user: User,
) -> None:
    # Conclusion = 0.9 x 0.83 authority = 0.747; gate must read the 0.9.
    capture = await _capture(session, mock_user)
    quote = f"Lab report due {_phrase(10)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="Lab report", due=_phrase(10),
                         interpretation=0.9, conclusion=0.747)
    item = await _surface(session, mock_user, capture, claim)
    assert item is not None
    preview = await _preview(session, item)
    assert preview["interpretation_confidence"] == 0.9
    assert "low_confidence" not in preview["blockers"], preview
    assert preview["confident"] is True, preview
    # A genuinely unsure reader still blocks.
    capture = await _capture(session, mock_user)
    quote = f"Essay due {_phrase(10)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="Essay", due=_phrase(10),
                         interpretation=0.7, conclusion=0.581)
    item = await _surface(session, mock_user, capture, claim)
    assert item is not None
    preview = await _preview(session, item)
    assert preview["confident"] is False
    assert "low_confidence" in preview["blockers"]


# --- dateless-card cleanup -------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_dated_accept_retires_superseded_dateless_card(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.inbox import decide_review_item

    capture = await _capture(session, mock_user)
    dateless_claim = await _claim(
        session, mock_user, capture, quote="Lab report due",
        title="Lab report", due=None)
    dateless = await _surface(session, mock_user, capture, dateless_claim)
    assert dateless is not None and dateless.status == "pending"
    # Unrelated dateless card must survive.
    other_claim = await _claim(
        session, mock_user, capture, quote="History essay outline",
        title="History essay outline", due=None)
    other = await _surface(session, mock_user, capture, other_claim)
    assert other is not None

    capture2 = await _capture(session, mock_user)
    quote = f"Lab report due {_phrase(10)}"
    dated_claim = await _claim(session, mock_user, capture2, quote=quote,
                               title="Lab report", due=_phrase(10))
    dated = await _surface(session, mock_user, capture2, dated_claim)
    assert dated is not None
    # The later dated photo already covers the dateless card.
    await session.refresh(dateless)
    assert dateless.status == "dismissed"
    await decide_review_item(session, dated, "accept", {})
    await session.refresh(dateless)
    await session.refresh(other)
    assert dateless.status == "dismissed"
    assert (dateless.payload or {}).get(
        "superseded_reason") == "superseded_by_dated_card"
    assert other.status == "pending"
