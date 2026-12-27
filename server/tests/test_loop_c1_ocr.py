"""Cycle-1 lane A regressions: silent OCR/reader failures must surface.

Each test mirrors a c1-ocr-llm.md repro (L09/L13/L15/L16, V02/V21, F02/F04):
fuzzy or intent-misclassified claims, abstention on photo/document scopes,
per-line coverage, deadline/title binding, far-future and range dates,
board shorthand in the local-OCR fallback, provider-down retry visibility.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, ProcessingJob
from app.models.claims import MemoryClaim
from app.models.context import ReviewItem
from app.models.evidence import EvidenceDocument

ZONE = "America/Vancouver"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _phrase(days: int) -> str:
    day = datetime.now(UTC).astimezone(ZoneInfo(ZONE)).date() + timedelta(days=days)
    return f"{day.strftime('%B')} {day.day}, {day.year}"


async def _capture(session: AsyncSession, user: User, *, kind: str = "photo",
                   text: str | None = None) -> Capture:
    capture = Capture(user_id=user.id, kind=kind, status="ready",
                      captured_at=_now(), timezone=ZONE, text_content=text)
    session.add(capture)
    await session.flush()
    return capture


async def _claim(session: AsyncSession, user: User, capture: Capture, *,
                 quote: str, title: str, due: str | None,
                 deadline_quote: str | None = None, intent: str = "obligation",
                 grounding_exact: bool = True) -> MemoryClaim:
    claim = MemoryClaim(
        owner_user_id=user.id, kind="commitment", predicate="obligation",
        extractor="test", extraction_version=1, ontology_version="test",
        derivation_key=uuid.uuid4().hex, conclusion_confidence=0.99,
        data={
            "quote": quote, "grounding_exact": grounding_exact,
            "observed_at": _now().isoformat(), "timezone": ZONE,
            "capture_id": str(capture.id), "observation_kind": "commitment",
            "proposed_action": {
                "title": title, "context": "Physics", "intent": intent,
                "operation": "track", "due_expression": due,
                "deadline_quote": deadline_quote if deadline_quote is not None else quote,
            },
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


# --- fuzzy / intent-misclassified claims surface, bulk-blocked ---------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_fuzzy_grounded_claim_surfaces_flagged_not_vanishing(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    quote = f"Problem set 7 due {_phrase(14)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="Problem set 7", due=_phrase(14),
                         grounding_exact=False)
    item = await _surface(session, mock_user, capture, claim)
    assert item is not None and item.status == "pending"
    preview = await _preview(session, item)
    assert preview["confident"] is False
    assert "ungrounded" in preview["blockers"]
    # The user can still accept it deliberately; bulk cannot.
    from app.services.inbox import bulk_accept_confident, decide_review_item

    result = await bulk_accept_confident(session, user_id=mock_user.id)
    assert result["accepted"] == []
    await decide_review_item(session, item, "accept", {})
    assert item.status == "accepted"
    assert (item.payload or {}).get("commitment_id")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_future_obligation_misclassified_completed_surfaces(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    quote = f"Lab report due {_phrase(14)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="Lab report", due=_phrase(14), intent="completed")
    item = await _surface(session, mock_user, capture, claim)
    assert item is not None and item.status == "pending"
    preview = await _preview(session, item)
    assert preview["confident"] is False
    assert "intent_misclassified" in preview["blockers"]
    from app.services.inbox import decide_review_item

    await decide_review_item(session, item, "accept", {})
    assert item.status == "accepted"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_past_completed_work_stays_quiet(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    quote = f"Lab 3 handed in {_phrase(-2)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="Lab 3", due=_phrase(-2), intent="completed")
    assert await _surface(session, mock_user, capture, claim) is None


# --- deadline binding + title grounding --------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_cross_line_deadline_swap_is_bulk_blocked(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    claim = await _claim(
        session, mock_user, capture,
        quote=f"Problem set 7 due {_phrase(7)}", title="Problem set 7",
        due=_phrase(21), deadline_quote=f"Lab report due {_phrase(21)}")
    item = await _surface(session, mock_user, capture, claim)
    preview = await _preview(session, item)
    assert preview["confident"] is False
    assert "deadline_unbound" in preview["blockers"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_hallucinated_title_mints_no_card(
    session: AsyncSession, mock_user: User,
) -> None:
    # FK (c33): bulk-blocking was not enough -- a single accept
    # committed the invented title. Title tokens must cite the span
    # at mint; a wholly unevidenced title mints no card at all.
    capture = await _capture(session, mock_user)
    claim = await _claim(
        session, mock_user, capture, quote=f"PHYS 12 board, {_phrase(14)}",
        title="Physics final exam", due=_phrase(14))
    assert await _surface(session, mock_user, capture, claim) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_bound_deadline_and_grounded_title_stay_confident(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    quote = f"Problem set 7 due {_phrase(14)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="Problem set 7", due=_phrase(14))
    item = await _surface(session, mock_user, capture, claim)
    preview = await _preview(session, item)
    assert preview["confident"] is True, preview


# --- far-future + range -------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_far_future_photo_date_is_flagged_not_blocked(
    session: AsyncSession, mock_user: User,
) -> None:
    capture = await _capture(session, mock_user)
    quote = f"Lab report due {_phrase(200)}"
    claim = await _claim(session, mock_user, capture, quote=quote,
                         title="Lab report", due=_phrase(200))
    item = await _surface(session, mock_user, capture, claim)
    preview = await _preview(session, item)
    # Audit D7: flag, never bulk-block.
    assert "far_future" in preview["flags"]
    assert "far_future" not in preview["blockers"]
    assert preview["confident"] is True, preview


@pytest.mark.unit
def test_date_range_is_ambiguous_not_first_day() -> None:
    from app.services.date_phrases import resolve_obligation_deadline_detailed

    anchor = datetime(2027, 1, 4, 18, 0)
    result = resolve_obligation_deadline_detailed(
        "Jan 12-14", observed_at=anchor, timezone_name=ZONE)
    assert result.status == "ambiguous"
    assert "date_range" in result.flags
    assert set(result.candidates) == {"2027-01-12", "2027-01-14"}
    result = resolve_obligation_deadline_detailed(
        "Jan 12 to Jan 14", observed_at=anchor, timezone_name=ZONE)
    assert result.status == "ambiguous"
    assert set(result.candidates) == {"2027-01-12", "2027-01-14"}


@pytest.mark.unit
def test_shorthand_and_char_class_normalization() -> None:
    from app.services.date_phrases import resolve_obligation_deadline_detailed

    anchor = datetime(2027, 1, 4, 18, 0)  # Mon 10:00 Vancouver
    assert resolve_obligation_deadline_detailed(
        "tmrw", observed_at=anchor, timezone_name=ZONE).due_date == "2027-01-05"
    assert resolve_obligation_deadline_detailed(
        "EOD", observed_at=anchor, timezone_name=ZONE).due_date == "2027-01-04"
    assert resolve_obligation_deadline_detailed(
        "end of day", observed_at=anchor, timezone_name=ZONE).due_date == "2027-01-04"
    # Weekday carries EOD: Fri EOD from Monday is Friday, not a conflict.
    assert resolve_obligation_deadline_detailed(
        "Fri EOD", observed_at=anchor, timezone_name=ZONE).due_date == "2027-01-08"
    # Reader normalization of a char-class misread is grounded, flagged.
    result = resolve_obligation_deadline_detailed(
        "Jan l5", observed_at=anchor, timezone_name=ZONE,
        normalized_phrase="January 15")
    assert result.due_date == "2027-01-15"
    assert "model_normalized" in result.flags


# --- shorthand in dated_lines / obligation_like -------------------------------

@pytest.mark.unit
def test_dated_lines_shorthand_at_time_and_quiz_on() -> None:
    from app.services.local_ocr import dated_lines

    anchor = datetime(2027, 1, 4, 18, 0)
    items = dated_lines("\n".join([
        "hwk q.1-10 due tmrw",
        "UBC application due Jan 15 @ 11:59pm",
        "Quiz on Jan 11",
        "Essay draft due EOD",
        "Lab report due Jan 12-14",
        "Movie night on Friday",
        "Essay draft due Jan l5",
    ]), anchor, ZONE)
    titles = [title for _quote, title, _due in items]
    assert "hwk q.1-10" in titles
    assert "UBC application" in titles
    assert "Quiz" in titles
    assert "Essay draft" in titles
    assert "Lab report" in titles
    assert "Movie night" not in titles
    assert ("Essay draft due Jan l5", "Essay draft", "due Jan l5") in items


@pytest.mark.unit
def test_obligation_like_shorthand() -> None:
    from app.services.abstention import obligation_like

    assert obligation_like("hwk q.1-10 due tmrw")
    assert obligation_like("Quiz on Jan 11")
    assert obligation_like("Essay due EOD")
    assert not obligation_like("Physics final is on Friday, good luck everyone")
    assert not obligation_like("The final exam schedule for Friday is posted")


# --- abstention for evidence_document / photo scopes --------------------------

@pytest.mark.asyncio
@pytest.mark.integration
async def test_abstention_fires_for_evidence_document_scope(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.abstention import surface_abstention_for_scope

    capture = await _capture(session, mock_user)  # photo: no text_content
    document = EvidenceDocument(
        owner_user_id=mock_user.id, capture_id=capture.id, kind="transcript",
        full_text="Problem set 7 due Jan 8", source_content_hash=uuid.uuid4().hex,
        parser="vision", parser_version="1", derivation_key=uuid.uuid4().hex)
    session.add(document)
    await session.flush()
    scope = SimpleNamespace(
        owner_user_id=mock_user.id,
        source_refs=[{"type": "evidence_document", "id": str(document.id)}])
    items = await surface_abstention_for_scope(
        session, scope, tracked_by_capture={},
        text_by_capture={capture.id: "Problem set 7 due Jan 8"})
    assert len(items) == 1
    assert items[0].kind == "reader_abstention"
    assert items[0].capture_id == capture.id
    assert items[0].status == "pending"


# --- per-line coverage ---------------------------------------------------------

@pytest.mark.unit
def test_uncovered_lines_omission_merge_and_header() -> None:
    from app.services.abstention import uncovered_obligation_lines

    text = "PHYS 12\nProblem set 7 due Jan 8\nLab report due Jan 14"
    # Omission: only one proposal.
    uncovered = uncovered_obligation_lines(text, [
        {"title": "Problem set 7", "quote": "Problem set 7 due Jan 8"}])
    assert uncovered == ["Lab report due Jan 14"]
    # Merge with spanning quote: one proposal covers at most one line.
    uncovered = uncovered_obligation_lines(text, [
        {"title": "Problem set 7",
         "quote": "Problem set 7 due Jan 8\nLab report due Jan 14"}])
    assert uncovered == ["Lab report due Jan 14"]
    # Hallucinated title on a verbatim quote covers nothing either.
    uncovered = uncovered_obligation_lines(text, [
        {"title": "Physics final exam", "quote": "Problem set 7 due Jan 8",
         "due_expression": "Jan 8"}])
    assert uncovered == ["Problem set 7 due Jan 8", "Lab report due Jan 14"]
    # Hallucinated title on header quote covers nothing.
    uncovered = uncovered_obligation_lines(text, [
        {"title": "Physics final exam", "quote": "PHYS 12"}])
    assert uncovered == ["Problem set 7 due Jan 8", "Lab report due Jan 14"]
    # Both proposed: quiet.
    assert uncovered_obligation_lines(text, [
        {"title": "Problem set 7", "quote": "Problem set 7 due Jan 8"},
        {"title": "Lab report", "quote": "Lab report due Jan 14"},
    ]) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_coverage_hint_surfaces_uncovered_line(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.abstention import surface_coverage_hint

    capture = await _capture(session, mock_user)
    item = await surface_coverage_hint(
        session, capture,
        text="Problem set 7 due Jan 8\nLab report due Jan 14",
        proposals=[{"title": "Problem set 7", "quote": "Problem set 7 due Jan 8"}])
    assert item is not None and item.status == "pending"
    assert (item.payload or {}).get("uncovered_lines") == ["Lab report due Jan 14"]
    assert "Lab report due Jan 14" in (item.summary or "")
    # Fully covered later: hint resolves instead of lingering.
    resolved = await surface_coverage_hint(
        session, capture,
        text="Problem set 7 due Jan 8\nLab report due Jan 14",
        proposals=[
            {"title": "Problem set 7", "quote": "Problem set 7 due Jan 8"},
            {"title": "Lab report", "quote": "Lab report due Jan 14"},
        ])
    assert resolved is None or resolved.status != "pending"


# --- provider-down retrying visibility -----------------------------------------

class ModelProvidersUnavailable(Exception):
    pass


@pytest.mark.asyncio
@pytest.mark.integration
async def test_provider_down_retry_surfaces_retrying_item_and_health(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.capture_failures import processing_health
    from app.services.workflows import retry_processing_job

    capture = await _capture(session, mock_user)
    job = ProcessingJob(
        capture_id=capture.id, target_type="file_attachment",
        target_id=uuid.uuid4(), stage="content_extraction", processor="test",
        status="running", attempts=1, max_attempts=5,
        lease_token=uuid.uuid4())
    session.add(job)
    await session.flush()
    assert await retry_processing_job(
        session, job, job.lease_token, ModelProvidersUnavailable("down"))
    assert job.status == "pending"  # retry scheduled, not terminal
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.capture_id == capture.id,
        ReviewItem.kind == "capture_processing_failure",
    ))).scalars().first()
    assert item is not None and item.status == "pending"
    assert (item.payload or {}).get("state") == "retrying"
    health = await processing_health(session, mock_user.id)
    assert health["retrying_count"] == 1
    assert str(capture.id) in health["retrying_capture_ids"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_retrying_item_resolves_on_successful_stage(
    session: AsyncSession, mock_user: User,
) -> None:
    from app.services.capture_failures import report_capture_failure
    from app.services.jobs import complete_job

    capture = await _capture(session, mock_user)
    item = await report_capture_failure(
        session, capture, stage="content_extraction",
        error=ModelProvidersUnavailable("down"), retrying=True, attempts=1)
    assert item is not None and (item.payload or {}).get("state") == "retrying"
    job = ProcessingJob(
        capture_id=capture.id, target_type="file_attachment",
        target_id=uuid.uuid4(), stage="content_extraction", processor="test",
        status="running", attempts=2, max_attempts=5)
    session.add(job)
    await session.flush()
    await complete_job(session, job)
    assert item.status == "accepted"
