"""Original pilot note: grounded memory must reach shared actionable work."""

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment, Notification
from app.models.planning import WorkBreakdownItem
from app.services.note_reading import read_note
from app.services.reading_memory import reconcile_reading_actions
from app.services.workload import current_workload

ORIGINAL = json.loads((Path(__file__).parents[1] / "evaluations/note_actions/pilot_note.json").read_text())


def proposals() -> dict:
    research = "I just need to actually formally do the research, find good sources, write about them, etc., etc."
    creative = "And I need to figure out what in the world art piece I'm gonna do."
    scholarship = "So I need to make sure I submit that before then and write it and all that."
    deadline = "for the 26th is my— that's when my school's scholarship profile is due."
    return {
        "summary": (
            "Physics classroom continuation, Haber-Bosch research and creative decision, and scholarship profile."
        ),
        "observations": [
            {
                "kind": "event",
                "statement": "Lab started Thursday.",
                "quote": "on Thursday, just yesterday.",
                "time_expression": "Thursday",
                "confidence": 0.98,
            },
            {
                "kind": "plan",
                "statement": "Physics lab continues Monday in class.",
                "quote": "On Monday, we are going to be continuing the lab in school.",
                "confidence": 0.99,
                "modality": "planned",
                "time_expression": "On Monday",
            },
            {
                "kind": "open_loop",
                "statement": "Haber-Bosch formal research and creative decision are outstanding.",
                "quote": research,
                "confidence": 0.99,
                "action": {
                    "title": "Haber-Bosch process project",
                    "intent": "obligation",
                    "steps": [
                        {
                            "phase": "prepare",
                            "title": "Find and document credible research sources",
                            "quote": "find good sources, write about them",
                        },
                        {"phase": "prepare", "title": "Write up the formal research", "quote": research},
                        {"phase": "prepare", "title": "Choose a creative representation", "quote": creative},
                    ],
                },
            },
            {
                "kind": "idea",
                "statement": "Painting or poem are possibilities.",
                "quote": "it could be a painting or a poem",
                "modality": "possible",
                "confidence": 0.98,
            },
            {
                "kind": "correction",
                "statement": "General understanding is not formal research completion.",
                "quote": (
                    "I mean, I know about it now. I've done the research. "
                    "I just need to actually formally do the research"
                ),
                "confidence": 0.98,
            },
            {
                "kind": "commitment",
                "statement": "Write and submit scholarship profile.",
                "quote": scholarship,
                "confidence": 0.99,
                "action": {
                    "title": "School scholarship profile",
                    "intent": "obligation",
                    "due_expression": "the 26th",
                    "deadline_quote": deadline,
                    "fulfillment_action": "submit",
                    "fulfillment_quote": scholarship,
                    "steps": [
                        {
                            "phase": "prepare",
                            "title": "Write the scholarship profile",
                            "quote": "write it and all that",
                        },
                        {
                            "phase": "fulfill",
                            "title": "Submit the scholarship profile",
                            "quote": "submit that before then",
                        },
                    ],
                },
            },
        ],
    }


async def setup_reading(session: AsyncSession, user: User, monkeypatch: pytest.MonkeyPatch) -> tuple[Capture, object]:
    session.add(user)
    capture = Capture(
        user_id=user.id,
        kind="note",
        status="ready",
        text_content=ORIGINAL["text_content"],
        captured_at=datetime.fromisoformat(ORIGINAL["captured_at"]),
        timezone=ORIGINAL["timezone"],
    )
    session.add(capture)
    await session.commit()
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.note_reading.call_llm", AsyncMock(return_value=json.dumps(proposals())))
    reading = await read_note(session, capture)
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
    return capture, reading


@pytest.mark.asyncio
@pytest.mark.integration
async def test_original_rambling_note_updates_shared_work_without_manual_conversion(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture, _reading = await setup_reading(session, mock_user, monkeypatch)
    await session.commit()
    assert _reading.observations[0]["resolved_date"] == "2026-10-22"
    records = list((await session.execute(select(Commitment))).scalars())
    assert len(records) == 2
    assert all(record.status == "planned" for record in records)
    scholarship = next(record for record in records if "scholarship" in record.title)
    assert scholarship.due_at is None  # Do not invent 23:59 or midnight as a submission time.
    assert scholarship.data["due_date"] == "2026-10-26"
    assert scholarship.data["date_precision"] == "date"
    assert scholarship.data["fulfillment_action"] == "submit"
    assert scholarship.data["source_verified"] is False
    research = next(record for record in records if "Haber" in record.title)
    assert research.due_at is None and not research.data.get("due_date")
    parts = (
        (
            await session.execute(
                select(WorkBreakdownItem).where(
                    WorkBreakdownItem.commitment_id == research.id,
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(parts) == 3
    assert all(part.estimated_minutes == 0 for part in parts)
    work = await current_workload(session, owner_user_id=mock_user.id, now=datetime(2026, 10, 24, 7))
    assert len(work["items"]) == 2
    assert work["next_action"] is not None
    assert work["next_action"]["step"]["grounded"]
    assert "scholarship" in work["next_action"]["title"].lower()
    assert not (await session.execute(select(Notification))).scalars().all()
    await reconcile_reading_actions(session, reading=_reading, capture=capture)
    assert len((await session.execute(select(Commitment))).scalars().all()) == 2
    assert len((await session.execute(select(WorkBreakdownItem))).scalars().all()) == 5
    from app.services.commitments import record_outcome

    record_outcome(scholarship, "finished", datetime(2026, 10, 25))
    assert scholarship.status == "in_progress" and scholarship.data["fulfillment_pending"]
    record_outcome(scholarship, "submitted", datetime(2026, 10, 26))
    assert scholarship.status == "completed"
    assert scholarship.data["completion_verification"]["verified"] is False
    assert capture.text_content == ORIGINAL["text_content"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reader_upgrade_preserves_shared_work_identity(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture, first = await setup_reading(session, mock_user, monkeypatch)
    before = {row.id for row in (await session.execute(select(Commitment))).scalars()}
    monkeypatch.setattr("app.services.note_reading.NOTE_READER_VERSION", "next-test-version")
    second = await read_note(session, capture)
    assert second.id != first.id
    await reconcile_reading_actions(session, reading=second, capture=capture)
    after = {row.id for row in (await session.execute(select(Commitment))).scalars()}
    assert after == before
    assert second.observations[0]["resolved_date"] == "2026-10-22"


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("mode", ["review", "off"])
async def test_owner_can_require_review_or_disable_action_projection(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    from app.models.context import ReviewItem
    from app.models.planning import PlanningProfile
    from app.services.inbox import decide_review_item

    session.add(mock_user)
    session.add(
        PlanningProfile(owner_user_id=mock_user.id, timezone="America/Vancouver", data={"note_action_policy": mode})
    )
    await session.commit()
    capture, _reading = await setup_reading(session, mock_user, monkeypatch)
    assert not (await session.execute(select(Commitment))).scalars().all()
    items = list((await session.execute(select(ReviewItem).where(ReviewItem.kind == "note_actions"))).scalars())
    assert len(items) == (1 if mode == "review" else 0)
    if items:
        await decide_review_item(session, items[0], "accept")
        assert len((await session.execute(select(Commitment))).scalars().all()) == 2
    assert capture.text_content == ORIGINAL["text_content"]


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("operation", ["exclude", "erase"])
async def test_withdrawal_removes_derived_work_and_step_text(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    from app.services.capture_privacy import erase_capture, exclude_capture_intake

    capture, _reading = await setup_reading(session, mock_user, monkeypatch)
    await session.commit()
    if operation == "erase":
        await erase_capture(session, capture=capture, owner_user_id=mock_user.id)
    else:
        capture.privacy = {"excluded": True, "process": False}
        await exclude_capture_intake(session, capture)
    await session.commit()
    work = await current_workload(session, owner_user_id=mock_user.id)
    assert not work["items"]
    for part in (await session.execute(select(WorkBreakdownItem))).scalars():
        assert part.status == "cancelled"
        assert part.title == "Source withdrawn"
    for record in (await session.execute(select(Commitment))).scalars():
        assert record.status == "cancelled"
        assert record.description is None
        assert not record.data.get("action_steps")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_private_boundary_during_queued_reconciliation_prevents_actions(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.captures import ProcessingJob
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.context import set_policy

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
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.note_reading.call_llm", AsyncMock(return_value=json.dumps(proposals())))
    reading = await read_note(session, capture)
    await session.commit()
    assert not (await session.execute(select(Commitment))).scalars().all()
    await set_policy(session, mock_user.id, "capture", capture.id, visibility="private")
    await session.commit()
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
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_independent_existing_task_survives_note_deletion_without_overwriting_fields(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.capture_privacy import erase_capture

    session.add(mock_user)
    manual = Commitment(
        owner_user_id=mock_user.id,
        title="Haber-Bosch process project",
        description="My explicit task instructions",
        status="planned",
        data={"user_confirmed": True},
    )
    session.add(manual)
    await session.commit()
    identifier = manual.id
    capture, _reading = await setup_reading(session, mock_user, monkeypatch)
    await session.commit()
    assert len((await session.execute(select(Commitment))).scalars().all()) == 2
    await erase_capture(session, capture=capture, owner_user_id=mock_user.id)
    await session.commit()
    preserved = await session.get(Commitment, identifier)
    assert preserved is not None
    assert preserved.description == "My explicit task instructions"
    assert preserved.status == "planned"
    assert preserved.data == {"user_confirmed": True}


@pytest.mark.unit
def test_capture_anchored_calendar_dates_do_not_invent_clock_times() -> None:
    from app.services.date_phrases import resolve_obligation_deadline

    anchor = datetime.fromisoformat(ORIGINAL["captured_at"])
    assert resolve_obligation_deadline("the 26th", observed_at=anchor, timezone_name=ORIGINAL["timezone"]) == (
        None,
        "2026-10-26",
        "date",
    )
    assert resolve_obligation_deadline("On Monday", observed_at=anchor, timezone_name=ORIGINAL["timezone"]) == (
        None,
        "2026-10-26",
        "date",
    )
    assert resolve_obligation_deadline(
        "on Thursday, just yesterday", observed_at=anchor, timezone_name=ORIGINAL["timezone"]
    ) == (None, "2026-10-22", "date")
    assert resolve_obligation_deadline("the 32nd", observed_at=anchor, timezone_name=ORIGINAL["timezone"]) == (
        None,
        None,
        "unknown",
    )


@pytest.mark.unit
def test_relative_period_deadlines_resolve_from_the_capture_anchor() -> None:
    from app.services.date_phrases import resolve_obligation_deadline

    anchor = datetime.fromisoformat(ORIGINAL["captured_at"])  # Friday in the source zone
    assert resolve_obligation_deadline(
        "this weekend", observed_at=anchor, timezone_name=ORIGINAL["timezone"]
    ) == (None, "2026-10-25", "date")
    assert resolve_obligation_deadline(
        "next weekend", observed_at=anchor, timezone_name=ORIGINAL["timezone"]
    ) == (None, "2026-11-01", "date")
    assert resolve_obligation_deadline(
        "tonight", observed_at=anchor, timezone_name=ORIGINAL["timezone"]
    ) == (None, "2026-10-23", "date")
    assert resolve_obligation_deadline(
        "by Monday", observed_at=anchor, timezone_name=ORIGINAL["timezone"]
    ) == (None, "2026-10-26", "date")


@pytest.mark.unit
def test_deadline_detection_ignores_negated_and_progress_mentions() -> None:
    from app.services.date_phrases import find_deadline_phrase

    assert find_deadline_phrase(
        "Let's say that research will be done this weekend, so before I go back to school."
    )[0] == "this weekend"
    assert find_deadline_phrase(
        "I need to post them preferably by Monday."
    )[0] == "by Monday"
    # A reported past gap is not a deadline, and a negated period is not either.
    assert find_deadline_phrase("I haven't done anything on it yet today.") is None
    assert find_deadline_phrase(
        "So I'm not going to work on that on this weekend unless I have nothing else."
    ) is None
    assert find_deadline_phrase("I don't need to work on that on the weekend.") is None
    # "not due until Friday" still names Friday as the deadline.
    assert find_deadline_phrase("It's not due until Friday.")[0] == "until Friday"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_action_retry_does_not_call_the_provider_or_duplicate_work(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.captures import ProcessingJob
    from app.services.artifact_workflow import run_artifact_workflow_job

    _capture, reading = await setup_reading(session, mock_user, monkeypatch)
    await session.commit()
    provider = AsyncMock(side_effect=AssertionError("Reconciliation must not call an AI provider"))
    monkeypatch.setattr("app.services.note_reading.call_llm", provider)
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
    provider.assert_not_called()
    assert len((await session.execute(select(Commitment))).scalars().all()) == 2
    assert len((await session.execute(select(WorkBreakdownItem))).scalars().all()) == 5


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("fast_first", [True, False])
async def test_fast_intake_and_reader_converge_in_either_order(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
    fast_first: bool,
) -> None:
    from app.models.captures import ProcessingJob
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.intake import interpret_quick_note

    session.add(mock_user)
    text = "Need to write and submit the scholarship profile due Monday"
    capture = Capture(
        user_id=mock_user.id,
        kind="note",
        status="ready",
        text_content=text,
        captured_at=datetime.fromisoformat(ORIGINAL["captured_at"]),
        timezone=ORIGINAL["timezone"],
    )
    session.add(capture)
    await session.commit()
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    payload = {
        "observations": [
            {
                "kind": "commitment",
                "statement": text,
                "quote": text,
                "confidence": 0.99,
                "action": {
                    "title": "Scholarship profile",
                    "intent": "obligation",
                    "due_expression": "Monday",
                    "deadline_quote": text,
                    "fulfillment_action": "submit",
                    "fulfillment_quote": text,
                },
            }
        ]
    }
    monkeypatch.setattr("app.services.note_reading.call_llm", AsyncMock(return_value=json.dumps(payload)))
    if fast_first:
        await interpret_quick_note(session, capture)
    reading = await read_note(session, capture)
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
    if not fast_first:
        await interpret_quick_note(session, capture)
    assert len((await session.execute(select(Commitment))).scalars().all()) == 1
    task = (await session.execute(select(Commitment))).scalars().one()
    assert task.due_at is None and task.data["due_date"] == "2026-10-26"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_concurrent_action_jobs_share_identity_on_postgresql(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from app.models.captures import ProcessingJob
    from app.services.artifact_workflow import run_artifact_workflow_job
    from tests.conftest import TestAsyncSessionLocal

    if session.bind.dialect.name != "postgresql":
        pytest.skip("Requires transaction advisory locks")
    session.add(mock_user)
    await session.commit()
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.note_reading.call_llm", AsyncMock(return_value=json.dumps(proposals())))
    jobs = []
    for _ in range(2):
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
        jobs.append(job.id)
        await session.commit()

    async def execute(identifier: object) -> None:
        async with TestAsyncSessionLocal() as worker:
            job = await worker.get(ProcessingJob, identifier)
            await run_artifact_workflow_job(worker, job)
            await worker.commit()

    await asyncio.gather(*(execute(identifier) for identifier in jobs))
    assert len((await session.execute(select(Commitment))).scalars().all()) == 2
    assert len((await session.execute(select(WorkBreakdownItem))).scalars().all()) == 5


@pytest.mark.asyncio
@pytest.mark.integration
async def test_selected_area_review_visible_in_whole_life_and_scoped_workload(
    session: AsyncSession,
    mock_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.captures import ProcessingJob
    from app.models.context import LifeArea
    from app.models.planning import PlanningProfile
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.context import link_target, set_policy

    session.add(mock_user)
    area = LifeArea(user_id=mock_user.id, slug="restricted", name="Restricted")
    session.add(area)
    session.add(
        PlanningProfile(owner_user_id=mock_user.id, timezone="America/Vancouver", data={"note_action_policy": "review"})
    )
    await session.flush()
    capture = Capture(
        user_id=mock_user.id,
        kind="note",
        status="ready",
        text_content=ORIGINAL["text_content"],
        captured_at=datetime.fromisoformat(ORIGINAL["captured_at"]),
        timezone=ORIGINAL["timezone"],
    )
    session.add(capture)
    await session.flush()
    await link_target(session, area.id, "capture", capture.id)
    await set_policy(
        session, mock_user.id, "capture", capture.id, visibility="selected_areas", allowed_area_ids=[str(area.id)]
    )
    await session.commit()
    monkeypatch.setattr("app.services.note_reading.extraction_configured", lambda: True)
    monkeypatch.setattr("app.services.note_reading.call_llm", AsyncMock(return_value=json.dumps(proposals())))
    reading = await read_note(session, capture)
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
    whole = await current_workload(session, owner_user_id=mock_user.id)
    scoped = await current_workload(session, owner_user_id=mock_user.id, area_id=area.id)
    # c2: owner whole-life covers every area, selected-area included.
    assert whole["pending_decisions"] == 1
    assert scoped["pending_decisions"] == 1
    assert "scholarship" in scoped["decisions"][0]["summary"].casefold()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_owner_action_policy_survives_planning_edits_and_focus_can_be_recovered(
    async_client,
    session: AsyncSession,
    mock_user: User,
) -> None:
    session.add(mock_user)
    await session.commit()
    response = await async_client.put(
        "/api/v1/commitments/action-policy",
        json={
            "mode": "off",
            "timezone": "America/Vancouver",
        },
    )
    assert response.status_code == 200
    response = await async_client.put("/api/v1/planning/profile", json={"timezone": "America/Vancouver"})
    assert response.status_code == 200
    assert (await async_client.get("/api/v1/commitments/action-policy")).json() == {"mode": "off"}
    created = await async_client.post(
        "/api/v1/commitments",
        json={
            "title": "A manually chosen obligation",
            "fulfillment_action": "submit",
        },
    )
    assert created.status_code == 201
    identifier = created.json()["id"]
    started = await async_client.post("/api/v1/focus/start", json={"commitment_id": identifier, "planned_minutes": 15})
    assert started.status_code == 201
    active = await async_client.get("/api/v1/focus/active")
    assert active.status_code == 200 and active.json()["id"] == started.json()["id"]
    finished = await async_client.post(f"/api/v1/focus/{started.json()['id']}/finish", json={"status": "completed"})
    assert finished.status_code == 200
    assert (await async_client.get("/api/v1/focus/active")).json() is None
    assert (await async_client.get(f"/api/v1/commitments/{identifier}")).json()["status"] != "completed"
    prepared = await async_client.post(f"/api/v1/commitments/{identifier}/outcome", json={"state": "finished"})
    assert prepared.status_code == 200 and prepared.json()["data"]["fulfillment_pending"]
    submitted = await async_client.post(f"/api/v1/commitments/{identifier}/outcome", json={"state": "submitted"})
    assert submitted.status_code == 200 and submitted.json()["status"] == "completed"
    assert submitted.json()["data"]["completion_verification"]["verified"] is False
