import asyncio
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, ProcessingJob, WorkflowOutbox
from app.models.context import ReviewItem
from app.models.evidence import EvidenceSpan
from app.models.files import Commitment, Notification, PlanBlock
from app.models.school import AcademicWork
from app.services.academic_dates import resolve_academic_date_phrase
from app.services.school import create_course_section, create_term


@pytest.fixture(autouse=True)
def freeze_intake_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.intake._utcnow", lambda: datetime(2026, 10, 11))


async def _course(session: AsyncSession, owner: User, name: str = "Mathematics 12") -> None:
    term = await create_term(session, owner_user_id=owner.id, name=f"Term {name}",
                             starts_on=date(2026, 9, 1), ends_on=date(2027, 6, 30), timezone="America/Vancouver")
    await create_course_section(session, owner_user_id=owner.id, term_id=term.id, display_name=name)
    await session.commit()


@pytest.mark.integration
async def test_quick_note_tracks_work_without_taxonomy_and_deduplicates(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _course(session, mock_user)
    for key in ("first-observation", "repeated-observation"):
        response = await async_client.post("/api/v1/captures/notes", json={
            "text": "Math worksheet questions 1 to 6 due Friday", "timezone": "America/Vancouver",
            "captured_at": "2026-09-03T08:30:00-07:00", "idempotency_key": key,
        })
        assert response.status_code == 201, response.text
        assert response.json()["capture"]["status"] == "ready"
    work = (await session.execute(select(AcademicWork))).scalars().one()
    commitment = await session.get(Commitment, work.commitment_id)
    assert commitment.due_at is None
    assert commitment.data["due_date"] == "2026-09-04"
    assert len(commitment.data["capture_ids"]) == 2
    assert len((await session.execute(select(Notification))).scalars().all()) == 1
    assert not (await session.execute(select(ReviewItem))).scalars().all()
    evidence = await session.get(EvidenceSpan, uuid.UUID(commitment.data["evidence_span_id"]))
    assert evidence.text == "Math worksheet questions 1 to 6 due Friday"


@pytest.mark.integration
async def test_memories_and_finished_work_do_not_create_chores(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    for text in (
        "Idea: a homework planner", "We discussed the exam", "I finished math homework", "The sunset was lovely",
    ):
        response = await async_client.post("/api/v1/captures/notes", json={"text": text})
        assert response.status_code == 201, response.text
    assert len((await session.execute(select(Capture))).scalars().all()) == 4
    assert not (await session.execute(select(Commitment))).scalars().all()
    assert not (await session.execute(select(ReviewItem))).scalars().all()


@pytest.mark.integration
async def test_uncertain_deadline_produces_one_decision_and_no_guessed_task(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    for _ in range(2):
        response = await async_client.post("/api/v1/captures/notes", json={
            "text": "Math worksheet due Friday maybe?", "captured_at": "2026-09-03T08:30:00-07:00",
            "timezone": "America/Vancouver",
        })
        assert response.status_code == 201, response.text
    item = (await session.execute(select(ReviewItem))).scalars().one()
    assert item.summary == "Math worksheet due Friday maybe?"
    assert not (await session.execute(select(Commitment))).scalars().all()


@pytest.mark.integration
async def test_interpretation_failure_never_loses_note(
    session: AsyncSession, async_client: AsyncClient, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*args: object) -> list[dict]:
        raise RuntimeError("unavailable interpreter")

    monkeypatch.setattr("app.services.intake.interpret_quick_note", fail)
    response = await async_client.post("/api/v1/captures/notes", json={"text": "My original words"})
    assert response.status_code == 201, response.text
    assert response.json()["capture"]["text_content"] == "My original words"
    assert response.json()["capture"]["status"] == "processing"
    assert any(job["stage"] == "quick_intake" and job["status"] == "pending" for job in response.json()["jobs"])
    assert (await session.execute(select(WorkflowOutbox))).scalars().all()
    monkeypatch.undo()
    from app.services.artifact_workflow import run_artifact_workflow_job
    from app.services.workflows import claim_processing_job

    job = (await session.execute(select(ProcessingJob).where(ProcessingJob.stage == "quick_intake"))).scalars().one()
    job.available_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
    await session.flush()
    claimed = await claim_processing_job(session, job.id)
    assert claimed is not None
    await run_artifact_workflow_job(session, claimed[0])
    await session.commit()
    capture = await session.get(Capture, uuid.UUID(response.json()["capture"]["id"]))
    assert capture.status == "ready"


@pytest.mark.integration
async def test_changed_deadlines_repeat_reviews_and_completion_cancel_stale_actions(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    async def capture(text: str) -> dict:
        response = await async_client.post("/api/v1/input", json={
            "text": text, "captured_at": "2026-09-03T15:30:00Z", "timezone": "America/Vancouver",
        })
        assert response.status_code == 201, response.text
        return response.json()

    await capture("Math worksheet due Friday")
    record = (await session.execute(select(Commitment))).scalars().one()
    block = PlanBlock(owner_user_id=mock_user.id, commitment_id=record.id,
                      start_at=datetime(2027, 1, 1), end_at=datetime(2027, 1, 1, 0, 15), status="accepted")
    session.add(block)
    await session.commit()
    for phrase in ("Monday", "Tuesday"):
        for _ in range(2):
            receipt = await capture(f"Math worksheet due {phrase}")
        review_id = receipt["capture"]["classification"]["intake"][0]["review_id"]
        accepted = await async_client.post(f"/api/v1/inbox/{review_id}/decision", json={"decision": "accept"})
        assert accepted.status_code == 200, accepted.text
    assert len((await session.execute(select(ReviewItem))).scalars().all()) == 2
    assert len((await session.execute(select(Commitment))).scalars().all()) == 1
    await session.refresh(record)
    assert len(record.data["due_history"]) == 2
    await session.refresh(block)
    assert block.status == "cancelled"
    notices = (await session.execute(select(Notification))).scalars().all()
    assert sum(notice.status == "pending" for notice in notices) == 1
    receipt = await capture("Finished Math worksheet")
    assert receipt["capture"]["classification"]["intake"][0]["status"] == "marked_completed"
    assert receipt["capture"]["classification"]["intake"][0]["submission_verified"] is False
    await session.refresh(record)
    assert record.status == "completed"
    assert record.completed_at == datetime(2026, 9, 3, 15, 30)
    assert not (await session.execute(select(Notification).where(Notification.status == "pending"))).scalars().all()


@pytest.mark.integration
async def test_universal_input_understands_reading_and_keeps_past_observations_as_memories(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    await _course(session, mock_user, "English 12")
    for text in ("The lab was interesting today", "We discussed homework", "English: read chapter 5 tomorrow"):
        response = await async_client.post("/api/v1/input", json={"text": text})
        assert response.status_code == 201, response.text
    records = (await session.execute(select(Commitment))).scalars().all()
    assert len(records) == 1
    assert records[0].title == "English: read chapter 5"


@pytest.mark.integration
async def test_erased_input_retry_cannot_recreate_content_and_keys_cannot_discard_new_words(
    async_client: AsyncClient, mock_user: User,
) -> None:
    original = {"text": "Renew passport due tomorrow", "idempotency_key": "offline-original"}
    response = await async_client.post("/api/v1/input", json=original)
    assert response.status_code == 201, response.text
    conflict = await async_client.post("/api/v1/input", json={**original, "text": "Different words"})
    assert conflict.status_code == 409
    erased = await async_client.delete(f"/api/v1/captures/{response.json()['capture']['id']}")
    assert erased.status_code == 204, erased.text
    replay = await async_client.post("/api/v1/input", json=original)
    assert replay.status_code == 410, replay.text


@pytest.mark.integration
async def test_personal_readiness_does_not_require_school_or_recording(
    async_client: AsyncClient, mock_user: User,
) -> None:
    response = await async_client.get("/api/v1/readiness")
    assert response.status_code == 200, response.text
    assert response.json()["capabilities"]["typed_input"]["requires_course_selection"] is False
    assert response.json()["capabilities"]["typed_input"]["requires_ai_provider"] is False
    assert response.json()["lesson_recording_required"] is False
    assert response.json()["complete_coverage"] is False


@pytest.mark.integration
async def test_importing_old_notes_does_not_create_a_lifetime_of_overdue_chores(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    response = await async_client.post("/api/v1/input", json={
        "text": "Math homework due Friday\nI prefer 60-minute study blocks", "captured_at": "2010-09-02T15:30:00Z",
    })
    assert response.status_code == 201, response.text
    assert response.json()["capture"]["classification"]["intake"][0]["status"] == "saved_historical_memory"
    assert not (await session.execute(select(Commitment))).scalars().all()
    assert not (await session.execute(select(Notification))).scalars().all()


@pytest.mark.integration
async def test_old_announcement_with_an_explicit_future_deadline_is_still_tracked(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    response = await async_client.post("/api/v1/input", json={
        "text": "Research assignment due 2027-03-01", "captured_at": "2020-09-02T15:30:00Z", "timezone": "UTC",
    })
    assert response.status_code == 201, response.text
    assert response.json()["capture"]["classification"]["intake"][0]["status"] == "tracked"
    record = (await session.execute(select(Commitment))).scalars().one()
    assert record.due_at is None
    assert record.data["due_date"] == "2027-03-01"


@pytest.mark.integration
async def test_late_notes_cannot_finish_new_work_or_reopen_old_deadline_decisions(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    async def capture(text: str, at: str) -> dict:
        response = await async_client.post("/api/v1/input", json={
            "text": text, "captured_at": at, "timezone": "UTC",
        })
        assert response.status_code == 201, response.text
        return response.json()["capture"]["classification"]["intake"][0]

    await capture("Math worksheet due Friday", "2026-10-22T15:00:00Z")
    receipt = await capture("Finished Math worksheet", "2026-10-21T15:00:00Z")
    assert receipt["status"] == "completion_unmatched"
    record = (await session.execute(select(Commitment))).scalars().one()
    assert record.status == "planned"
    receipt = await capture("Math worksheet due Monday", "2026-10-23T15:00:00Z")
    review = await async_client.post(f"/api/v1/inbox/{receipt['review_id']}/decision", json={"decision": "accept"})
    assert review.status_code == 200, review.text
    receipt = await capture("Math worksheet due Thursday", "2026-10-20T15:00:00Z")
    assert receipt["status"] == "saved_older_task_observation"
    assert len((await session.execute(select(ReviewItem))).scalars().all()) == 1
    await session.refresh(record)
    assert record.due_at is None
    assert record.data["due_date"] == "2026-10-26"


@pytest.mark.integration
async def test_postgres_concurrent_intake_deduplicates_without_fk_lock_upgrade_deadlock(
    session: AsyncSession, mock_user: User,
) -> None:
    if session.bind.dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL row locks and foreign-key KEY SHARE semantics")
    owner_id = mock_user.id

    async def save() -> list[dict]:
        from app.services.intake import interpret_quick_note

        async with AsyncSession(session.bind, expire_on_commit=False) as independent:
            capture = Capture(user_id=owner_id, kind="note", captured_at=datetime(2026, 9, 3, 15, 30),
                              text_content="Remind me to send document due Friday", timezone="America/Vancouver")
            independent.add(capture)
            # The FK acquires KEY SHARE before reconciliation takes its lock.
            await independent.flush()
            result = await interpret_quick_note(independent, capture)
            await independent.commit()
            return result

    receipts = await asyncio.wait_for(asyncio.gather(*(save() for _ in range(5))), timeout=10)
    assert sum(receipt[0]["status"] == "tracked" for receipt in receipts) == 1
    records = (await session.execute(select(Commitment).where(Commitment.owner_user_id == owner_id))).scalars().all()
    assert len(records) == 1
    assert len(records[0].data["capture_ids"]) == 5


@pytest.mark.unit
def test_relative_dates_use_observation_time_and_do_not_silently_replace_bad_times() -> None:
    assert resolve_academic_date_phrase(
        "tomorrow at 14:30", observed_at=datetime(2026, 9, 3, 15, 30), timezone_name="America/Vancouver",
    ) == (datetime(2026, 9, 4, 21, 30), "exact")
    assert resolve_academic_date_phrase(
        "Friday", observed_at=datetime(2026, 9, 4, 15, 30), timezone_name="America/Vancouver",
    ) == (datetime(2026, 9, 5, 6, 59), "relative")
    assert resolve_academic_date_phrase(
        "tomorrow at 25:30", observed_at=datetime(2026, 9, 3, 15, 30), timezone_name="America/Vancouver",
    ) == (None, "unknown")
