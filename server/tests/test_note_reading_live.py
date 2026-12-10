"""Opt-in acceptance test for a real, messy voice-style note.

Run with a configured extraction provider:

    LIFELOG_RUN_LIVE_TESTS=1 uv run pytest tests/test_note_reading_live.py -m live -v

This test is skipped by default so ordinary test runs never spend model credits.
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.context import ReviewItem
from app.models.evidence import EvidenceSpan
from app.models.files import Commitment
from app.models.school import AcademicWork  # noqa: F401  (registers school tables for test DB cleanup)
from app.services.intake import interpret_quick_note
from app.services.model_router import ModelRole, model_router
from app.services.note_reading import read_note
from app.services.note_reading_evaluation import evaluate_reading, render_markdown
from app.services.retrieval import retrieve

pytestmark = pytest.mark.live

ACCEPTANCE_NOTE = (
    "Oh, I just remembered that I was thinking about making that satellite antenna "
    "project again, but maybe not until after exams. And I think I said I wanted to "
    "do computer engineering, which I still do, although lately I've been more "
    "interested in cybersecurity. Also, the chemistry lab isn't actually due "
    "tomorrow. I asked my teacher and it's Friday. Oh, and I tried doing homework "
    "right after school yesterday, and that seemed to work better."
)


def _live_ready() -> bool:
    if os.getenv("LIFELOG_RUN_LIVE_TESTS") != "1":
        return False
    return bool(model_router.deployments_for(ModelRole.EXTRACTION))


def _local_date(value: datetime) -> str:
    return (
        value.replace(tzinfo=UTC)
        .astimezone(ZoneInfo("America/Vancouver"))
        .date()
        .isoformat()
    )


def _write_live_report(result: dict) -> Path:
    directory = Path(
        os.getenv(
            "LIFELOG_LIVE_REPORT_DIR",
            str(Path(__file__).parents[1] / "evaluations/note_reading/live"),
        )
    )
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "last_run.json").write_text(
        json.dumps(result, indent=2, sort_keys=True, default=str)
    )
    report_path = directory / "last_run.md"
    report_path.write_text(render_markdown(result))
    return report_path


async def _capture(
    session: AsyncSession,
    owner: User,
    text: str,
    *,
    captured_at: datetime,
) -> Capture:
    capture = Capture(
        user_id=owner.id,
        kind="note",
        text_content=text,
        captured_at=captured_at,
        timezone="America/Vancouver",
        status="ready",
    )
    session.add(capture)
    await session.commit()
    await session.refresh(capture)
    return capture


@pytest.mark.skipif(
    not _live_ready(),
    reason="set LIFELOG_RUN_LIVE_TESTS=1 and configure an extraction model",
)
@pytest.mark.integration
async def test_messy_voice_note_acceptance_with_real_model(
    session: AsyncSession,
    mock_user: User,
) -> None:
    original_capture = await _capture(
        session,
        mock_user,
        "Chemistry lab is due tomorrow.",
        captured_at=datetime(2026, 10, 20, 9, 0),
    )
    await interpret_quick_note(session, original_capture)
    await session.commit()
    commitment = (await session.execute(select(Commitment))).scalars().one()

    original_reading = await read_note(session, original_capture)
    await session.commit()
    assert original_reading.status == "completed"

    capture = await _capture(
        session,
        mock_user,
        ACCEPTANCE_NOTE,
        captured_at=datetime(2026, 10, 20, 20, 0),
    )
    reading = await read_note(session, capture)
    await session.commit()

    assert reading.status == "completed"
    assert reading.observations
    for observation in reading.observations:
        quote = observation["quote"]
        assert quote in ACCEPTANCE_NOTE
        assert (
            ACCEPTANCE_NOTE[observation["char_start"] : observation["char_end"]]
            == quote
        )
        # Interpretation confidence is kept separate from factual confidence.
        assert observation["interpretation_confidence"] is not None
        assert observation["evidence_authority"] is not None
        assert observation["conclusion_confidence"] is not None

    commitments = (await session.execute(select(Commitment))).scalars().all()
    claims = (
        await session.execute(
            select(MemoryClaim).where(MemoryClaim.owner_user_id == mock_user.id)
        )
    ).scalars().all()
    acceptance_claims = [
        claim for claim in claims if claim.data.get("reading_id") == str(reading.id)
    ]
    assert len(acceptance_claims) == len(reading.observations)
    for claim in acceptance_claims:
        evidence = (
            await session.execute(
                select(ClaimEvidence).where(ClaimEvidence.claim_id == claim.id)
            )
        ).scalars().all()
        assert evidence
        span = await session.get(EvidenceSpan, evidence[0].span_id)
        assert span is not None
        assert span.text == claim.data["quote"]
        assert ACCEPTANCE_NOTE[span.char_start : span.char_end] == span.text
        assert claim.interpretation_confidence is not None
        assert claim.evidence_authority is not None
        assert claim.conclusion_confidence is not None
        assert claim.conclusion_confidence <= claim.interpretation_confidence

    hits = await retrieve(
        session,
        "satellite antenna project cybersecurity chemistry lab Friday homework after school",
        limit=20,
        source_types={"memory_reading", "memory_claim"},
        user_id=mock_user.id,
    )
    review_items = (await session.execute(select(ReviewItem))).scalars().all()
    await session.refresh(commitment)
    report = evaluate_reading(
        reading=reading,
        claims=claims,
        commitments=commitments,
        review_items=review_items,
        retrieval_hits=hits,
        expected={
            "concepts": {
                "satellite antenna project idea": ["satellite", "antenna"],
                "computer engineering or cybersecurity interest": [
                    "computer engineering",
                    "cybersecurity",
                ],
                "reported chemistry lab deadline": ["chemistry", "lab", "friday"],
                "teacher attribution": ["teacher"],
                "homework timing experiment": ["homework", "after school"],
                "exam timing": ["exam"],
            },
            "expected_commitment_id": commitment.id,
            "expected_due_date": "2026-10-23",
            "timezone": "America/Vancouver",
            "expected_correction": True,
            "forbidden_commitment_terms": [
                "satellite",
                "antenna",
                "cybersecurity",
                "computer engineering",
            ],
            "expected_review_count": 0,
        },
    )
    report_path = _write_live_report(report)
    print(f"Live note-reading report: {report_path}")
    print(render_markdown(report))

    blob = " ".join(
        f"{observation.get('statement', '')} {observation.get('quote', '')}"
        for observation in reading.observations
    ).casefold()
    assert "satellite" in blob or "antenna" in blob
    assert "computer engineering" in blob or "cybersecurity" in blob
    assert "chemistry" in blob or "lab" in blob
    assert "teacher" in blob or "friday" in blob
    assert "homework" in blob or "after school" in blob

    assert len(commitments) == 1
    assert commitments[0].id == commitment.id
    assert not any(
        word in commitment.title.casefold()
        for word in ("satellite", "antenna", "cybersecurity", "computer engineering")
    )

    corrections = [
        claim
        for claim in acceptance_claims
        if claim.data.get("relation") in {"corrects", "contradicts"}
    ]
    assert corrections, "the real model did not identify the reported deadline correction"
    correction = corrections[0]
    assert correction.canonical_target_id == commitment.id
    assert correction.data.get("attribution")
    assert "teacher" in str(correction.data["attribution"]).casefold()
    assert correction.evidence_authority is not None
    assert correction.conclusion_confidence is not None
    assert correction.conclusion_confidence < correction.interpretation_confidence

    assert commitment.due_at is not None
    assert _local_date(commitment.due_at) == "2026-10-23"
    assert "teacher" in str(commitment.data.get("reported_by", "")).casefold()
    assert commitment.data.get("user_confirmed") is False

    recalled = " ".join(hit.content for hit in hits).casefold()
    assert "satellite" in recalled or "antenna" in recalled
    assert "cybersecurity" in recalled or "computer engineering" in recalled
    assert "chemistry" in recalled or "friday" in recalled
