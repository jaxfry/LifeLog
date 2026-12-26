import json
import uuid
from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.config import Extension
from app.models.context import ContextLink, LifeArea
from app.models.files import Commitment
from app.models.ingest import Event, RawLog
from app.models.school import AcademicSourceLink, AcademicSubmissionState, AcademicWork, LearningObjective
from app.models.sources import SourceConnection, SourceRecord
from app.services.school_reconciliation import reconcile_school_observation
from app.services.tools import execute_tool
from lifelog_sdk import AcademicWorkObservation, validate_school_observation


async def _persist_user(session, user) -> None:
    session.add(user)
    await session.commit()


@pytest.mark.unit
@pytest.mark.parametrize("phrase, zone", [
    ("Friday or Monday", "UTC"), ("today or tomorrow", "UTC"),
    ("tomorrow", "Imaginary/Timezone"),
])
def test_ambiguous_dates_and_invalid_timezone_stay_unknown(phrase: str, zone: str) -> None:
    from app.services.academic_dates import resolve_academic_date_phrase

    assert resolve_academic_date_phrase(
        phrase, observed_at=datetime(2026, 9, 3), timezone_name=zone,
    ) == (None, "unknown")


@pytest.mark.unit
def test_academic_date_resolution_is_deterministic_and_rejects_conflicts():
    from app.services.academic_dates import resolve_academic_date_phrase

    observed = datetime(2026, 8, 30, 19)
    resolved, precision = resolve_academic_date_phrase(
        "due Friday September 18 at 3:00 PM",
        observed_at=observed,
        timezone_name="America/Vancouver",
    )
    assert resolved == datetime(2026, 9, 18, 22)
    assert precision == "exact"
    unresolved, precision = resolve_academic_date_phrase(
        "due Thursday September 18 at 3:00 PM",
        observed_at=observed,
        timezone_name="America/Vancouver",
    )
    assert unresolved is None
    assert precision == "unknown"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_school_setup_course_work_submission_and_today(
    async_client,
    session,
    mock_user,
    monkeypatch,
):
    # Timetable materialization is relative to today, not the test runner's date.
    monkeypatch.setattr("app.services.school._utcnow", lambda: datetime(2026, 8, 30))
    await _persist_user(session, mock_user)
    term_response = await async_client.post(
        "/api/v1/school/setup",
        json={
            "name": "Grade 12 — 2026/27",
            "timezone": "America/Vancouver",
            "starts_on": "2026-09-08",
            "ends_on": "2027-06-25",
        },
    )
    assert term_response.status_code == 201, term_response.text
    term = term_response.json()
    area = (
        await session.execute(
            select(LifeArea).where(
                LifeArea.user_id == mock_user.id,
                LifeArea.slug == "school",
            )
        )
    ).scalars().one()
    assert term["life_area_id"] == str(area.id)

    course_response = await async_client.post(
        "/api/v1/school/courses",
        json={
            "term_id": term["id"],
            "display_name": "Calculus 12",
            "code": "CALC12",
            "room": "204",
            "color": "#7c3aed",
        },
    )
    assert course_response.status_code == 201, course_response.text
    course = course_response.json()

    pattern_response = await async_client.post(
        f"/api/v1/school/courses/{course['id']}/meeting-patterns",
        json={
            "weekday": 1,
            "starts_at": "09:00:00",
            "ends_at": "10:20:00",
            "effective_from": "2026-09-08",
            "effective_until": "2026-12-15",
            "room": "204",
        },
    )
    assert pattern_response.status_code == 201, pattern_response.text
    meetings_response = await async_client.get("/api/v1/school/meetings")
    assert meetings_response.status_code == 200
    meetings = meetings_response.json()
    assert meetings
    assert meetings[0]["meeting_pattern_id"] == pattern_response.json()["id"]
    assert meetings[0]["scheduled_start_at"] == "2026-09-08T16:00:00"
    from app.services.school import materialize_upcoming_meetings

    assert await materialize_upcoming_meetings(
        session,
        owner_user_id=mock_user.id,
        now=datetime(2026, 8, 30),
    ) == 0

    work_response = await async_client.post(
        "/api/v1/school/work",
        json={
            "course_section_id": course["id"],
            "title": "Limits worksheet",
            "description": "Questions 1-20",
            "kind": "assignment",
            "due_at": "2026-09-11T22:59:00Z",
            "estimate_min_minutes": 30,
            "estimate_max_minutes": 60,
        },
    )
    assert work_response.status_code == 201, work_response.text
    work_view = work_response.json()
    assert work_view["commitment"]["data"]["life_area"] == "school"
    detail_response = await async_client.get(
        f"/api/v1/school/work/{work_view['academic_work']['id']}"
    )
    assert detail_response.status_code == 200
    assert detail_response.json()["course"]["display_name"] == "Calculus 12"
    course_detail = await async_client.get(f"/api/v1/school/courses/{course['id']}")
    assert course_detail.status_code == 200
    assert len(course_detail.json()["meeting_patterns"]) == 1

    submission_response = await async_client.post(
        f"/api/v1/school/work/{work_view['academic_work']['id']}/submission-state",
        json={"state": "submitted", "observed_at": "2026-09-11T20:00:00Z"},
    )
    assert submission_response.status_code == 201, submission_response.text
    assert submission_response.json()["state"] == "submitted"

    today = await async_client.get(
        "/api/v1/school/today",
        params={"now": "2026-09-10T12:00:00Z"},
    )
    assert today.status_code == 200, today.text
    assert today.json()["open_work"][0]["commitment"]["title"] == "Limits worksheet"
    assert today.json()["overdue_count"] == 0

    persisted_work = (await session.execute(select(AcademicWork))).scalars().one()
    commitment = await session.get(Commitment, persisted_work.commitment_id)
    assert commitment is not None and commitment.owner_user_id == mock_user.id
    assert len((await session.execute(select(AcademicSubmissionState))).scalars().all()) == 1
    linked_types = {
        link.target_type
        for link in (
            await session.execute(select(ContextLink).where(ContextLink.life_area_id == area.id))
        ).scalars().all()
    }
    assert {"academic_term", "course_section", "entity", "commitment", "academic_work"} <= linked_types


@pytest.mark.asyncio
@pytest.mark.integration
async def test_school_routes_reject_cross_owner_links(async_client, session, mock_user):
    await _persist_user(session, mock_user)
    other = User(
        id=uuid.uuid4(),
        email="other-school-owner@example.com",
        username="other-school-owner",
        hashed_password="not-used",
    )
    session.add(other)
    await session.commit()

    from app.services.school import create_term

    other_term = await create_term(
        session,
        owner_user_id=other.id,
        name="Someone else's term",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 1),
        timezone="America/Vancouver",
    )
    await session.commit()
    response = await async_client.post(
        "/api/v1/school/courses",
        json={"term_id": str(other_term.id), "display_name": "Private course"},
    )
    assert response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.integration
async def test_class_capture_context_links_owned_meeting(async_client, session, mock_user):
    from app.services.school import create_class_meeting, create_course_section, create_term

    await _persist_user(session, mock_user)
    term = await create_term(
        session,
        owner_user_id=mock_user.id,
        name="Grade 12",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 30),
        timezone="America/Vancouver",
    )
    course = await create_course_section(
        session,
        owner_user_id=mock_user.id,
        term_id=term.id,
        display_name="Calculus 12",
    )
    meeting = await create_class_meeting(
        session,
        owner_user_id=mock_user.id,
        course_section_id=course.id,
        scheduled_start_at=datetime(2026, 9, 8, 16),
    )
    await session.commit()

    response = await async_client.post(
        "/api/v1/captures/drafts",
        json={
            "kind": "audio",
            "intent": "class_capture",
            "context_hints": {
                "course_section_id": str(course.id),
                "class_meeting_id": str(meeting.id),
            },
        },
    )
    assert response.status_code == 201
    await session.refresh(meeting)
    assert meeting.capture_id == uuid.UUID(response.json()["capture"]["id"])
    assert meeting.status == "recording"
    detail = await async_client.get(f"/api/v1/school/meetings/{meeting.id}")
    assert detail.status_code == 200
    assert detail.json()["capture"]["id"] == str(meeting.capture_id)

    other = User(
        email="capture-owner@example.com",
        username="capture-owner",
        hashed_password="x",
    )
    session.add(other)
    await session.commit()
    other_term = await create_term(
        session,
        owner_user_id=other.id,
        name="Other term",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 30),
        timezone="UTC",
    )
    other_course = await create_course_section(
        session,
        owner_user_id=other.id,
        term_id=other_term.id,
        display_name="Other class",
    )
    await session.commit()
    rejected = await async_client.post(
        "/api/v1/captures/drafts",
        json={
            "kind": "audio",
            "context_hints": {"course_section_id": str(other_course.id)},
        },
    )
    assert rejected.status_code == 400


@pytest.mark.asyncio
@pytest.mark.unit
async def test_school_observation_contract_tracks_present_fields_and_revisions():
    observed_at = datetime.now(UTC)
    observation = validate_school_observation(
        {
            "contract": "school.work.observed.v1",
            "external_key": "assignment-42",
            "external_revision": "rev-7",
            "source_updated_at": observed_at.isoformat(),
            "occurred_at": observed_at.isoformat(),
            "data": {
                "title": "Read chapter 3",
                "course_external_key": "english-12",
                "due_at": (observed_at + timedelta(days=2)).isoformat(),
            },
            "present_fields": ["title", "course_external_key", "due_at"],
        }
    )
    assert isinstance(observation, AcademicWorkObservation)
    assert observation.external_key == "assignment-42"
    assert "due_at" in observation.present_fields
    with pytest.raises(ValueError, match="present_fields"):
        validate_school_observation(
            {
                "contract": "school.work.observed.v1",
                "external_key": "assignment-42",
                "external_revision": "rev-8",
                "source_updated_at": observed_at.isoformat(),
                "occurred_at": observed_at.isoformat(),
                "data": {"title": "Read chapter 3"},
                "present_fields": ["due_at"],
            }
        )


@pytest.mark.asyncio
@pytest.mark.integration
async def test_school_source_observations_reconcile_and_review_consequential_revisions(
    session,
    mock_user,
):
    await _persist_user(session, mock_user)
    session.add(Extension(id="com.test.school", version="1", config={}))
    await session.flush()
    connection = SourceConnection(
        user_id=mock_user.id,
        extension_id="com.test.school",
        name="Test LMS",
        config={"timezone": "America/Vancouver"},
    )
    session.add(connection)
    await session.flush()

    async def observe(external_key: str, contract: str, data: dict, revision: str):
        record = (
            await session.execute(
                select(SourceRecord).where(
                    SourceRecord.connection_id == connection.id,
                    SourceRecord.external_key == external_key,
                )
            )
        ).scalars().first()
        if record is None:
            record = SourceRecord(connection_id=connection.id, external_key=external_key)
            session.add(record)
            await session.flush()
        raw_log = RawLog(
            owner_user_id=mock_user.id,
            device_id="source:test",
            extension_id=connection.extension_id,
            source_connection_id=connection.id,
            source_record_id=record.id,
            external_key=external_key,
            external_revision=revision,
            payload={},
            payload_hash=f"hash-{external_key}-{revision}",
        )
        session.add(raw_log)
        await session.flush()
        event = Event(
            owner_user_id=mock_user.id,
            source_log_id=raw_log.id,
            event_type=contract,
            start_time=datetime(2026, 9, 1),
            data={
                "external_key": external_key,
                "external_revision": revision,
                "data": data,
                "present_fields": list(data),
            },
        )
        session.add(event)
        await session.flush()
        assert await reconcile_school_observation(session, event, raw_log)
        return record

    await observe(
        "course-calc",
        "school.course_section.observed.v1",
        {
            "display_name": "Calculus 12",
            "code": "CALC12",
            "term_name": "Grade 12",
            "term_starts_on": "2026-09-01",
            "term_ends_on": "2027-06-30",
        },
        "1",
    )
    work_record = await observe(
        "work-limits",
        "school.work.observed.v1",
        {
            "course_external_key": "course-calc",
            "title": "Limits worksheet",
            "kind": "assignment",
            "due_at": "2026-09-12T22:00:00Z",
        },
        "1",
    )
    link = (
        await session.execute(
            select(AcademicSourceLink).where(
                AcademicSourceLink.source_record_id == work_record.id,
                AcademicSourceLink.object_type == "academic_work",
            )
        )
    ).scalars().one()
    original_work_id = link.object_id
    from app.models.context import ReviewItem
    from app.services.inbox import decide_review_item

    initial_review = (await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "commitment_acceptance",
    ))).scalars().one()
    await decide_review_item(session, initial_review, "accept")

    await observe(
        "work-limits",
        "school.work.observed.v1",
        {
            "course_external_key": "course-calc",
            "title": "Limits worksheet",
            "kind": "assignment",
            "due_at": "2026-09-14T22:00:00Z",
        },
        "2",
    )
    await session.refresh(link)
    assert link.object_id == original_work_id

    review = (await session.execute(select(ReviewItem).where(ReviewItem.status == "pending"))).scalars().one()
    assert review.kind == "commitment_update"
    assert review.consequential is True
    assert review.payload["changes"]["due_at"] == "2026-09-14T22:00:00"
    original = await session.get(AcademicWork, original_work_id)
    accepted_task = await session.get(Commitment, original.commitment_id)
    assert accepted_task.due_at == datetime(2026, 9, 12, 22)

    meeting_record = await observe(
        "meeting-calc-1",
        "school.meeting.observed.v1",
        {
            "course_external_key": "course-calc",
            "scheduled_start_at": "2026-09-15T17:00:00Z",
            "scheduled_end_at": "2026-09-15T18:20:00Z",
            "status": "scheduled",
        },
        "1",
    )
    meeting_link = (
        await session.execute(
            select(AcademicSourceLink).where(
                AcademicSourceLink.source_record_id == meeting_record.id,
                AcademicSourceLink.object_type == "class_meeting",
            )
        )
    ).scalars().one()
    from app.models.school import ClassMeeting

    meeting = await session.get(ClassMeeting, meeting_link.object_id)
    assert meeting is not None and meeting.status == "scheduled"

    await observe(
        "result-limits",
        "school.result.observed.v1",
        {
            "work_external_key": "work-limits",
            "attempt_key": "1",
            "score": 18,
            "points_possible": 20,
            "percentage": 90,
            "grade": "A",
        },
        "1",
    )
    from app.models.school import AcademicSubmission

    result = (await session.execute(select(AcademicSubmission))).scalars().one()
    assert result.state == "graded"
    assert result.data["percentage"] == 90

    material_record = await observe(
        "material-limits-notes",
        "school.material.observed.v1",
        {
            "course_external_key": "course-calc",
            "title": "Limits notes",
            "description": "Teacher handout",
            "url": "https://school.example/materials/limits",
        },
        "1",
    )
    from app.models.evidence import EvidenceDocument

    material_link = (
        await session.execute(
            select(AcademicSourceLink).where(
                AcademicSourceLink.source_record_id == material_record.id,
                AcademicSourceLink.object_type == "evidence_document",
            )
        )
    ).scalars().one()
    material = await session.get(EvidenceDocument, material_link.object_id)
    assert material is not None
    assert material.structure["course_section_id"] == str(meeting.course_section_id)
    assert "Limits notes" in material.full_text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_school_assistant_tools_read_canonical_owner_scoped_state(
    session,
    mock_user,
):
    from app.services.school import create_academic_work, create_course_section, create_term

    await _persist_user(session, mock_user)
    term = await create_term(
        session,
        owner_user_id=mock_user.id,
        name="Grade 12",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 30),
        timezone="America/Vancouver",
    )
    course = await create_course_section(
        session,
        owner_user_id=mock_user.id,
        term_id=term.id,
        display_name="Physics 12",
    )
    await create_academic_work(
        session,
        owner_user_id=mock_user.id,
        course_section_id=course.id,
        title="Momentum problems",
        due_at=datetime(2026, 9, 15),
        estimate_min_minutes=30,
        estimate_max_minutes=45,
    )
    await session.commit()

    today = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="school_today",
        arguments={"now": "2026-09-10T12:00:00Z"},
    )
    assert today["open_work"][0]["title"] == "Momentum problems"
    work = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="inspect_schoolwork",
        arguments={"course_name": "Physics", "timezone": "America/Vancouver"},
    )
    assert work["schoolwork"][0]["estimate_max_minutes"] == 45
    assert work["schoolwork"][0]["due_at"] == "2026-09-15T00:00:00+00:00"
    assert work["schoolwork"][0]["due_at_local"] == "2026-09-14T17:00:00-07:00"
    mistyped_course = await execute_tool(
        session, user_id=mock_user.id, area_id=None,
        name="inspect_schoolwork", arguments={"course_name": "Momentum problems"},
    )
    assert mistyped_course["schoolwork"] == []
    assert "Retry without course_name" in mistyped_course["empty_result_hint"]
    broadened = await execute_tool(
        session, user_id=mock_user.id, area_id=None,
        name="inspect_schoolwork", arguments={},
    )
    assert broadened["schoolwork"][0]["title"] == "Momentum problems"
    evidence = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="inspect_course_evidence",
        arguments={"course_name": "Physics", "query": "momentum"},
    )
    assert evidence["evidence"] == []
    assert "Do not infer" in evidence["coverage_warning"]
    courses = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="list_courses",
        arguments={},
    )
    assert courses["courses"][0]["name"] == "Physics 12"
    workload = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="calculate_school_workload",
        arguments={},
    )
    assert workload["total_known_remaining_minutes"] == 45
    practice = await execute_tool(
        session,
        user_id=mock_user.id,
        area_id=None,
        name="generate_grounded_practice",
        arguments={"course_name": "Physics", "topic": "momentum"},
    )
    assert practice["questions"] == []
    assert "Do not create" in practice["instruction"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_calendar_event_conservatively_becomes_class_meeting(session, mock_user):
    from app.models.school import ClassMeeting
    from app.services.school import create_course_section, create_term

    await _persist_user(session, mock_user)
    term = await create_term(
        session,
        owner_user_id=mock_user.id,
        name="Grade 12",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 30),
        timezone="America/Vancouver",
    )
    course = await create_course_section(
        session,
        owner_user_id=mock_user.id,
        term_id=term.id,
        display_name="Chemistry 12",
        code="CHEM12",
    )
    raw_log = RawLog(
        owner_user_id=mock_user.id,
        device_id="ios-calendar",
        extension_id="com.lifelog.ios",
        payload={},
        payload_hash="calendar-log",
    )
    session.add(raw_log)
    await session.flush()
    event = Event(
        owner_user_id=mock_user.id,
        source_log_id=raw_log.id,
        event_type="calendar",
        start_time=datetime(2026, 9, 10, 17),
        end_time=datetime(2026, 9, 10, 18, 20),
        data={"title": "CHEM12 - Lab"},
    )
    session.add(event)
    await session.flush()
    assert await reconcile_school_observation(session, event, raw_log)
    meeting = (await session.execute(select(ClassMeeting))).scalars().one()
    assert meeting.course_section_id == course.id
    assert meeting.source_event_id == event.id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_academic_extraction_requires_exact_grounding_and_inbox_acceptance(
    session,
    mock_user,
    monkeypatch,
):
    from app.models.context import ReviewItem
    from app.models.evidence import EvidenceDocument, EvidenceSpan
    from app.models.files import ContentChunk, FileAttachment, MemoryProposal, Notification
    from app.services.academic_extraction import extract_academic_memory
    from app.services.inbox import decide_review_item
    from app.services.school import create_course_section, create_term

    await _persist_user(session, mock_user)
    term = await create_term(
        session,
        owner_user_id=mock_user.id,
        name="Grade 12",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 30),
        timezone="America/Vancouver",
    )
    course = await create_course_section(
        session,
        owner_user_id=mock_user.id,
        term_id=term.id,
        display_name="English 12",
    )
    attachment = FileAttachment(
        owner_user_id=mock_user.id,
        filename="handout.txt",
        stored_path="handout.txt",
        mime_type="text/plain",
        size_bytes=100,
        content_hash="academic-handout",
    )
    session.add(attachment)
    await session.flush()
    text = "Essay outline due Friday September 18 at 3:00 PM. Include three quotations."
    chunk = ContentChunk(
        file_id=attachment.id,
        sequence=0,
        content=text,
        content_type="document_text",
        locator={"page": 1},
    )
    session.add(chunk)
    document = EvidenceDocument(
        owner_user_id=mock_user.id,
        source_file_id=attachment.id,
        kind="document",
        full_text=text,
        source_content_hash=attachment.content_hash,
        parser="test",
        parser_version="1",
        derivation_key="academic-test",
    )
    session.add(document)
    await session.flush()
    span = EvidenceSpan(
        document_id=document.id,
        source_chunk_id=chunk.id,
        sequence=0,
        text=text,
        char_start=0,
        char_end=len(text),
        page_number=1,
        locator={"page": 1},
        content_hash="span-academic",
    )
    session.add(span)
    await session.flush()

    generic = Commitment(owner_user_id=mock_user.id, title="Essay outline", due_at=datetime(2026, 9, 18, 22),
                         source_file_id=attachment.id, source_chunk_id=chunk.id)
    session.add(generic)
    proposal = MemoryProposal(file_id=attachment.id, chunk_id=chunk.id, kind="commitment",
                              payload={"title": "Essay outline"}, evidence_quote=text, confidence=0.8,
                              extractor="core.artifact_memory")
    session.add(proposal)
    await session.flush()
    old_notice = Notification(owner_user_id=mock_user.id, commitment_id=generic.id,
                              title=generic.title, scheduled_for=datetime(2026, 9, 17, 22))
    session.add(old_notice)
    await session.flush()

    async def fake_llm(**_kwargs):
        return json.dumps(
            {
                "schoolwork": [
                    {
                        "title": "Essay outline",
                        "kind": "assignment",
                        "due_at": "2026-09-18T15:00:00-07:00",
                        "original_due_phrase": "due Friday September 18 at 3:00 PM",
                        "date_precision": "exact",
                        "timezone_assumption": "America/Vancouver",
                        "evidence_quote": "Essay outline due Friday September 18 at 3:00 PM.",
                        "confidence": 0.97,
                    }
                ],
                "learning_objectives": [
                    {
                        "description": "Use three quotations as evidence",
                        "evidence_quote": "Include three quotations.",
                        "confidence": 0.95,
                    }
                ],
            }
        )

    monkeypatch.setattr("app.services.academic_extraction.call_llm", fake_llm)
    created = await extract_academic_memory(
        session,
        owner_user_id=mock_user.id,
        attachment=attachment,
        course=course,
        chunks=[chunk],
        evidence_spans={chunk.id: span},
        timezone=term.timezone,
    )
    assert created == 2
    review = (await session.execute(select(ReviewItem))).scalars().one()
    assert review.status == "pending"
    assert proposal.status == "rejected"
    assert proposal.payload["resolution"] == "delegated_to_school_review"
    assert old_notice.status == "cancelled"
    await decide_review_item(session, review, "accept")
    work = (await session.execute(select(AcademicWork))).scalars().one()
    commitment = await session.get(Commitment, work.commitment_id)
    assert commitment is not None and commitment.status == "planned"
    assert commitment.id == generic.id
    assert len((await session.execute(select(Commitment))).scalars().all()) == 1
    assert commitment.data["evidence_span_id"] == str(span.id)
    objective = (await session.execute(select(LearningObjective))).scalars().one()
    assert objective.description == "Use three quotations as evidence"
    assert objective.evidence_span_id == span.id
    # The same grounded assignment in another extraction corroborates its
    # existing obligation without another Inbox chore or duplicate work.
    repeated = await extract_academic_memory(
        session, owner_user_id=mock_user.id, attachment=attachment, course=course, chunks=[chunk],
        evidence_spans={chunk.id: span}, timezone=term.timezone,
    )
    assert repeated == 0
    assert len((await session.execute(select(AcademicWork))).scalars().all()) == 1
    assert str(span.id) in commitment.data["corroborating_evidence_span_ids"]


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("shared", [False, True])
async def test_class_recap_keeps_exact_timestamped_evidence(
    async_client,
    session,
    mock_user,
    monkeypatch,
    shared,
):
    from app.core.config import settings
    from app.models.captures import Capture, CaptureArtifact
    from app.models.evidence import EvidenceDocument, EvidenceSpan
    from app.models.files import ContentChunk, FileAttachment
    from app.models.intelligence import MemorySummary
    from app.services.school import create_class_meeting, create_course_section, create_term
    from app.services.school_recaps import maybe_generate_class_recap

    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", shared)

    await _persist_user(session, mock_user)
    term = await create_term(
        session,
        owner_user_id=mock_user.id,
        name="Grade 12",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 30),
        timezone="America/Vancouver",
    )
    course = await create_course_section(
        session,
        owner_user_id=mock_user.id,
        term_id=term.id,
        display_name="Physics 12",
    )
    capture = Capture(user_id=mock_user.id, kind="audio", captured_at=datetime(2026, 9, 8, 16))
    session.add(capture)
    await session.flush()
    meeting = await create_class_meeting(
        session,
        owner_user_id=mock_user.id,
        course_section_id=course.id,
        capture_id=capture.id,
        scheduled_start_at=datetime(2026, 9, 8, 16),
    )
    attachment = FileAttachment(
        owner_user_id=mock_user.id,
        filename="class.m4a",
        stored_path="class.m4a",
        mime_type="audio/mp4",
        size_bytes=100,
        content_hash="class-recap-file",
        processing_status="ready",
        is_processed=True,
    )
    session.add(attachment)
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id, role="audio_segment", sequence=0))
    chunk = ContentChunk(
        file_id=attachment.id,
        sequence=0,
        content="The acceleration due to gravity is 9.8 metres per second squared.",
        content_type="transcript",
        locator={"start_seconds": 125.0, "end_seconds": 130.0},
    )
    session.add(chunk)
    document = EvidenceDocument(
        owner_user_id=mock_user.id,
        source_file_id=attachment.id,
        capture_id=capture.id,
        kind="transcript",
        full_text=chunk.content,
        source_content_hash=attachment.content_hash,
        parser="test",
        parser_version="1",
        derivation_key="class-recap-document",
    )
    session.add(document)
    await session.flush()
    span = EvidenceSpan(
        document_id=document.id,
        source_chunk_id=chunk.id,
        sequence=0,
        text=chunk.content,
        start_seconds=125.0,
        end_seconds=130.0,
        locator=chunk.locator,
        content_hash="class-recap-span",
    )
    session.add(span)
    await session.flush()

    async def fake_llm(**_kwargs):
        return json.dumps(
            {
                "points": [
                    {
                        "statement": "The lesson used 9.8 m/s² for gravitational acceleration.",
                        "evidence_span_id": str(span.id),
                        "evidence_quote": "acceleration due to gravity is 9.8 metres per second squared",
                    }
                ]
            }
        )

    if shared:
        from app.models.intelligence import MemoryReading

        reading = MemoryReading(owner_user_id=mock_user.id, source_type="evidence_document",
            source_id=document.id, capture_id=capture.id, evidence_document_id=document.id, evidence_span_id=span.id,
            reader="core.incremental_interpretation", reader_version="3", derivation_key=uuid.uuid4().hex,
            observations=[{"statement": "The lesson used 9.8 m/s² for gravitational acceleration.",
                "quote": "acceleration due to gravity is 9.8 metres per second squared", "grounding_exact": True}])
        session.add(reading)
        await session.flush()
        monkeypatch.setattr("app.services.school_recaps.call_llm", AsyncMock(
            side_effect=AssertionError("A School view must not run its own interpretation model")))
    else:
        monkeypatch.setattr("app.services.school_recaps.call_llm", fake_llm)
    assert await maybe_generate_class_recap(session, capture)
    await session.commit()
    await session.refresh(meeting)
    summary = await session.get(MemorySummary, meeting.summary_id)
    assert summary is not None
    assert summary.scope_type == "class_meeting"
    assert summary.evidence_refs[0]["start_seconds"] == 125.0
    assert summary.observations[0]["evidence_span_id"] == str(span.id)
    summary_id = summary.id
    span_id = span.id
    erased = await async_client.delete(f"/api/v1/captures/{capture.id}")
    assert erased.status_code == 200, erased.text
    await session.refresh(meeting)
    assert meeting.capture_id is None and meeting.summary_id is None
    session.expire_all()
    assert await session.get(MemorySummary, summary_id) is None
    assert await session.get(EvidenceSpan, span_id) is None


@pytest.mark.asyncio
@pytest.mark.integration
async def test_school_notifications_are_quiet_idempotent_and_acknowledged(
    async_client,
    session,
    mock_user,
):
    from app.models.files import Notification, PlanBlock
    from app.models.planning import PlanningProfile
    from app.services.notifications import schedule_school_notifications
    from app.services.school import create_academic_work, create_class_meeting, create_course_section, create_term

    await _persist_user(session, mock_user)
    term = await create_term(
        session,
        owner_user_id=mock_user.id,
        name="Grade 12",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 30),
        timezone="America/Vancouver",
    )
    course = await create_course_section(
        session,
        owner_user_id=mock_user.id,
        term_id=term.id,
        display_name="Biology 12",
    )
    session.add(
        PlanningProfile(
            owner_user_id=mock_user.id,
            timezone="America/Vancouver",
            quiet_hours={"start": "22:00", "end": "07:00"},
            data={"daily_preview_time": "07:00", "class_capture_reminders": True},
        )
    )
    await create_class_meeting(
        session,
        owner_user_id=mock_user.id,
        course_section_id=course.id,
        scheduled_start_at=datetime(2026, 9, 10, 17),
        scheduled_end_at=datetime(2026, 9, 10, 18, 20),
    )
    await session.commit()
    now = datetime(2026, 9, 10, 15)
    assert await schedule_school_notifications(session, now=now) == 1
    await session.commit()
    assert await schedule_school_notifications(session, now=now) == 0
    await session.commit()
    notifications = (await session.execute(select(Notification))).scalars().all()
    assert all(item.kind != "school_daily_preview" for item in notifications)
    class_notice = next(item for item in notifications if item.kind == "class_recording_suggestion")
    assert class_notice.scheduled_for == datetime(2026, 9, 10, 16, 50)
    assert class_notice.deep_link.startswith("lifelog://school/classes/")
    due = await async_client.get("/api/v1/notifications", params={"due_only": True})
    assert due.status_code == 200
    # The scheduler clock is deliberately fixed in the future, so acknowledge
    # the durable delivery row directly through its owner-scoped endpoint.
    await async_client.post("/api/v1/notifications/clients/register",
        json={"client_id": "ios-test", "client_kind": "phone"})
    delivered = await async_client.post(f"/api/v1/notifications/{class_notice.id}/delivered",
        json={"client_id": "ios-test", "client_kind": "phone"})
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "delivered"
    work, commitment = await create_academic_work(
        session,
        owner_user_id=mock_user.id,
        course_section_id=course.id,
        title="Biology review",
        due_at=datetime(2026, 9, 12, 20),
        estimate_min_minutes=25,
    )
    block = PlanBlock(
        owner_user_id=mock_user.id,
        commitment_id=commitment.id,
        start_at=now + timedelta(hours=2),
        end_at=now + timedelta(hours=2, minutes=25),
        status="accepted",
    )
    session.add(block)
    await session.commit()
    assert await schedule_school_notifications(session, now=now) == 2
    study_notice = (
        await session.execute(select(Notification).where(Notification.kind == "school_study_window"))
    ).scalars().one()
    assert str(work.id) in study_notice.deep_link


@pytest.mark.asyncio
@pytest.mark.integration
async def test_activity_window_only_proposes_confirmable_school_progress(session, mock_user):
    from app.models.files import CommitmentProgress
    from app.services.progress_inference import infer_school_progress_from_event
    from app.services.school import create_academic_work, create_course_section, create_term

    await _persist_user(session, mock_user)
    term = await create_term(
        session,
        owner_user_id=mock_user.id,
        name="Grade 12",
        starts_on=date(2026, 9, 1),
        ends_on=date(2027, 6, 30),
        timezone="America/Vancouver",
    )
    course = await create_course_section(
        session,
        owner_user_id=mock_user.id,
        term_id=term.id,
        display_name="English 12",
    )
    _, commitment = await create_academic_work(
        session,
        owner_user_id=mock_user.id,
        course_section_id=course.id,
        title="Macbeth essay outline",
        due_at=datetime(2026, 9, 20, 20),
    )
    raw = RawLog(
        owner_user_id=mock_user.id,
        device_id="activitywatch-test",
        extension_id="com.lifelog.aw",
        payload={},
        payload_hash="activity-progress",
    )
    session.add(raw)
    await session.flush()
    event = Event(
        owner_user_id=mock_user.id,
        source_log_id=raw.id,
        event_type="app_usage",
        start_time=datetime(2026, 9, 10, 18),
        end_time=datetime(2026, 9, 10, 18, 25),
        data={
            "source": "activitywatch",
            "app": "Pages",
            "title": "Macbeth essay outline.docx",
            "duration": 1500,
        },
    )
    session.add(event)
    await session.flush()
    proposal = await infer_school_progress_from_event(session, event)
    assert proposal is not None
    assert proposal.confirmation_state == "pending"
    assert proposal.amount == 25
    assert commitment.status == "planned"
    assert (await session.execute(select(CommitmentProgress))).scalars().one().id == proposal.id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_school_readiness_reports_independent_setup_gates(mock_user, async_client):
    initial = await async_client.get("/api/v1/school/readiness")
    assert initial.status_code == 200, initial.text
    initial_by_key = {item["key"]: item for item in initial.json()["capabilities"]}
    assert initial.json()["status"] == "needs_setup"
    assert initial_by_key["school_context"]["status"] == "needs_setup"
    assert initial_by_key["server_preservation"]["status"] in {"ready", "attention"}

    term = (
        await async_client.post(
            "/api/v1/school/setup",
            json={
                "name": "Grade 12",
                "timezone": "America/Vancouver",
                "starts_on": "2026-09-01",
                "ends_on": "2027-06-30",
                "data": {"recording_permission_acknowledged": True},
            },
        )
    ).json()
    course = (
        await async_client.post(
            "/api/v1/school/courses",
            json={"term_id": term["id"], "display_name": "Calculus 12"},
        )
    ).json()
    pattern = await async_client.post(
        f"/api/v1/school/courses/{course['id']}/meeting-patterns",
        json={
            "weekday": 0,
            "starts_at": "09:00:00",
            "ends_at": "10:00:00",
            "effective_from": "2026-09-01",
            "effective_until": "2027-06-30",
        },
    )
    assert pattern.status_code == 201, pattern.text
    profile = await async_client.put(
        "/api/v1/planning/profile",
        json={
            "timezone": "America/Vancouver",
            "daily_capacity_minutes": {"monday": 60},
            "preferred_block_minutes": [5, 15, 25],
            "buffer_days": 1,
            "quiet_hours": {"start": "21:30", "end": "07:00"},
        },
    )
    assert profile.status_code == 200, profile.text
    ready = await async_client.get("/api/v1/school/readiness")
    by_key = {item["key"]: item for item in ready.json()["capabilities"]}
    assert ready.json()["status"] == "ready"
    assert by_key["school_context"]["status"] == "ready"
    assert by_key["timetable"]["status"] == "ready"
    assert by_key["planning"]["status"] == "ready"
    assert by_key["recording_privacy"]["status"] == "ready"
