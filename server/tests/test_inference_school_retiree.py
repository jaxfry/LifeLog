"""Sparse school / retiree lives must still yield true facets (c3).

Sim RESULTS-c3: student and retiree matched zero true facets and
ratified descriptive routine/place garbage. Their evidence is sparse
and non-corporate: GPS dwell at a named institution, calendar/email
titles naming clubs and committees, bank payees, chat servers — no org
email domain, no 6-hour work block. These personas use names distinct
from the sim's; detectors must generalize, not memorize.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.models.ingest import Event, RawLog
from app.services.inference import run_inference

BASE = datetime(2026, 1, 5, 0, 0)  # Monday


async def _event(session, owner_id, event_type, start, end, data):
    raw = RawLog(
        owner_user_id=owner_id, device_id="synthetic",
        extension_id="synthetic", payload={}, payload_hash=uuid.uuid4().hex,
    )
    session.add(raw)
    await session.flush()
    event = Event(
        owner_user_id=owner_id, source_log_id=raw.id, event_type=event_type,
        start_time=start, end_time=end, data=data,
        logical_date=start.date().isoformat(),
    )
    session.add(event)
    await session.flush()
    return event


async def _sparse_student(session, owner_id):
    for week in range(4):
        for dow in range(5):
            day = BASE + timedelta(days=week * 7 + dow)
            # GPS dwell at school: a 2h visit, not a work block.
            await _event(session, owner_id, "gps",
                         day.replace(hour=8, minute=30),
                         day.replace(hour=10, minute=30),
                         {"source": "gps", "place": "Northgate Secondary",
                          "lat": 49.30, "lon": -123.08})
            await _event(session, owner_id, "gps",
                         day.replace(hour=23), day.replace(hour=23, minute=59),
                         {"source": "gps", "place": "Home on Alder Street",
                          "lat": 49.28, "lon": -123.12})
            if dow in (0, 2, 4):
                await _event(
                    session, owner_id, "calendar_event",
                    day.replace(hour=6, minute=45), day.replace(hour=7, minute=45),
                    {"source": "calendar",
                     "title": "School day at Northgate Secondary"})
            if dow in (1, 3):
                await _event(
                    session, owner_id, "email",
                    day.replace(hour=16), day.replace(hour=16, minute=10),
                    {"source": "email",
                     "subject": "Robotics Club arm build — weekly update",
                     "sender": "Maya Chen <maya@example.org>"})
            if dow == 2:
                await _event(
                    session, owner_id, "email",
                    day.replace(hour=17), day.replace(hour=17, minute=10),
                    {"source": "email",
                     "subject": "Yearbook photo crew — weekly update",
                     "sender": "Priya Nair <priya@example.org>"})
            await _event(session, owner_id, "message",
                         day.replace(hour=20), day.replace(hour=21),
                         {"source": "discord", "server": "robotics-club"})
            await _event(session, owner_id, "app_usage",
                         day.replace(hour=21, minute=30),
                         day.replace(hour=22, minute=30),
                         {"source": "activitywatch", "app": "Code",
                          "title": "robot-arm/main.py",
                          "path": "/home/student/robot-arm/main.py"})
        saturday = BASE + timedelta(days=week * 7 + 5)
        await _event(session, owner_id, "gps",
                     saturday.replace(hour=10), saturday.replace(hour=12),
                     {"source": "gps", "place": "Bright Minds Centre",
                      "lat": 49.26, "lon": -123.10})
        await _event(session, owner_id, "calendar_event",
                     saturday.replace(hour=9), saturday.replace(hour=9, minute=30),
                     {"source": "calendar",
                      "title": "Saturday tutoring shift at Bright Minds"})
        await _event(session, owner_id, "banking",
                     saturday.replace(hour=13), saturday.replace(hour=13, minute=5),
                     {"source": "banking", "payee": "Bright Minds Tutoring"})


async def _sparse_retiree(session, owner_id):
    for week in range(5):
        tue = BASE + timedelta(days=week * 7 + 1)
        wed = BASE + timedelta(days=week * 7 + 2)
        thu = BASE + timedelta(days=week * 7 + 3)
        fri = BASE + timedelta(days=week * 7 + 4)
        for day in (tue, thu):
            await _event(session, owner_id, "gps",
                         day.replace(hour=10), day.replace(hour=12),
                         {"source": "gps", "place": "City Museum",
                          "lat": 44.64, "lon": -63.57})
            await _event(session, owner_id, "gps",
                         day.replace(hour=23), day.replace(hour=23, minute=59),
                         {"source": "gps", "place": "Home on Maple Crescent",
                          "lat": 44.65, "lon": -63.57})
        await _event(session, owner_id, "calendar_event",
                     tue.replace(hour=9), tue.replace(hour=9, minute=30),
                     {"source": "calendar", "title": "Museum archive shift"})
        await _event(session, owner_id, "email",
                     thu.replace(hour=14), thu.replace(hour=14, minute=10),
                     {"source": "email",
                      "subject": "City Museum archive volunteering — weekly update",
                      "sender": "Anne MacLeod <anne@example.org>"})
        await _event(session, owner_id, "calendar_event",
                     wed.replace(hour=19), wed.replace(hour=21),
                     {"source": "calendar", "title": "Community choir rehearsal"})
        await _event(session, owner_id, "email",
                     wed.replace(hour=12), wed.replace(hour=12, minute=10),
                     {"source": "email",
                      "subject": "Harbour community choir — weekly update",
                      "sender": "Lise Bouchard <lise@example.org>"})
        await _event(session, owner_id, "banking",
                     fri.replace(hour=9), fri.replace(hour=9, minute=5),
                     {"source": "banking",
                      "payee": "Community Garden Association"})
        await _event(session, owner_id, "email",
                     fri.replace(hour=11), fri.replace(hour=11, minute=10),
                     {"source": "email",
                      "subject": "Community garden plot committee — weekly update",
                      "sender": "Anne MacLeod <anne@example.org>"})
        await _event(session, owner_id, "banking",
                     fri.replace(hour=15), fri.replace(hour=15, minute=5),
                     {"source": "banking", "payee": "Teachers pension payment"})


async def _structures(session, owner_id):
    return list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_id)
        )
    ).scalars().all())


def _labels(structures, kind=None):
    return [s.label for s in structures if kind is None or s.kind == kind]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sparse_student_gets_school_and_club(session, mock_user):
    await _sparse_student(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    education = [s for s in structures if s.kind == "education"]
    assert education, [(s.kind, s.label, s.state) for s in structures]
    assert "Northgate Secondary" in education[0].label
    assert education[0].state == "proposed"
    assert not [s for s in structures if s.kind == "employment"]
    projects = _labels(structures, "project")
    assert any("Robotics Club" in label for label in projects), projects
    assert any("Bright Minds" in label or "Tutoring" in label
               for label in projects), projects
    # No administrative/role-descriptor phrase projects.
    assert not any("Weekly" in label or "Student" in label
                   for label in projects), projects
    people = _labels(structures, "person")
    assert any("Maya Chen" in label for label in people), people


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sparse_retiree_gets_volunteer_projects_not_a_job(
        session, mock_user):
    await _sparse_retiree(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    kinds = {s.kind for s in structures}
    assert "employment" not in kinds, [(s.kind, s.label) for s in structures]
    assert "education" not in kinds
    assert "client" not in kinds
    projects = _labels(structures, "project")
    assert any("City Museum" in label or "Archive Volunteering" in label
               for label in projects), projects
    assert any("Community Choir" in label for label in projects), projects
    assert any("Community Garden" in label for label in projects), projects
    assert not any("Pension" in label for label in projects), projects
    # One institution, one proposal: no duplicate museum label.
    museum = [label for label in _labels(structures)
              if label.casefold() == "city museum"]
    assert len(museum) <= 1, museum
    people = _labels(structures, "person")
    assert any("Anne Macleod" in label or "Anne MacLeod" in label
               for label in people), people


@pytest.mark.asyncio
@pytest.mark.integration
async def test_descriptive_only_routine_is_never_surfaced(
        session, mock_user):
    # App texture at a mechanical place, no semantic title anywhere:
    # a real pattern with no name must not consume the ask budget.
    for week in range(4):
        for dow in (0, 2, 4):
            day = BASE + timedelta(days=week * 7 + dow)
            await _event(session, owner_id=mock_user.id,
                         event_type="app_usage",
                         start=day.replace(hour=20), end=day.replace(hour=22),
                         data={"source": "activitywatch", "app": "Spotify",
                               "title": "Focus playlist"})
            await _event(session, owner_id=mock_user.id, event_type="gps",
                         start=day.replace(hour=23),
                         end=day.replace(hour=23, minute=59),
                         data={"source": "gps", "place": "Home",
                               "lat": 49.28, "lon": -123.12})
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    descriptive = [s for s in structures
                   if (s.pattern or {}).get("descriptive_only")]
    for structure in descriptive:
        assert structure.state == "candidate", (
            structure.label, structure.state, structure.existence_confidence)
        # DK: no 0.69 clamp -- existence stays honest, the
        # descriptive_only hold keeps it tentative/unasked.
        assert "descriptive_only" in (
            structure.pattern or {}).get("evidence_holds", [])
    pending = list((
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == mock_user.id,
                ReviewItem.kind == "inferred_structure",
                ReviewItem.status == "pending",
            )
        )
    ).scalars().all())
    descriptive_ids = {s.id for s in descriptive}
    assert not [item for item in pending
                if item.source_id in descriptive_ids]
