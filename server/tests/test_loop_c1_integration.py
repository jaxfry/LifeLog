"""Cycle-1 integration: overlapping lane semantics stay coherent.

Far-future bulk blockers came from two lanes: c1-ocr blocks photo/scan
obligations >120d past capture (misread month), c1-adv blocks any
obligation >365d from today (far-year typo). Integration keeps both
tiers: the stricter photo rule must not leak onto other sources, and
the bulk rule must still catch non-photo far-year dates.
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
    quote = f"Lab report due {_phrase(days)}"
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.99,
        data={
            "quote": quote, "grounding_exact": True,
            "observed_at": now.isoformat(), "timezone": ZONE,
            "capture_id": str(capture.id), "observation_kind": "commitment",
            "proposed_action": {
                "title": "Lab report", "context": "Physics",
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
    # Photo at 200d: stricter capture-relative tier only.
    preview = await _preview_for(session, mock_user, kind="photo", days=200)
    assert preview["confident"] is False
    assert "far_future" in preview["blockers"]
    assert "far_future_date" not in preview["blockers"]

    # Non-photo at 200d: neither tier fires; stays bulk-acceptable.
    preview = await _preview_for(session, mock_user, kind="note", days=200)
    assert "far_future" not in preview["blockers"], preview
    assert "far_future_date" not in preview["blockers"], preview
    assert preview["confident"] is True, preview

    # Non-photo at 400d: bulk far-year tier only.
    preview = await _preview_for(session, mock_user, kind="note", days=400)
    assert preview["confident"] is False
    assert "far_future_date" in preview["blockers"]
    assert "far_future" not in preview["blockers"]

    # Photo at 400d: both tiers, one shared flag.
    preview = await _preview_for(session, mock_user, kind="photo", days=400)
    assert preview["confident"] is False
    assert "far_future" in preview["blockers"]
    assert "far_future_date" in preview["blockers"]
    assert preview["flags"].count("far_future") == 1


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
