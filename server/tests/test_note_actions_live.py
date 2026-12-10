"""Explicitly enabled live acceptance using the original unmodified pilot input."""

import os
from datetime import datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment
from app.models.planning import WorkBreakdownItem
from app.services.note_reading import read_note
from app.services.workload import current_workload
from tests.test_note_actions import ORIGINAL


@pytest.mark.live
@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.skipif(
    os.environ.get("LIFELOG_RUN_LIVE_TESTS") != "1", reason="Live provider run must be explicitly enabled"
)
async def test_original_pilot_note_live_memory_to_workload(session: AsyncSession, mock_user: User) -> None:
    session.add(mock_user)
    capture = Capture(
        user_id=mock_user.id,
        kind="note",
        status="ready",
        text_content=ORIGINAL["text_content"],
        captured_at=datetime.fromisoformat(ORIGINAL["captured_at"]),
        timezone=ORIGINAL["timezone"],
    )
    session.add(capture)
    await session.commit()
    reading = await read_note(session, capture)
    await session.commit()
    from app.models.captures import ProcessingJob
    from app.services.artifact_workflow import run_artifact_workflow_job

    job = (
        (
            await session.execute(
                select(ProcessingJob).where(
                    ProcessingJob.target_id == reading.id,
                    ProcessingJob.stage == "action_reconciliation",
                )
            )
        )
        .scalars()
        .one()
    )
    await run_artifact_workflow_job(session, job)
    await session.commit()
    records = list((await session.execute(select(Commitment))).scalars())
    print(
        "LIVE_ACTIONS", [(row.title, row.data.get("due_date"), row.data.get("fulfillment_action")) for row in records]
    )
    print(
        "LIVE_PROPOSALS",
        [
            (
                o["kind"],
                o.get("action"),
                o.get("action_grounding_rejected"),
                o.get("claim_status"),
                o.get("conclusion_confidence"),
            )
            for o in reading.observations
        ],
    )
    assert len(records) == 2
    scholarship = next(row for row in records if "scholarship" in row.title.casefold())
    research = next(row for row in records if "haber" in row.title.casefold())
    assert scholarship.due_at is None and scholarship.data["due_date"] == "2026-10-26"
    assert scholarship.data["fulfillment_action"] == "submit"
    assert not scholarship.data["source_verified"]
    assert research.due_at is None and not research.data.get("due_date")
    assert research.status == "planned"
    parts = list((await session.execute(select(WorkBreakdownItem))).scalars())
    assert any("creativ" in row.title.casefold() or "art" in row.title.casefold() for row in parts)
    assert any("source" in row.title.casefold() or "research" in row.title.casefold() for row in parts)
    assert not any("paint" in row.title.casefold() or "poem" in row.title.casefold() for row in records)
    workload = await current_workload(session, owner_user_id=mock_user.id, now=datetime(2026, 10, 24, 7))
    assert workload["next_action"]["commitment_id"] == str(scholarship.id)
    assert workload["next_action"]["step"]["grounded"]
    assert len(workload["items"]) == 2
    assert capture.text_content == ORIGINAL["text_content"]
