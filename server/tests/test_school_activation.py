"""School demotion (megaloop AU): inferred + ratified, default off.

Synthetic only. Covers: default config, non-school life stays off,
single keyword proposes nothing, evidence threshold proposes, ratify
activates + links, reject sticks, legacy migration without data loss
(incl. paused), student CRUD path unregressed, education-structure
ratification activates School, timetable inferred from calendar.
"""

import uuid
from datetime import date, datetime, time, timedelta

import pytest
from sqlmodel import select

from app.core.config import Settings, settings
from app.models.auth import User
from app.models.captures import Capture
from app.models.context import ContextLink, LifeArea
from app.models.inference import InferredStructure, StructureEvidence
from app.models.ingest import Event, RawLog
from app.models.school import (
    AcademicTerm,
    ClassMeeting,
    CourseMeetingPattern,
)
from app.services import school as school_service
from app.services.school_activation import (
    decide_timetable_proposal,
    infer_timetable_proposals,
    migrate_legacy_school,
    propose_school_from_evidence,
    ratify_school,
    reject_school,
    school_status,
    school_visible,
)
from app.services.school_support import SchoolCaptureObserver, school_active

NOW = datetime(2027, 1, 4, 15, 0)  # Monday


async def _user(session) -> User:
    user = User(username=f"u{uuid.uuid4().hex[:8]}", hashed_password="x")
    session.add(user)
    await session.commit()
    return user


async def _flagged_capture(session, user, text, when) -> Capture:
    capture = Capture(user_id=user.id, kind="note", text_content=text, captured_at=when)
    session.add(capture)
    await session.flush()
    await SchoolCaptureObserver().note_context(session, capture, text)
    await session.flush()
    return capture


@pytest.mark.unit
def test_school_default_is_auto_not_on():
    assert Settings.model_fields["SCHOOL_ENABLED"].default is None
    assert settings.SCHOOL_ENABLED is None  # test env does not force it


@pytest.mark.asyncio
@pytest.mark.unit
async def test_non_school_life_single_keyword_proposes_nothing(session):
    user = await _user(session)
    assert (await school_status(session, user.id))["state"] == "off"
    assert await school_visible(session, user.id) is False
    await _flagged_capture(session, user, "medical exam results", NOW)
    status = await propose_school_from_evidence(session, user.id)
    assert status["state"] == "off"
    assert not (await session.execute(select(LifeArea))).scalars().all()
    assert not (await session.execute(select(InferredStructure))).scalars().all()
    assert await school_active(session, user.id) is False


@pytest.mark.asyncio
@pytest.mark.unit
async def test_evidence_threshold_proposes_then_ratify_activates(session):
    user = await _user(session)
    captures = [
        await _flagged_capture(session, user, "homework due Friday", NOW),
        await _flagged_capture(session, user, "quiz tomorrow", NOW + timedelta(hours=2)),
        await _flagged_capture(session, user, "assignment posted", NOW + timedelta(days=1)),
    ]
    status = await school_status(session, user.id)
    assert status["state"] == "proposed", status
    assert status["evidence"]["evidence_captures"] == 3
    # Proposed is not active: no area, no links, no nav.
    assert await school_active(session, user.id) is False
    assert await school_visible(session, user.id) is False
    assert not (await session.execute(select(LifeArea))).scalars().all()
    assert not (await session.execute(select(ContextLink))).scalars().all()
    evidence = list((await session.execute(select(StructureEvidence))).scalars())
    assert {e.target_id for e in evidence} == {c.id for c in captures}

    status = await ratify_school(session, user.id)
    assert status["state"] == "active"
    assert await school_active(session, user.id) is True
    assert await school_visible(session, user.id) is True
    links = list((await session.execute(select(ContextLink))).scalars())
    assert {link.target_id for link in links} == {c.id for c in captures}
    # Keyword recognition now links directly (student path unregressed).
    capture = await _flagged_capture(session, user, "homework again", NOW + timedelta(days=2))
    assert capture.classification.get("school_link_proposal", {}).get("status") != "proposed"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_reject_sticks_until_new_evidence(session):
    user = await _user(session)
    for i in range(3):
        await _flagged_capture(session, user, "exam prep", NOW + timedelta(days=i))
    assert (await school_status(session, user.id))["state"] == "proposed"
    assert (await reject_school(session, user.id))["state"] == "rejected"
    # Same evidence re-scanned: still rejected, never active.
    assert (await propose_school_from_evidence(session, user.id))["state"] == "rejected"
    assert await school_active(session, user.id) is False
    # Materially new evidence re-opens the ask.
    for i in range(3, 6):
        await _flagged_capture(session, user, "homework", NOW + timedelta(days=i))
    assert (await school_status(session, user.id))["state"] == "proposed"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_legacy_student_migrated_without_data_loss(session):
    user = await _user(session)
    # Pre-AU rows written directly, no activation structure exists.
    area = LifeArea(user_id=user.id, slug="school", name="School", is_active=True)
    session.add(area)
    await session.flush()
    term = AcademicTerm(owner_user_id=user.id, life_area_id=area.id, slug="g12",
                        name="Grade 12", timezone="UTC",
                        starts_on=date(2026, 9, 8), ends_on=date(2027, 6, 25))
    session.add(term)
    await session.flush()
    assert (await school_status(session, user.id))["state"] == "active"
    status = await migrate_legacy_school(session, user.id)
    assert status["state"] == "active"
    structure = (await session.execute(select(InferredStructure))).scalars().one()
    assert structure.state == "ratified"
    assert structure.pattern["ratified_source"] == "legacy_migration"
    assert structure.pattern["evidence"]["legacy"]["terms"] == 1
    assert structure.life_area_id == area.id
    # Idempotent, nothing deleted.
    await migrate_legacy_school(session, user.id)
    assert len(list((await session.execute(select(AcademicTerm))).scalars())) == 1
    assert len(list((await session.execute(select(InferredStructure))).scalars())) == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_legacy_paused_area_stays_paused(session):
    user = await _user(session)
    area = LifeArea(user_id=user.id, slug="school", name="School", is_active=False)
    session.add(area)
    await session.flush()
    session.add(AcademicTerm(owner_user_id=user.id, life_area_id=area.id, slug="g12",
                             name="Grade 12", timezone="UTC",
                             starts_on=date(2026, 9, 8), ends_on=date(2027, 6, 25)))
    await session.flush()
    status = await migrate_legacy_school(session, user.id)
    assert status["state"] == "paused"
    assert area.is_active is False
    assert await school_visible(session, user.id) is False


@pytest.mark.asyncio
@pytest.mark.unit
async def test_student_create_term_still_works_and_ratifies(session):
    user = await _user(session)
    term = await school_service.create_term(
        session, owner_user_id=user.id, name="Grade 12",
        starts_on=date(2026, 9, 8), ends_on=date(2027, 6, 25), timezone="UTC")
    assert term.id is not None
    assert await school_active(session, user.id) is True
    structure = (await session.execute(select(InferredStructure))).scalars().one()
    assert structure.state == "ratified"
    assert structure.pattern["ratified_source"] == "user_created_term"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_ratifying_education_structure_activates_school(session):
    from app.services.inference import decide_structure

    user = await _user(session)
    structure = InferredStructure(
        owner_user_id=user.id, kind="education", label="Alpha Secondary",
        state="proposed", existence_confidence=0.8, label_confidence=0.8,
        derivation_key="test:education", detector="test")
    session.add(structure)
    await session.flush()
    await decide_structure(session, owner_user_id=user.id,
                           structure_id=structure.id, decision="ratify")
    assert await school_active(session, user.id) is True
    area = (await session.execute(select(LifeArea).where(
        LifeArea.slug == "school"))).scalars().one()
    assert structure.life_area_id == area.id


@pytest.mark.asyncio
@pytest.mark.unit
async def test_timetable_inferred_from_calendar_not_crud(session):
    user = await _user(session)
    term = await school_service.create_term(
        session, owner_user_id=user.id, name="Grade 12",
        starts_on=date(2026, 9, 8), ends_on=date(2027, 6, 25), timezone="UTC")
    course = await school_service.create_course_section(
        session, owner_user_id=user.id, term_id=term.id,
        display_name="Physics 12", code="PHY12")
    raw = RawLog(owner_user_id=user.id, device_id="test", extension_id="calendar",
                 payload={}, payload_hash="au-test")
    session.add(raw)
    await session.flush()
    # Three Monday 09:00 Physics classes on the calendar; no pattern typed.
    for week in range(3):
        start = datetime(2027, 1, 4, 9, 0) + timedelta(weeks=week)
        session.add(Event(owner_user_id=user.id, source_log_id=raw.id,
                          event_type="calendar_event", start_time=start,
                          end_time=start + timedelta(minutes=80),
                          data={"title": "Physics 12", "location": "Room 204"}))
    # One-off dentist appointment must not become a timetable entry.
    session.add(Event(owner_user_id=user.id, source_log_id=raw.id,
                      event_type="calendar_event", start_time=datetime(2027, 1, 5, 9, 0),
                      end_time=datetime(2027, 1, 5, 10, 0),
                      data={"title": "Physics 12 makeup"}))
    await session.flush()

    proposals = await infer_timetable_proposals(session, user.id)
    assert len(proposals) == 1, proposals
    proposal = proposals[0]
    assert proposal["weekday"] == 0
    assert proposal["starts_at"] == "09:00:00"
    assert proposal["ends_at"] == "10:20:00"
    assert proposal["occurrences"] == 3
    assert proposal["room"] == "Room 204"
    # Proposal only: no pattern/meeting exists before ratification.
    assert not (await session.execute(select(CourseMeetingPattern))).scalars().all()

    decided = await decide_timetable_proposal(session, user.id, proposal["id"], accept=True)
    assert decided["status"] == "ratified"
    pattern = (await session.execute(select(CourseMeetingPattern))).scalars().one()
    assert pattern.weekday == 0 and pattern.starts_at == time(9, 0)
    # Materialization (existing machinery) expands the ratified pattern.
    created = await school_service.materialize_upcoming_meetings(
        session, owner_user_id=user.id, now=datetime(2027, 1, 4, 8, 0), horizon_days=21)
    assert created >= 3
    meetings = list((await session.execute(select(ClassMeeting))).scalars())
    assert all(m.course_section_id == course.id for m in meetings)
    # Re-inferring does not duplicate the ratified pattern as a proposal.
    assert await infer_timetable_proposals(session, user.id) == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_activation_endpoints_and_features_gate(async_client, session, mock_user):
    # Non-school life: no nav, activation off, GET mints nothing.
    response = await async_client.get("/api/v1/features")
    assert response.json() == {"school": False}
    response = await async_client.get("/api/v1/school/activation")
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "off"
    assert not (await session.execute(select(LifeArea))).scalars().all()

    for i in range(3):
        await _flagged_capture(session, mock_user, "homework", NOW + timedelta(days=i))
    await session.commit()
    response = await async_client.get("/api/v1/school/activation")
    assert response.json()["state"] == "proposed"
    # Proposed still earns no nav.
    assert (await async_client.get("/api/v1/features")).json() == {"school": False}

    response = await async_client.post("/api/v1/school/activation/ratify")
    assert response.json()["state"] == "active"
    assert (await async_client.get("/api/v1/features")).json() == {"school": True}
