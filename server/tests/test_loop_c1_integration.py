"""Cycle-1 integration: overlapping lane semantics stay coherent.

Far-future tiers came from two lanes: c1-ocr flagged photo/scan
obligations >120d past capture (misread month), c1-adv flagged any
obligation >365d from today (far-year typo). Since the anti-hardcode
audit (D7) both tiers are flag-only, never bulk blockers; the tiers
still decide when the flag shows.
"""

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim

ZONE = "America/Vancouver"


def _phrase(days: int) -> str:
    day = datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date() + timedelta(days=days)
    return f"{day.strftime('%B')} {day.day}, {day.year}"


async def _preview_for(session: AsyncSession, user: User, *, kind: str,
                       days: int) -> dict:
    from app.services.inbox import obligation_previews, review_source_obligation_claim

    now = datetime.now(UTC).replace(tzinfo=None)
    capture = Capture(user_id=user.id, kind=kind, status="ready",
                      captured_at=now, timezone=ZONE)
    session.add(capture)
    await session.flush()
    # Distinct title per case: same-title siblings at different dates
    # are a pending_conflict, which would mask the far-future verdict.
    title = f"Lab report {kind} {days}"
    quote = f"{title} due {_phrase(days)}"
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.99,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": now.isoformat(), "timezone": ZONE,
            "capture_id": str(capture.id), "observation_kind": "commitment",
            "proposed_action": {
                "title": title, "context": "Physics",
                "intent": "obligation", "operation": "track",
                "due_expression": _phrase(days), "deadline_quote": quote,
            },
        },
    )
    session.add(claim)
    await session.flush()
    item = await review_source_obligation_claim(
        session, owner=user.id, claim=claim, capture_id=capture.id)
    assert item is not None
    return (await obligation_previews(session, [item]))[item.id]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_far_future_tiers_photo_stricter_than_bulk(
    session: AsyncSession, mock_user: User,
) -> None:
    # Audit D7: far-future is a flag, never a bulk blocker — a visa or
    # lease 8-14 months out is ordinary life. Tiers only decide when
    # the flag shows.
    # Photo at 200d: capture-relative tier flags it; still confident.
    preview = await _preview_for(session, mock_user, kind="photo", days=200)
    assert "far_future" in preview["flags"]
    assert "far_future" not in preview["blockers"]
    assert preview["confident"] is True, preview

    # Non-photo at 200d: neither tier fires.
    preview = await _preview_for(session, mock_user, kind="note", days=200)
    assert "far_future" not in preview["flags"], preview
    assert preview["confident"] is True, preview

    # Non-photo at 400d: today-relative tier flags it; still confident.
    preview = await _preview_for(session, mock_user, kind="note", days=400)
    assert "far_future" in preview["flags"]
    assert "far_future" not in preview["blockers"]
    assert preview["confident"] is True, preview

    # Photo at 400d: both tiers, one shared flag, no blocker.
    preview = await _preview_for(session, mock_user, kind="photo", days=400)
    assert preview["flags"].count("far_future") == 1
    assert "far_future" not in preview["blockers"]
    assert preview["confident"] is True, preview


@pytest.mark.unit
def test_coverage_heuristic_quiet_on_questions_and_others_work() -> None:
    """Integration breakage: coverage hint nagged plain memories.

    Event-classified lines with a due phrase ("Her report is due
    Monday", "Is the lab due tomorrow?") counted as uncovered
    obligations. They are not the owner's owed work; a dropped board
    line still is.
    """
    from app.services.abstention import obligation_like, uncovered_obligation_lines

    assert not obligation_like("Is the lab due tomorrow?")
    assert not obligation_like("Her report is due Monday.")
    assert not obligation_like("Jordan's essay is due Friday.")
    assert not obligation_like("My brother's homework is due tomorrow.")
    assert obligation_like("Lab report due Monday.")
    assert obligation_like("Tomorrow's homework is due Monday.")
    plain = "Her report is due Monday.\nIs the lab due tomorrow?"
    assert uncovered_obligation_lines(plain, []) == []
    board = "Lab report due Monday.\nProblem set 7 due Friday."
    assert uncovered_obligation_lines(board, [{
        "title": "Lab report", "quote": "Lab report due Monday.",
        "due_expression": "Monday",
    }]) == ["Problem set 7 due Friday."]
