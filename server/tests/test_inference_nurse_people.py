"""Night-shift / sparse-people inference (megaloop c4 finding 2).

c4: nurse role F1 1.0 -> 0 ("St. Mary Hospital" employment became
ratified junk projects "Mary"/"Hospital", no person structures) and
people F1 0 for student/nurse/retiree. Mechanisms pinned here with
names distinct from the sim personas:

- AF overnight-overlap home detection let a night-shift hospital
  out-dwell home overnight, so the hospital became the household
  candidate and was skipped as an org-role anchor.
- AF place-name tokens entered unit tokens, and the sensitive screen
  scanned every token/title in merged units: "hospital" in a Teams
  channel name tainted person candidates as a health inference and
  suppressed them before persistence.
- People who only appear in clipped email headers ("From: Name
  <addr>") or chat-digest sample authors never reached inference:
  clips are Captures, not Events, and nested sample authors were
  not read as people.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlmodel import select

from app.models.captures import Capture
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


async def _structures(session, owner_id):
    return list((
        await session.execute(
            select(InferredStructure).where(
                InferredStructure.owner_user_id == owner_id)
        )
    ).scalars().all())


def _labels(structures, kind=None):
    return [s.label for s in structures if kind is None or s.kind == kind]


async def _night_nurse(session, owner_id):
    for week in range(4):
        for dow in range(7):
            day = BASE + timedelta(days=week * 7 + dow)
            shift_day = dow in (0, 1, 3, 4)
            if shift_day:
                # Night shift dwell straight through the overnight
                # window: more 22:00-05:00 hours than home ever gets.
                await _event(
                    session, owner_id, "gps",
                    day.replace(hour=19), day.replace(hour=19)
                    + timedelta(hours=8),
                    {"source": "gps", "place": "St. Brigid Hospital",
                     "lat": 43.65, "lon": -79.38})
                await _event(
                    session, owner_id, "calendar_event",
                    day.replace(hour=6, minute=45),
                    day.replace(hour=7, minute=45),
                    {"source": "calendar",
                     "title": "Hospital shift at St. Brigid"})
            else:
                await _event(
                    session, owner_id, "gps",
                    day.replace(hour=23), day.replace(hour=23, minute=59),
                    {"source": "gps", "place": "Home on Queen Street East",
                     "lat": 43.66, "lon": -79.35})
            # Daytime sleep at the source-labelled home.
            await _event(
                session, owner_id, "gps",
                day.replace(hour=9), day.replace(hour=15),
                {"source": "gps", "place": "Home on Queen Street East",
                 "lat": 43.66, "lon": -79.35})
            # Teams chatter: people whose units carry the hospital
            # channel name as their title texture.
            for hour, author in ((10, "F. Osei"), (15, "J. Whitlock")):
                await _event(
                    session, owner_id, "message",
                    day.replace(hour=hour),
                    day.replace(hour=hour, minute=5),
                    {"source": "teams", "channel": "hospital-announcements",
                     "author": author,
                     "text": "Update on the ward schedule — see thread."})
            if dow == 2:
                await _event(
                    session, owner_id, "banking",
                    day.replace(hour=9, minute=5),
                    day.replace(hour=9, minute=6),
                    {"source": "banking",
                     "payee": "St Brigid Hospital payroll"})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_night_shift_hospital_is_employment_not_home(
        session, mock_user):
    await _night_nurse(session, mock_user.id)
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    employment = _labels(structures, "employment")
    assert any("Brigid" in label for label in employment), [
        (s.kind, s.label, s.state) for s in structures]
    # The hospital is a workplace, never the household candidate.
    household = [s for s in structures if s.kind == "household"]
    assert not any(
        "brigid" in str((s.pattern or {}).get("place_key") or "")
        for s in household), [(s.label, s.pattern) for s in household]
    # Coworkers in a hospital channel are people, not a health
    # inference about the user.
    people = _labels(structures, "person")
    assert any("Osei" in label for label in people), people
    assert any("Whitlock" in label for label in people), people
    # Place-name fragments are not projects.
    projects = _labels(structures, "project")
    assert not any(
        label in {"Brigid", "Hospital"} for label in projects), projects


async def _clip(session, owner_id, day, subject, text, privacy=None):
    capture = Capture(
        user_id=owner_id, kind="note", status="ready",
        captured_at=day, intent=subject, text_content=text,
        context_hints={"source": "clip", "source_app": "Mail"},
        privacy=privacy or {},
    )
    session.add(capture)
    await session.flush()
    return capture


@pytest.mark.asyncio
@pytest.mark.integration
async def test_people_from_clipped_email_and_chat_samples(
        session, mock_user):
    # Sparse non-corporate life: people appear only as clipped email
    # senders and chat-digest sample authors. No Teams, no org domain.
    for index in range(6):
        day = BASE + timedelta(days=index * 3, hours=9)
        await _clip(
            session, mock_user.id, day,
            "Harbour choir — weekly update",
            "From: Ruth Calder <ruth@example.org>\n"
            "Subject: Harbour choir — weekly update\n\n"
            "Everything is on track this week. — Ruth Calder")
    for index in range(5):
        day = BASE + timedelta(days=index * 4 + 1, hours=11)
        await _clip(
            session, mock_user.id, day,
            "Community garden — weekly update",
            "From: Peter Lindqvist <peter@example.org>\n"
            "Subject: Community garden — weekly update\n\n"
            "Everything is on track this week. — Peter Lindqvist")
    # Automated reminder senders are not people, however often they write.
    for index in range(12):
        day = BASE + timedelta(days=index * 2, hours=8)
        await _clip(
            session, mock_user.id, day,
            "Submit overtime claim form",
            "From: reminders@example.org\n"
            "Subject: Submit overtime claim form\n\n"
            "Reminder: please plan accordingly.")
    # An excluded capture is never inference evidence.
    for index in range(6):
        day = BASE + timedelta(days=index * 3, hours=20)
        await _clip(
            session, mock_user.id, day,
            "Private correspondence — weekly update",
            "From: Secret Correspondent <secret@example.org>\n"
            "Subject: Private correspondence — weekly update\n\nHi.",
            privacy={"excluded": True})
    # Chat digest: authors nested in samples, not a top-level field.
    for index in range(14):
        day = BASE + timedelta(days=index * 2, hours=18)
        await _event(
            session, mock_user.id, "message", day,
            day + timedelta(minutes=30),
            {"source": "discord", "server": "harbour-choir",
             "samples": [{"author": "ruth_dev", "text": "nice work"},
                         {"author": "peterl", "text": "see you there"}]})
    await session.commit()
    await run_inference(session, owner_user_id=mock_user.id)
    await session.commit()
    structures = await _structures(session, mock_user.id)
    people = _labels(structures, "person")
    assert any("Ruth Calder" in label for label in people), people
    assert any("Peter Lindqvist" in label for label in people), people
    assert not any("reminder" in label.casefold() for label in people), people
    assert not any("Secret" in label for label in people), people
