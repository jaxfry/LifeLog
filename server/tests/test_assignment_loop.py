import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact
from app.models.config import Extension
from app.models.context import LifeArea, ReviewItem
from app.models.files import Commitment, CommitmentProgress, FileAttachment, Notification, PlanBlock
from app.models.ingest import Event, RawLog
from app.models.planning import WorkSession
from app.models.school import AcademicSourceLink, AcademicSubmission, AcademicSubmissionState, AcademicWork
from app.models.sources import SourceConnection, SourceRecord
from app.services import capture_hooks, planning_inputs
from app.services.artifacts import ExtractedCommitment, ExtractedMemory, process_artifact
from app.services.school_reconciliation import reconcile_school_observation
from app.services.workload import current_workload


class SchoolSource:
    def __init__(self, session: AsyncSession, owner: User, *, trusted: bool) -> None:
        self.session, self.owner, self.trusted = session, owner, trusted
        self.connection: SourceConnection | None = None
        self.now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)

    async def initialize(self) -> None:
        self.session.add(self.owner)
        extension = Extension(id=f"test.school.{uuid.uuid4().hex}", version="1")
        self.session.add(extension)
        await self.session.flush()
        self.connection = SourceConnection(user_id=self.owner.id, extension_id=extension.id,
            name="School test source", config={"timezone": "UTC", "trusted_assignment_source": self.trusted,
                                               "assignment_acceptance":
                                               "verified_source" if self.trusted else "review"})
        self.session.add(self.connection)
        await self.session.flush()
        await self.observe("course", "course_section", {"display_name": "Chemistry", "term_name": "Current year",
            "term_starts_on": (self.now.date() - timedelta(days=1)).isoformat(),
            "term_ends_on": (self.now.date() + timedelta(days=100)).isoformat()}, "1")

    async def observe(
        self, key: str, kind: str, data: dict, revision: str, *, at: datetime | None = None,
    ) -> SourceRecord:
        record = (await self.session.execute(select(SourceRecord).where(
            SourceRecord.connection_id == self.connection.id, SourceRecord.external_key == key,
        ))).scalars().first()
        if record is None:
            record = SourceRecord(connection_id=self.connection.id, external_key=key)
            self.session.add(record)
            await self.session.flush()
        timestamp = at or self.now
        payload = {"external_key": key, "external_revision": revision, "source_updated_at": timestamp.isoformat(),
                   "occurred_at": timestamp.isoformat(), "data": data, "present_fields": list(data)}
        raw = RawLog(owner_user_id=self.owner.id, device_id="source:test", extension_id=self.connection.extension_id,
            source_connection_id=self.connection.id, source_record_id=record.id, external_key=key,
            external_revision=revision, source_updated_at=timestamp, payload=payload, payload_hash=uuid.uuid4().hex)
        self.session.add(raw)
        await self.session.flush()
        event = Event(owner_user_id=self.owner.id, source_log_id=raw.id, start_time=timestamp,
                      event_type=f"school.{kind}.observed.v1", data=payload)
        self.session.add(event)
        await self.session.flush()
        assert await reconcile_school_observation(self.session, event, raw)
        await self.session.commit()
        return record

    async def assignment(self, revision: str = "1", *, due_days: int = 2, at: datetime | None = None) -> SourceRecord:
        return await self.observe("assignment", "work", {"course_external_key": "course", "title": "Lab worksheet",
            "description": "Read the experiment instructions. Answer questions 1 to 6. Upload the completed worksheet.",
            "due_at": (self.now + timedelta(days=due_days)).isoformat(), "estimate_min_minutes": 30}, revision, at=at)


@pytest.mark.integration
async def test_newer_explicit_correction_survives_an_older_trusted_source_revision(
    session: AsyncSession, mock_user: User,
) -> None:
    source = SchoolSource(session, mock_user, trusted=True)
    await source.initialize()
    await source.assignment()
    task = (await session.execute(select(Commitment))).scalars().one()
    task.due_at = source.now + timedelta(days=4)
    task.data = {**task.data, "user_confirmed": True,
                 "deadline_observed_at": (source.now + timedelta(minutes=20)).isoformat()}
    session.add(task)
    await session.commit()
    await source.assignment("2", due_days=3, at=source.now + timedelta(minutes=10))
    await session.refresh(task)
    assert task.due_at == source.now + timedelta(days=4)
    review = (await session.execute(select(ReviewItem).where(ReviewItem.status == "pending"))).scalars().one()
    assert review.kind == "commitment_update"


@pytest.mark.integration
async def test_trusted_discovery_to_grounded_start_progress_revision_and_verified_submission(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    source = SchoolSource(session, mock_user, trusted=True)
    await source.initialize()
    await source.assignment()
    await source.assignment()
    task = (await session.execute(select(Commitment))).scalars().one()
    assert task.status == "planned" and task.data["source_verified"] is True
    assert not task.data.get("user_confirmed")
    assert not (await session.execute(select(ReviewItem).where(ReviewItem.status == "pending"))).scalars().all()
    personal = await async_client.post("/api/v1/input", json={"text": "Remember to renew passport due in 5 days"})
    assert personal.status_code == 201, personal.text
    from tests.reader_fixtures import obligation, read_batch

    await read_batch(session, obligation("Remember to renew passport due in 5 days", "Renew passport",
                                         "in 5 days", remind=True))
    work = (await async_client.get("/api/v1/workload")).json()
    assert len(work["items"]) == 2
    step = work["next_action"]["step"]
    assert step["grounded"] and step["evidence_quote"] == "Read the experiment instructions."
    assert step["source"]["external_key"] == "assignment"
    assert step["is_completion_estimate"] is False
    plan = await async_client.post("/api/v1/plan/generate", json={"start_at": source.now.isoformat(),
        "end_at": (source.now + timedelta(days=1)).isoformat(), "block_minutes": 15})
    assert plan.status_code == 200 and plan.json(), plan.text
    start = await async_client.post("/api/v1/focus/start", json={"commitment_id": str(task.id),
        "planned_minutes": step["start_minutes"], "step_token": step["token"]})
    assert start.status_code == 201, start.text
    work_session = await session.get(WorkSession, uuid.UUID(start.json()["id"]))
    work_session.started_at -= timedelta(minutes=6)
    await session.commit()
    finished = await async_client.post(f"/api/v1/focus/{work_session.id}/finish", json={
        "status": "completed", "suggestion_helpful": True,
    })
    assert finished.status_code == 200, finished.text
    await session.refresh(task)
    assert task.status == "in_progress"  # Finishing a timer is not finishing the assignment.
    progress = (await session.execute(select(CommitmentProgress))).scalars().one()
    assert progress.amount == 6 and progress.unit == "minutes" and progress.confirmation_state == "confirmed"
    assert not task.data.get("completion_verification")
    await source.assignment("2", due_days=3, at=source.now + timedelta(minutes=10))
    await session.refresh(task)
    assert task.due_at == source.now + timedelta(days=3)
    assert task.data["due_history"][0]["due_at"] == (source.now + timedelta(days=2)).isoformat()
    assert len((await session.execute(select(AcademicWork))).scalars().all()) == 1

    await source.observe("receipt", "submission", {"work_external_key": "assignment", "attempt_key": "1",
        "state": "submitted"}, "1", at=source.now + timedelta(minutes=20))
    await session.refresh(task)
    assert task.status == "completed" and task.data["completion_verification"]["verified"]
    notices = (await session.execute(select(Notification).where(Notification.commitment_id == task.id))).scalars().all()
    assert not any(notice.status == "pending" for notice in notices)
    blocks = (await session.execute(select(PlanBlock).where(PlanBlock.commitment_id == task.id))).scalars().all()
    assert not any(block.status in {"suggested", "accepted"} and block.end_at > source.now for block in blocks)
    await source.observe("receipt", "submission", {"work_external_key": "assignment", "attempt_key": "1",
        "state": "missing"}, "old", at=source.now + timedelta(minutes=15))
    submission = (await session.execute(select(AcademicSubmission))).scalars().one()
    assert submission.state == "submitted"
    assert len((await session.execute(select(AcademicSubmissionState))).scalars().all()) == 2
    await session.refresh(task)
    assert task.status == "completed"
    assert task.data["completion_verification"]["verified"] is True
    work = (await session.execute(select(AcademicWork))).scalars().one()
    manual = await async_client.post(f"/api/v1/school/work/{work.id}/outcome", json={
        "state": "finished",
    })
    assert manual.status_code == 200, manual.text
    await session.refresh(task)
    assert task.data["completion_verification"]["verified"] is True
    assert (await session.execute(select(RawLog))).scalars().all()


@pytest.mark.integration
@pytest.mark.parametrize("trusted, policy, deadline", [
    (True, "review", True), (True, "verified_source", False), (False, "verified_source", True),
])
async def test_verification_acceptance_and_known_deadlines_are_separate(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
    trusted: bool, policy: str, deadline: bool,
) -> None:
    source = SchoolSource(session, mock_user, trusted=trusted)
    await source.initialize()
    source.connection.config = {**source.connection.config, "assignment_acceptance": policy}
    session.add(source.connection)
    await session.commit()
    await source.observe("assignment", "work", {"course_external_key": "course", "title": "Lab worksheet",
        "due_at": (source.now + timedelta(days=2)).isoformat() if deadline else None}, "1")
    workload = (await async_client.get("/api/v1/workload")).json()
    assert workload["items"][0]["status"] == "suggested"
    assert workload["items"][0]["source_verified"] is trusted
    assert workload["items"][0]["user_confirmed"] is False
    assert workload["pending_decisions"] == 1 and workload["next_action"] is None


@pytest.mark.integration
async def test_a_stale_step_is_rejected_and_explicit_feedback_changes_the_next_suggestion(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    source = SchoolSource(session, mock_user, trusted=True)
    await source.initialize()
    await source.assignment()
    task = (await session.execute(select(Commitment))).scalars().one()
    step = (await async_client.get("/api/v1/workload")).json()["next_action"]["step"]
    await source.assignment("2", due_days=3, at=source.now + timedelta(minutes=1))
    stale = await async_client.post("/api/v1/focus/start", json={"commitment_id": str(task.id),
        "step_token": step["token"], "planned_minutes": step["start_minutes"]})
    assert stale.status_code == 409
    step = (await async_client.get("/api/v1/workload")).json()["next_action"]["step"]
    started = await async_client.post("/api/v1/focus/start", json={"commitment_id": str(task.id),
        "step_token": step["token"], "planned_minutes": step["start_minutes"]})
    assert started.status_code == 201, started.text
    finished = await async_client.post(f"/api/v1/focus/{started.json()['id']}/finish", json={
        "status": "blocked", "suggestion_helpful": False, "note": "I need the missing handout",
    })
    assert finished.status_code == 200, finished.text
    # A request outside the still accepted study block can suggest a different start.
    item = await session.get(WorkSession, uuid.UUID(started.json()["id"]))
    assert item.data["suggestion_helpful"] is False and item.data["suggested_step"]["token"] == step["token"]
    from app.services.next_steps import suggest_next_step

    await session.refresh(task)
    changed = await suggest_next_step(session, task, step["start_minutes"])
    assert changed["title"] != step["title"] and "blocking" in changed["title"]
    assert changed["grounded"] is False and changed["uncertainty"]


@pytest.mark.integration
async def test_uncertain_discoveries_are_visible_and_review_preserves_last_accepted_task(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    source = SchoolSource(session, mock_user, trusted=False)
    await source.initialize()
    await source.assignment()
    task = (await session.execute(select(Commitment))).scalars().one()
    work = (await async_client.get("/api/v1/workload")).json()
    assert work["items"][0]["status"] == "suggested" and work["next_action"] is None
    assert work["pending_decisions"] == 1
    # AT/AR: an unconfirmed high-stakes deadline may earn one hedged
    # provisional alert (lead or named digest), never a tracked
    # reminder notification.
    notices = (await async_client.get("/api/v1/notifications")).json()
    assert [n["kind"] for n in notices] == ["inbox_escalation"]
    assert "not confirmed" in notices[0]["title"]
    review = (await session.execute(select(ReviewItem))).scalars().one()
    accepted = await async_client.post(f"/api/v1/inbox/{review.id}/decision", json={"decision": "accept"})
    assert accepted.status_code == 200, accepted.text
    await source.assignment("2", due_days=3, at=source.now + timedelta(minutes=5))
    await session.refresh(task)
    assert task.status == "planned" and task.due_at == source.now + timedelta(days=2)
    update = (await session.execute(select(ReviewItem).where(ReviewItem.status == "pending"))).scalars().one()
    accepted = await async_client.post(f"/api/v1/inbox/{update.id}/decision", json={"decision": "accept"})
    assert accepted.status_code == 200, accepted.text
    await session.refresh(task)
    assert task.due_at == source.now + timedelta(days=3) and task.data["user_confirmed"] is True
    assert not task.data["source_verified"]
    assert len((await session.execute(select(Commitment))).scalars().all()) == 1


@pytest.mark.integration
@pytest.mark.parametrize("source_first", [False, True])
async def test_screenshot_and_connector_corroborate_one_task_and_disabling_school_keeps_it(
    session: AsyncSession, mock_user: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    source_first: bool,
) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", False)
    source = SchoolSource(session, mock_user, trusted=True)
    await source.initialize()
    if source_first:
        await source.assignment()
    course_id = (await session.execute(select(AcademicSourceLink).where(
        AcademicSourceLink.object_type == "course_section",
    ))).scalars().one().object_id
    due = source.now + timedelta(days=2)
    text = f"Lab worksheet due {due.isoformat()}."
    attachment = FileAttachment(owner_user_id=mock_user.id, filename="worksheet.jpg", stored_path="worksheet.jpg",
        mime_type="image/jpeg", size_bytes=5, content_hash=uuid.uuid4().hex)
    capture = Capture(user_id=mock_user.id, kind="photo", captured_at=source.now, timezone="UTC",
                      context_hints={"course_section_id": str(course_id)})
    session.add_all([attachment, capture])
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id))
    await session.commit()
    monkeypatch.setattr("app.services.artifacts.UPLOAD_DIR", tmp_path)
    (tmp_path / "worksheet.jpg").write_bytes(b"image")
    generic = ExtractedMemory(commitments=[ExtractedCommitment(title="Lab worksheet", due_at=due.isoformat(),
        original_due_phrase=due.isoformat(), evidence_quote=text, confidence=0.99,
        owner_obligation=True)])
    academic = json.dumps({"schoolwork": [{"title": "Lab worksheet", "kind": "assignment", "confidence": 0.99,
        "original_due_phrase": due.isoformat(), "evidence_quote": text, "date_precision": "exact"}]})
    with patch("app.services.artifacts.extract_content", AsyncMock(return_value=[(text, "ocr", {"page": 1})])), \
         patch("app.services.artifacts.extract_memory", AsyncMock(return_value=generic)), \
         patch("app.services.academic_extraction.call_llm", AsyncMock(return_value=academic)):
        await process_artifact(session, attachment.id)
    reviews = list((await session.execute(select(ReviewItem).where(ReviewItem.status == "pending"))).scalars())
    from app.services.inbox import decide_review_item

    if source_first:
        assert reviews == []
    else:
        assert len(reviews) == 1
        await decide_review_item(session, reviews[0], "accept")
    await session.commit()
    before = (await session.execute(select(Commitment))).scalars().one()
    await source.assignment()
    after = (await session.execute(select(Commitment))).scalars().one()
    assert after.id == before.id
    assert after.source_file_id == attachment.id or str(attachment.id) in after.data["supporting_file_ids"]
    assert after.source_record_id is not None and after.data["supporting_sources"]
    area = (await session.execute(select(LifeArea).where(LifeArea.slug == "school"))).scalars().one()
    area.is_active = False
    session.add(area)
    await session.commit()
    monkeypatch.setattr(capture_hooks, "observers", ())
    monkeypatch.setattr(planning_inputs, "contributors", ())
    workload = await current_workload(session, owner_user_id=mock_user.id, now=source.now + timedelta(days=200))
    assert workload["items"][0]["id"] == str(after.id) and workload["items"][0]["is_overdue"]
    assert await session.get(Capture, capture.id) is not None
    assert await session.get(FileAttachment, attachment.id) is not None
    assert len((await session.execute(select(AcademicWork))).scalars().all()) == 1


@pytest.mark.integration
async def test_authoritative_source_defaults_to_actionable_workload(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    source = SchoolSource(session, mock_user, trusted=True)
    await source.initialize()
    source.connection.config = {
        key: value for key, value in source.connection.config.items()
        if key != "assignment_acceptance"
    }
    session.add(source.connection)
    await session.commit()
    await source.assignment()

    task = (await session.execute(select(Commitment))).scalars().one()
    assert task.status == "planned"
    work = (await async_client.get("/api/v1/workload")).json()
    assert work["next_action"] is not None
    assert work["next_action"]["commitment_id"] == str(task.id)


@pytest.mark.integration
async def test_user_reported_progress_finish_and_submission_are_distinct(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    source = SchoolSource(session, mock_user, trusted=True)
    await source.initialize()
    await source.assignment()
    task = (await session.execute(select(Commitment))).scalars().one()
    work = (await session.execute(select(AcademicWork))).scalars().one()

    worked = await async_client.post(f"/api/v1/school/work/{work.id}/outcome", json={
        "state": "worked", "minutes": 12, "note": "Read the first page",
    })
    assert worked.status_code == 200, worked.text
    await session.refresh(task)
    assert task.status == "in_progress"
    progress = (await session.execute(select(CommitmentProgress))).scalars().one()
    assert progress.amount == 12 and progress.confirmation_state == "confirmed"
    assert progress.origin == "user"

    finished = await async_client.post(f"/api/v1/school/work/{work.id}/outcome", json={
        "state": "finished",
    })
    assert finished.status_code == 200, finished.text
    await session.refresh(task)
    assert task.status == "in_progress"
    assert task.data["fulfillment_pending"] is True
    assert task.data["completion_verification"]["state"] == "finished"
    assert task.data["completion_verification"]["verified"] is False

    submitted = await async_client.post(f"/api/v1/school/work/{work.id}/outcome", json={
        "state": "submitted",
    })
    assert submitted.status_code == 200, submitted.text
    await session.refresh(task)
    assert task.data["completion_verification"]["state"] == "submitted"
    assert task.data["completion_verification"]["verified"] is False
    submission = (await session.execute(select(AcademicSubmission))).scalars().one()
    assert submission.state == "submitted" and submission.is_inferred is True
    assert submission.source_record_id is None


@pytest.mark.integration
async def test_manual_teams_style_work_grounds_the_first_step_in_pasted_instructions(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    source = SchoolSource(session, mock_user, trusted=True)
    await source.initialize()
    course = (await session.execute(select(AcademicWork))).scalars().all()
    assert not course
    course_link = (await session.execute(select(AcademicSourceLink).where(
        AcademicSourceLink.object_type == "course_section",
    ))).scalars().one()
    created = await async_client.post("/api/v1/school/work", json={
        "course_section_id": str(course_link.object_id),
        "title": "Teams lab worksheet",
        "description": "Read the lab handout and answer question 1 before starting the rest.",
        "due_at": (source.now + timedelta(days=2)).isoformat(),
        "estimate_min_minutes": 20,
        "estimate_max_minutes": 40,
        "submission_method": "Upload to Teams",
        "data": {"user_confirmed": True, "source": "manual"},
    })
    assert created.status_code == 201, created.text
    work_id = created.json()["academic_work"]["id"]
    workload = (await async_client.get("/api/v1/workload")).json()
    assert workload["next_action"]["step"]["grounded"] is True
    assert "Read the lab handout" in workload["next_action"]["step"]["evidence_quote"]
    assert workload["next_action"]["step"]["source"]["type"] == "commitment_description"
    # The manual entry is a school commitment, not a second task system.
    assert len((await session.execute(select(Commitment))).scalars().all()) == 1
    assert (await async_client.get(f"/api/v1/school/work/{work_id}")).status_code == 200
