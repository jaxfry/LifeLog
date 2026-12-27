"""CV roster discovery + queue priority (REAUDIT-c16 ranked #3/#7).

Synthetic only. A photographed/read roster-shaped capture auto-proposes
a ratification card (proposal only, evidence, row pick); non-roster
shapes never do; Wrong/defer stick and discovery never resurrects;
attribution is capped genuine-first so legacy default-self captures
cannot bury school/roster/timetable.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.files import Commitment
from app.models.planning import PlanningProfile
from app.services.ratification import (
    decide_ratification,
    list_ratification_proposals,
)
from app.services.roster import parse_roster_text, propose_roster, roster_shape_evidence

NOW = datetime(2027, 1, 4, 15, 0)
GRID = "\n".join([
    "N = 19:00-07:00", "D = 07:00-19:00",
    "2027-01-04 2027-01-05 2027-01-06",
    "Robin Ashford N N OFF",
    "Sam Lee D OFF D",
])


async def _user(session, username=None) -> User:
    user = User(username=username or f"u{uuid.uuid4().hex[:8]}",
                hashed_password="<redacted>")
    session.add(user)
    await session.commit()
    return user


async def _capture(session, user, text, *, kind="photo", when=NOW, **kw):
    capture = Capture(user_id=user.id, kind=kind, text_content=text,
                      captured_at=when, **kw)
    session.add(capture)
    await session.flush()
    return capture


def _kinds(result) -> list[str]:
    return [p["kind"] for p in result["proposals"]]


def _roster(result):
    return next((p for p in result["proposals"] if p["kind"] == "roster"),
                None)


@pytest.mark.unit
def test_shape_gate_structural_only():
    assert roster_shape_evidence(parse_roster_text(GRID))
    assert roster_shape_evidence(parse_roster_text(
        "2027-01-04 2027-01-05 2027-01-06\n"
        "Robin Ashford N N OFF\nSam Lee D OFF D"))  # grid, no legend
    assert roster_shape_evidence(parse_roster_text(
        "N = 19:00-07:00\n2027-01-04 N\n2027-01-05 N"))
    assert roster_shape_evidence(parse_roster_text("\n".join(
        f"2027-01-0{d} 07:00-19:00" for d in (4, 5, 6, 7))))
    # Not roster-shaped: homework, one-off appointments, bare codes.
    assert roster_shape_evidence(parse_roster_text(
        "2027-01-04 Physics homework due\n2027-01-05 Math quiz\n"
        "2027-01-06 English essay due")) is None
    assert roster_shape_evidence(parse_roster_text(
        "2027-01-04 09:00-10:00 Dentist\n2027-01-05 14:00-15:00 Haircut\n"
        "2027-01-06 11:00-12:00 Bank")) is None
    assert roster_shape_evidence(parse_roster_text(
        "2027-01-04 N\n2027-01-05 N\n2027-01-06 D")) is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_photographed_roster_auto_proposes_row_pick_applies_nothing(session):
    nurse = await _user(session, username="nurse1")
    await _capture(session, nurse, GRID)
    result = await list_ratification_proposals(session, nurse)
    card = _roster(result)
    assert card is not None, result
    assert [c["label"] for c in card["extra_choices"]] == [
        "I'm Robin Ashford", "I'm Sam Lee"]
    assert any("noticed" in e and "photo" in e for e in card["evidence"])
    assert any("grid" in e for e in card["evidence"])
    # Proposal only: no shifts, no ratified roster, silence changes nothing.
    assert not (await session.execute(select(Commitment))).scalars().all()
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == nurse.id))).scalars().one()
    assert "roster" not in (profile.data or {})
    assert profile.data["roster_proposal"]["discovered_from"] == "capture"

    decided = await decide_ratification(
        session, nurse, kind="roster", proposal_id=card["proposal_id"],
        decision="right", value={"row_label": "Robin Ashford"})
    assert decided["applied"] is True
    shifts = (await session.execute(select(Commitment))).scalars().all()
    assert len(shifts) == 2
    # Ratified: discovery does not re-ask the same photographed roster.
    assert _roster(await list_ratification_proposals(session, nurse)) is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_non_roster_captures_and_other_actor_never_auto_propose(session):
    user = await _user(session)
    await _capture(session, user,
                   "2027-01-04 Physics homework due\n"
                   "2027-01-05 Math quiz\n2027-01-06 English essay due")
    await _capture(session, user, GRID, when=NOW + timedelta(hours=1),
                   actor_kind="other", actor_label="Sam Lee",
                   subject_kind="other")
    await _capture(session, user, GRID, kind="note",
                   when=NOW + timedelta(hours=2))  # typed: manual door only
    result = await list_ratification_proposals(session, user)
    assert _roster(result) is None, result


@pytest.mark.asyncio
@pytest.mark.unit
async def test_auto_roster_wrong_and_defer_stick(session):
    nurse = await _user(session, username="nurse2")
    await _capture(session, nurse, GRID)
    card = _roster(await list_ratification_proposals(session, nurse))
    decided = await decide_ratification(
        session, nurse, kind="roster", proposal_id=card["proposal_id"],
        decision="not_now")
    assert decided["applied"] is False
    # Snoozed, and discovery does not duplicate/resurrect it.
    assert _roster(await list_ratification_proposals(session, nurse)) is None
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == nurse.id))).scalars().one()
    assert profile.data["roster_proposal"]["proposal_id"] == \
        card["proposal_id"]

    other = await _user(session, username="nurse3")
    await _capture(session, other, GRID)
    card = _roster(await list_ratification_proposals(session, other))
    await decide_ratification(
        session, other, kind="roster", proposal_id=card["proposal_id"],
        decision="wrong")
    # Wrong sticks: same capture, same reading, never re-proposed.
    assert _roster(await list_ratification_proposals(session, other)) is None
    assert not (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == other.id))).scalars().all()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_manual_proposal_not_overwritten_by_discovery(session):
    nurse = await _user(session, username="nurse4")
    manual = await propose_roster(
        session, nurse.id, "D = 07:00-19:00\n2027-02-01 D\n2027-02-02 D",
        owner_labels=["nurse4"])
    await _capture(session, nurse, GRID, when=NOW + timedelta(days=1))
    card = _roster(await list_ratification_proposals(session, nurse))
    assert card["proposal_id"] == manual["proposal_id"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_attribution_flood_cannot_bury_roster(session):
    nurse = await _user(session, username="nurse5")
    await _capture(session, nurse, GRID, when=NOW + timedelta(days=2))
    # 12 legacy default-self captures (the CI flood) + 2 genuine.
    for i in range(12):
        await _capture(session, nurse, f"old note {i}", kind="note",
                       when=NOW + timedelta(hours=i))
    for i in range(2):
        await _capture(
            session, nurse, f"Hi Robin, item {i}", kind="note",
            when=NOW + timedelta(days=1, hours=i),
            actor_kind="unknown", subject_kind="unknown",
            attribution_source="inferred", attribution_confidence=0.55,
            context_hints={"attribution_proposal": {
                "guessed_label": "Robin Ashford", "confidence": 0.55,
                "evidence": ["addressed to a named person"]}})
    result = await list_ratification_proposals(session, nurse)
    kinds = _kinds(result)
    # Roster ranks first; attribution is uncapped behind it (DG
    # deleted the 3/list truncation -- a cap here is denial, the
    # pile is presented front/waiting by the inbox planner instead).
    assert kinds[0] == "roster", kinds
    assert kinds.count("attribution") == 15
    assert result["attribution_shown"] == 15
    # 12 legacy + 2 genuine + the roster photo itself (default-self).
    assert result["attribution_waiting"] == 15
    attribution = [p for p in result["proposals"]
                   if p["kind"] == "attribution"]
    # Genuine quarantine first (oldest first), legacy behind it.
    assert "Robin Ashford" in attribution[0]["sentence"]
    assert "Robin Ashford" in attribution[1]["sentence"]
    assert "Robin Ashford" not in attribution[2]["sentence"]
