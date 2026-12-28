"""CI ratification conversion (REAUDIT-c15 top blocker).

Synthetic only. One card shape over existing proposals: school visible
before nav active, timetable, roster row choice, attribution correction
sticks, structure; silence/defer never ratifies; sealed partitions are
neither carded nor decidable.
"""

import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.context import LifeArea
from app.models.inference import InferredStructure
from app.models.ingest import Event, RawLog
from app.models.planning import PlanningProfile
from app.models.school import CourseMeetingPattern
from app.models.subjects import Subject
from app.services import school as school_service
from app.services.ratification import (
    decide_ratification,
    list_ratification_proposals,
)
from app.services.roster import propose_roster
from app.services.school_activation import ratify_school, school_status
from app.services.school_support import SchoolCaptureObserver

NOW = datetime(2027, 1, 4, 15, 0)  # Monday


async def _user(session, username=None) -> User:
    user = User(username=username or f"u{uuid.uuid4().hex[:8]}",
                hashed_password="<redacted>")
    session.add(user)
    await session.commit()
    return user


async def _school_proposal(session, user) -> None:
    for i, text in enumerate(
            ["homework due Friday", "quiz tomorrow", "assignment posted"]):
        capture = Capture(user_id=user.id, kind="note", text_content=text,
                          captured_at=NOW + timedelta(days=i % 2, hours=i))
        session.add(capture)
        await session.flush()
        await SchoolCaptureObserver().note_context(session, capture, text)
    await session.flush()


def _kinds(result) -> list[str]:
    return [p["kind"] for p in result["proposals"]]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_school_card_before_nav_then_right_activates(session):
    user = await _user(session)
    await _school_proposal(session, user)
    assert (await school_status(session, user.id))["state"] == "proposed"
    result = await list_ratification_proposals(session, user)
    # Listing applied nothing: still proposed, no area, nav still off.
    assert result["school_state"] == "proposed"
    assert not (await session.execute(select(LifeArea))).scalars().all()
    card = result["proposals"][0]
    assert card["kind"] == "school_activation"
    assert "school" in card["sentence"].lower()
    assert card["evidence"] and card["right_means"] and card["wrong_means"]
    assert "ignore" in card["silence_means"]

    decided = await decide_ratification(
        session, user, kind="school_activation",
        proposal_id=card["proposal_id"], decision="right")
    assert decided["applied"] is True and decided["state"] == "active"
    assert (await school_status(session, user.id))["state"] == "active"
    # Answered cards leave the surface.
    assert "school_activation" not in _kinds(
        await list_ratification_proposals(session, user))


@pytest.mark.asyncio
@pytest.mark.unit
async def test_school_not_now_and_wrong_never_activate(session):
    user = await _user(session)
    await _school_proposal(session, user)
    card = (await list_ratification_proposals(session, user))["proposals"][0]
    decided = await decide_ratification(
        session, user, kind="school_activation",
        proposal_id=card["proposal_id"], decision="not_now")
    assert decided["applied"] is False
    assert (await school_status(session, user.id))["state"] == "proposed"
    # Snoozed: not re-asked on the next load.
    assert "school_activation" not in _kinds(
        await list_ratification_proposals(session, user))

    other = await _user(session)
    await _school_proposal(session, other)
    card = (await list_ratification_proposals(session, other))["proposals"][0]
    decided = await decide_ratification(
        session, other, kind="school_activation",
        proposal_id=card["proposal_id"], decision="wrong")
    assert decided["state"] == "rejected"
    assert "school_activation" not in _kinds(
        await list_ratification_proposals(session, other))


@pytest.mark.asyncio
@pytest.mark.unit
async def test_timetable_card_right_creates_pattern_wrong_sticks(session):
    user = await _user(session)
    await ratify_school(session, user.id)
    term = await school_service.create_term(
        session, owner_user_id=user.id, name="Grade 12",
        starts_on=date(2026, 9, 8), ends_on=date(2027, 6, 25),
        timezone="UTC")
    await school_service.create_course_section(
        session, owner_user_id=user.id, term_id=term.id,
        display_name="Physics 12", code="PHY12")
    raw = RawLog(owner_user_id=user.id, device_id="test",
                 extension_id="calendar", payload={}, payload_hash="ci-test")
    session.add(raw)
    await session.flush()
    for week in range(3):
        start = datetime(2027, 1, 4, 9, 0) + timedelta(weeks=week)
        session.add(Event(
            owner_user_id=user.id, source_log_id=raw.id,
            event_type="calendar_event",
            start_time=start, end_time=start + timedelta(minutes=60),
            data={"title": "Physics 12", "location": "Room 204"}))
    await session.flush()
    result = await list_ratification_proposals(session, user)
    cards = [p for p in result["proposals"] if p["kind"] == "timetable"]
    assert len(cards) == 1, result
    assert "Physics 12" in cards[0]["sentence"]
    assert "3 times" in cards[0]["evidence"][0]
    # Silence created no pattern.
    assert not (await session.execute(
        select(CourseMeetingPattern))).scalars().all()

    decided = await decide_ratification(
        session, user, kind="timetable",
        proposal_id=cards[0]["proposal_id"], decision="not_now")
    assert decided["applied"] is False
    assert "timetable" not in _kinds(
        await list_ratification_proposals(session, user))
    assert not (await session.execute(
        select(CourseMeetingPattern))).scalars().all()

    # After the snooze, Right creates the weekly pattern (AU machinery).
    structure = (await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == user.id,
        InferredStructure.derivation_key == "school:activation",
    ))).scalars().one()
    proposals = structure.pattern["timetable_proposals"]
    proposals[0].pop("deferred_until", None)
    structure.pattern = {**structure.pattern,
                         "timetable_proposals": proposals}
    session.add(structure)
    await session.flush()
    decided = await decide_ratification(
        session, user, kind="timetable",
        proposal_id=cards[0]["proposal_id"], decision="right")
    assert decided["applied"] is True and decided["state"] == "ratified"
    pattern = (await session.execute(
        select(CourseMeetingPattern))).scalars().one()
    assert pattern.weekday == 0


@pytest.mark.asyncio
@pytest.mark.unit
async def test_roster_card_row_choice_and_wrong_drops(session):
    nurse = await _user(session, username="nurse1")
    text = "\n".join([
        "N = 19:00-07:00", "D = 07:00-19:00",
        "2027-01-04 2027-01-05 2027-01-06",
        "Robin Ashford N N OFF",
        "Sam Lee D OFF D",
    ])
    proposal = await propose_roster(session, nurse.id, text,
                                    owner_labels=["nurse1"])
    assert proposal["needs_row_choice"] is True
    result = await list_ratification_proposals(session, nurse)
    card = next(p for p in result["proposals"] if p["kind"] == "roster")
    labels = [c["label"] for c in card["extra_choices"]]
    assert labels == ["I'm Robin Ashford", "I'm Sam Lee"]
    # Nothing applied by listing.
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == nurse.id))).scalars().one()
    assert "roster" not in (profile.data or {})

    decided = await decide_ratification(
        session, nurse, kind="roster", proposal_id=card["proposal_id"],
        decision="right", value={"row_label": "Robin Ashford"})
    assert decided["applied"] is True
    assert "roster" not in _kinds(
        await list_ratification_proposals(session, nurse))

    # Wrong drops a fresh proposal and records it; no shifts applied.
    proposal2 = await propose_roster(
        session, nurse.id,
        "D = 07:00-19:00\n2027-02-01 D\n2027-02-02 D",
        owner_labels=["nurse1"])
    card2 = next(p for p in (await list_ratification_proposals(
        session, nurse))["proposals"] if p["kind"] == "roster")
    assert card2["details"] and "07:00" in card2["details"][0]
    decided = await decide_ratification(
        session, nurse, kind="roster", proposal_id=card2["proposal_id"],
        decision="wrong")
    assert decided["state"] == "rejected"
    assert "roster" not in _kinds(
        await list_ratification_proposals(session, nurse))
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == nurse.id))).scalars().one()
    assert proposal2["proposal_id"] in profile.data["roster_rejected_ids"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_attribution_card_correction_sticks_and_defer_holds(session):
    user = await _user(session, username="owner1")
    capture = Capture(
        user_id=user.id, kind="note",
        text_content="Hi Robin, renew the parking permit",
        captured_at=NOW, actor_kind="unknown", subject_kind="unknown",
        attribution_source="inferred", attribution_confidence=0.55,
        context_hints={"attribution_proposal": {
            "actor_kind": "unknown", "guessed_label": "Robin Ashford",
            "confidence": 0.55, "quarantined": True,
            "evidence": ["addressed to a named person"]}})
    session.add(capture)
    await session.flush()

    card = next(p for p in (await list_ratification_proposals(
        session, user))["proposals"] if p["kind"] == "attribution")
    assert "Robin Ashford" in card["sentence"]
    assert "parking permit" in card["details"][0]
    assert card["extra_choices"][0]["id"] == "not_sure"

    decided = await decide_ratification(
        session, user, kind="attribution", proposal_id=card["proposal_id"],
        decision="not_now")
    assert decided["state"] == "quarantined"
    assert "attribution" not in _kinds(
        await list_ratification_proposals(session, user))
    await session.refresh(capture)
    assert capture.actor_kind == "unknown"  # defer never attributes

    # Clear the snooze, then Wrong = mine, explicitly, and it sticks.
    capture.context_hints = {
        k: v for k, v in capture.context_hints.items()
        if k != "attribution_deferred_until"}
    session.add(capture)
    await session.flush()
    # GM: a named-other pile claims through claim friction
    # whatever the hold reason -- the ratification tap alone
    # no longer completes it; typing the name does.
    with pytest.raises(ValueError, match="type the name"):
        await decide_ratification(
            session, user, kind="attribution",
            proposal_id=card["proposal_id"], decision="wrong")
    decided = await decide_ratification(
        session, user, kind="attribution", proposal_id=card["proposal_id"],
        decision="wrong",
        value={"claim_confirmation": "Robin Ashford"})
    assert decided["state"] == "owner"
    await session.refresh(capture)
    assert capture.actor_kind == "owner"
    assert capture.subject_kind == "self"
    assert capture.attribution_source == "explicit"
    assert "attribution_proposal" not in (capture.context_hints or {})
    with pytest.raises(ValueError, match="sticks"):
        await decide_ratification(
            session, user, kind="attribution",
            proposal_id=card["proposal_id"], decision="right")


@pytest.mark.asyncio
@pytest.mark.unit
async def test_sealed_partition_attribution_never_carded_or_decidable(session):
    user = await _user(session)
    subject = Subject(owner_user_id=user.id, slug="kid", display_name="Kid",
                      kind="proxy", consent_status="revoked")
    session.add(subject)
    await session.flush()
    capture = Capture(
        user_id=user.id, kind="note", text_content="sealed secret snippet",
        captured_at=NOW, actor_kind="unknown", subject_kind="other",
        subject_id=subject.id, attribution_source="inferred",
        attribution_confidence=0.4,
        context_hints={"attribution_proposal": {
            "guessed_label": "Kid", "evidence": ["shared device"]}})
    session.add(capture)
    await session.flush()
    result = await list_ratification_proposals(session, user)
    assert "attribution" not in _kinds(result)
    assert "sealed secret" not in str(result)
    with pytest.raises(ValueError, match="sealed"):
        await decide_ratification(
            session, user, kind="attribution",
            proposal_id=str(capture.id), decision="right")


@pytest.mark.asyncio
@pytest.mark.unit
async def test_structure_card_and_snooze_not_reasked(session):
    user = await _user(session)
    structure = InferredStructure(
        owner_user_id=user.id, kind="project", label="Garden rebuild",
        label_source="mechanical", derivation_key="test:garden",
        detector="test", state="proposed", existence_confidence=0.9,
        label_confidence=0.9, evidence_day_count=4,
        source_kinds=["capture"], pattern={})
    session.add(structure)
    await session.flush()
    result = await list_ratification_proposals(session, user)
    cards = [p for p in result["proposals"] if p["kind"] == "structure"]
    assert len(cards) == 1, result
    assert "Garden rebuild" in cards[0]["sentence"]

    decided = await decide_ratification(
        session, user, kind="structure",
        proposal_id=cards[0]["proposal_id"], decision="not_now")
    assert decided["applied"] is False
    await session.refresh(structure)
    assert structure.state == "proposed"  # defer is not ratification
    assert "structure" not in _kinds(
        await list_ratification_proposals(session, user))


@pytest.mark.asyncio
@pytest.mark.unit
async def test_other_users_proposals_are_invisible(session):
    mine = await _user(session)
    theirs = await _user(session)
    await _school_proposal(session, theirs)
    result = await list_ratification_proposals(session, mine)
    assert result["proposals"] == []
    with pytest.raises(ValueError):
        await decide_ratification(
            session, mine, kind="attribution",
            proposal_id=str(uuid.uuid4()), decision="right")
    with pytest.raises(ValueError):
        await decide_ratification(
            session, mine, kind="bogus", proposal_id="x", decision="right")
