"""Megaloop cycle 5 impl Z: slow-time cadence, FR/EN rendering, learned
reminder timing. Synthetic only.

Walls pinned here:
- annual/decadal rhythms are representable, phase-shaped (dormant ->
  approaching -> due), and surface in the brief inside their lead
  window instead of being age-decayed into invisibility;
- system-generated brief/card text renders in the owner's language
  while the owner's own titles pass through verbatim;
- reminder timing is learned from snooze/completion behaviour and the
  ratified personal day only while the owner never chose a preset —
  explicit choices always win, weak evidence learns nothing.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.client_grants import ClientAccessGrant
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services.brief_quality import (
    capture_salience,
    overflow_line,
    render_compact,
    thread_salience,
)
from app.services.cadence import (
    cadence_salience,
    classify_cadence,
    infer_cadence,
    lead_days,
    next_occurrence,
    reminder_lead_days,
)
from app.services.commitment_shapes import shape_reminder, shape_state, validate_shape
from app.services.commitments import apply_deadline_default, reminder_time
from app.services.language import msg, normalize_language, resolve_language
from app.services.mcp_server import compile_context_brief
from app.services.reminder_learning import ReminderSignal, learn_timing

NOW = datetime(2027, 1, 4, 17, 0)  # naive UTC, Monday 09:00 Vancouver
TZ = "America/Vancouver"


def _grant(session: AsyncSession, user: User) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_z",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"],
    )
    session.add(grant)
    return grant


# ------------------------------------------------------------ cadence


@pytest.mark.unit
def test_cadence_classification_and_lead_windows() -> None:
    assert classify_cadence(1) == "daily"
    assert classify_cadence(7) == "weekly"
    assert classify_cadence(30) == "monthly"
    assert classify_cadence(120) == "seasonal"
    assert classify_cadence(365) == "annual"
    assert classify_cadence(3 * 365) == "multi_year"
    assert classify_cadence(10 * 365) == "decadal"
    # Surfacing lead scales with period, capped; buzz lead is narrower.
    assert lead_days(365) == pytest.approx(29.2)
    assert lead_days(3650) == 180
    assert reminder_lead_days(365) == pytest.approx(14.6)
    assert reminder_lead_days(3650) == 60


@pytest.mark.unit
def test_annual_salience_is_phase_shaped_not_age_decayed() -> None:
    dormant = cadence_salience(200, 365)
    approaching = cadence_salience(20, 365)
    imminent = cadence_salience(2, 365)
    overdue = cadence_salience(-10, 365)
    assert dormant < 0.1  # present, never nagging
    assert 0.35 < approaching < imminent < overdue
    # A decadal item a month overdue is not yet screaming; a year is.
    assert cadence_salience(-30, 3650) < cadence_salience(-365, 3650)
    # Milestone occurrence boosts inside the lead window only.
    assert cadence_salience(10, 365, milestone=True) > cadence_salience(10, 365)
    assert cadence_salience(200, 365, milestone=True) == cadence_salience(200, 365)


@pytest.mark.unit
def test_thread_and_capture_salience_honour_slow_cadence() -> None:
    last_year = NOW - timedelta(days=345)  # annual, next in ~20 days
    plain = thread_salience(last_year, now=NOW)
    cadenced = thread_salience(last_year, now=NOW, period_days=365)
    assert plain < 0.01  # age decay buried it
    assert cadenced > 0.4  # phase curve surfaces it
    assert capture_salience(last_year, now=NOW, period_days=365) > 0.4
    # Dormant annual capture stays quiet.
    dormant = NOW - timedelta(days=165)  # next in ~200 days
    assert capture_salience(dormant, now=NOW, period_days=365) < 0.1


@pytest.mark.unit
def test_next_occurrence_calendar_years_and_feb29() -> None:
    nxt, number, adjusted = next_occurrence(
        date(2020, 2, 29), period_years=1, today=date(2027, 1, 4))
    assert nxt == date(2027, 2, 28) and adjusted is True and number == 8
    nxt, number, adjusted = next_occurrence(
        date(2017, 6, 15), period_years=10, today=date(2027, 1, 4))
    assert nxt == date(2027, 6, 15) and number == 2 and adjusted is False


@pytest.mark.unit
def test_infer_cadence_demands_regularity() -> None:
    annual = infer_cadence([
        date(2023, 6, 15), date(2024, 6, 14), date(2025, 6, 15),
        date(2026, 6, 15),
    ])
    assert annual is not None
    assert annual.kind == "annual" and annual.confidence > 0.5
    decadal = infer_cadence([
        date(2007, 9, 1), date(2017, 9, 2), date(2027, 9, 1)])
    assert decadal is not None and decadal.kind == "decadal"
    # Two dates are a coincidence; scattered gaps are not a rhythm.
    assert infer_cadence([date(2017, 1, 1), date(2027, 1, 1)]) is None
    assert infer_cadence([
        date(2020, 1, 1), date(2020, 3, 1), date(2023, 1, 1),
        date(2023, 2, 1),
    ]) is None


@pytest.mark.unit
def test_interval_shape_represents_annual_and_decadal() -> None:
    annual = validate_shape(
        {"type": "interval", "every_minutes": 365 * 1440})
    assert annual["every_minutes"] == 365 * 1440
    # Default tolerance scales (~2% of period), not a sixth of a year.
    assert annual["tolerance_minutes"] == int(365 * 1440 * 0.02)
    decadal = validate_shape(
        {"type": "interval", "every_minutes": 10 * 365 * 1440})
    assert decadal["tolerance_minutes"] == 30 * 1440
    with pytest.raises(ValueError):
        validate_shape({"type": "interval", "every_minutes": 21 * 365 * 1440})


@pytest.mark.unit
def test_slow_interval_due_soon_only_inside_lead_window() -> None:
    last_done = NOW - timedelta(days=305)  # annual, next in 60 days
    data = {"shape": validate_shape({
        "type": "interval", "every_minutes": 365 * 1440,
        "last_done_at": last_done.isoformat(),
    })}
    state = shape_state(data, due_at=None, not_before=None, now=NOW)
    assert state["state"] == "upcoming"  # 60d out: dormant, not due_soon
    assert state["cadence"]["kind"] == "annual"
    assert state["cadence"]["phase"] == "dormant"

    last_done = NOW - timedelta(days=345)  # next in 20 days
    data["shape"]["last_done_at"] = last_done.isoformat()
    state = shape_state(data, due_at=None, not_before=None, now=NOW)
    assert state["state"] == "due_soon"
    assert state["cadence"]["phase"] == "approaching"


@pytest.mark.unit
def test_slow_interval_reminder_buzzes_ahead_not_on_the_day() -> None:
    last_done = datetime(2026, 2, 1, 9, 0)
    data = {"shape": validate_shape({
        "type": "interval", "every_minutes": 365 * 1440,
        "last_done_at": last_done.isoformat(),
    })}
    handled, instant = shape_reminder(data, due_at=None, not_before=None)
    assert handled and instant is not None
    next_due = last_done + timedelta(days=365)
    assert instant == next_due - timedelta(days=reminder_lead_days(365))
    # Explicit lead wins over the cadence default.
    handled, instant = shape_reminder(
        {**data, "reminder_lead_minutes": 60},
        due_at=None, not_before=None)
    assert instant == next_due - timedelta(minutes=60)
    # Short intervals keep firing at the due instant.
    short = {"shape": validate_shape({
        "type": "interval", "every_minutes": 180,
        "last_done_at": last_done.isoformat(),
    })}
    _, instant = shape_reminder(short, due_at=None, not_before=None)
    assert instant == last_done + timedelta(minutes=180)


# ------------------------------------------------------------ language


@pytest.mark.unit
def test_language_resolution_and_plurals() -> None:
    assert normalize_language("fr-CA") == "fr"
    assert normalize_language("fr_FR") == "fr"
    assert normalize_language("en-US") == "en"
    assert normalize_language("de") is None
    assert resolve_language({"language": "fr"}) == ("fr", "profile")
    assert resolve_language({"locale": "fr-CA"}) == ("fr", "profile")
    assert resolve_language({}) == ("en", "default")
    assert resolve_language({"language": "fr"}, explicit="en") == (
        "en", "explicit")
    assert msg("fr", "pending_inbox", n=1).startswith("1 élément")
    assert msg("fr", "pending_inbox", n=3).startswith("3 éléments")
    assert msg("en", "pending_inbox", n=1).startswith("1 item")
    assert overflow_line({"due_today": 2}, "fr") == "+2 autres à faire aujourd'hui"
    assert overflow_line({"due_today": 2}) == "+2 more due today"


@pytest.mark.unit
def test_compact_brief_renders_french_system_text() -> None:
    brief = render_compact(
        moment="wake",
        due=[{"title": "Physics problem set", "due_date": "2027-01-04",
              "id": "x", "protected": True}],
        needs_review=[], unreadable_captures=0, pending_inbox_count=2,
        max_chars=2000, awaiting_phone_sync_count=1,
        overflow={"due_tomorrow": 2}, today=date(2027, 1, 4),
        language="fr",
    )
    assert brief["language"] == "fr"
    assert "non synchronisé" in brief["awaiting_phone_sync_line"]
    assert brief["overflow_line"] == "+2 autres à faire demain"
    # Owner's title verbatim, never translated.
    assert brief["open_commitments"][0]["title"] == "Physics problem set"


async def _profile(
    session: AsyncSession, user: User, data: dict,
) -> PlanningProfile:
    profile = PlanningProfile(owner_user_id=user.id, timezone=TZ, data=data)
    session.add(profile)
    await session.commit()
    return profile


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_renders_owner_language_and_cadence(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user, {"language": "fr"})
    today = date(2027, 1, 4)
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Physics problem set",
        status="planned",
        data={"due_date": today.isoformat(), "deadline_timezone": TZ},
    ))
    # Annual rhythm approaching (next in ~20 days) and one dormant.
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Renouveler le passeport",
        status="planned",
        data={"shape": validate_shape({
            "type": "interval", "every_minutes": 365 * 1440,
            "last_done_at": (NOW - timedelta(days=345)).isoformat(),
        })},
    ))
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Dormant annual",
        status="planned",
        data={"shape": validate_shape({
            "type": "interval", "every_minutes": 365 * 1440,
            "last_done_at": (NOW - timedelta(days=165)).isoformat(),
        })},
    ))
    grant = _grant(session, mock_user)
    await session.commit()

    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=8000, now=NOW)
    assert brief["language"] == "fr"
    assert brief["language_source"] == "profile"
    highlights = "\n".join(brief["highlights"])
    assert "À faire aujourd'hui : Physics problem set" in highlights
    assert "Bientôt, dans 20 jours : Renouveler le passeport (chaque année)" \
        in highlights
    assert "Dormant annual" not in highlights
    entries = {e["title"]: e for e in brief["open_commitments"]}
    assert entries["Renouveler le passeport"]["cadence"]["phase"] == "approaching"
    assert entries["Renouveler le passeport"]["salience"] > \
        entries["Dormant annual"]["salience"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_english_default_unchanged(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Physics problem set",
        status="planned",
        data={"due_date": "2027-01-04", "deadline_timezone": TZ},
    ))
    grant = _grant(session, mock_user)
    await session.commit()
    brief = await compile_context_brief(
        session, grant, moment="wake", max_chars=8000, now=NOW)
    assert brief["language"] == "en"
    assert "Due today: Physics problem set" in brief["highlights"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_language_endpoint_one_knob_and_profile_cannot_clobber(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    response = await async_client.put(
        "/api/v1/planning/language",
        json={"language": "fr", "timezone": TZ})
    assert response.status_code == 200, response.text
    assert response.json() == {
        "language": "fr", "source": "profile", "supported": ["en", "fr"]}
    response = await async_client.get("/api/v1/planning/language")
    assert response.json()["language"] == "fr"
    # A generic profile write must not silently drop the language.
    response = await async_client.put("/api/v1/planning/profile", json={
        "timezone": TZ, "data": {"language": "en"},
    })
    assert response.status_code == 200, response.text
    response = await async_client.get("/api/v1/planning/language")
    assert response.json()["language"] == "fr"
    response = await async_client.put(
        "/api/v1/planning/language", json={"language": None, "timezone": TZ})
    assert response.json() == {
        "language": "en", "source": "default", "supported": ["en", "fr"]}


# ------------------------------------------------------ reminder learning


def _signals(kind: str, minutes: int, lead: float, count: int,
             weight: float = 1.0) -> list[ReminderSignal]:
    return [
        ReminderSignal(
            kind=kind, local_minutes=minutes, lead_days=lead,
            weight=weight, at=NOW - timedelta(days=7 * i),
        )
        for i in range(count)
    ]


@pytest.mark.unit
def test_learn_timing_from_evening_behaviour() -> None:
    signals = (
        _signals("snooze", 19 * 60, 1, 4, weight=1.5)
        + _signals("completion", 20 * 60, 1, 4)
    )
    learned = learn_timing(signals, now=NOW)
    assert learned is not None
    assert learned.lead_days == 1
    # Evening, shrunk partway toward the 09:00 standard, quarter-hour.
    assert 17 <= learned.local_hour <= 20
    assert learned.local_minute in (0, 15, 30, 45)
    assert learned.confidence >= 0.5
    assert {e["kind"] for e in learned.evidence} == {"snooze", "completion"}


@pytest.mark.unit
def test_learn_timing_declines_weak_or_scattered_evidence() -> None:
    assert learn_timing(_signals("completion", 19 * 60, 1, 2), now=NOW) is None
    scattered = (
        _signals("completion", 3 * 60, 0, 3)
        + _signals("completion", 15 * 60, 1, 3)
    )
    assert learn_timing(scattered, now=NOW) is None
    # Stale behaviour decays away.
    stale = [
        ReminderSignal(kind="completion", local_minutes=19 * 60,
                       lead_days=1, weight=1.0,
                       at=NOW - timedelta(days=720 + i))
        for i in range(6)
    ]
    assert learn_timing(stale, now=NOW) is None


@pytest.mark.unit
def test_learn_timing_from_personal_day_anchor() -> None:
    anchor = {
        "boundary_time": "17:00", "sleep_start": "08:00",
        "sleep_end": "17:00", "digest_offset_minutes": 60,
    }
    learned = learn_timing([], now=NOW, anchor=anchor)
    assert learned is not None
    assert (learned.local_hour, learned.local_minute) == (18, 0)
    assert learned.lead_days == 0
    # A conventional wake teaches nothing new.
    assert learn_timing([], now=NOW, anchor={
        "boundary_time": "07:00", "sleep_start": "23:00",
        "sleep_end": "07:00",
    }) is None
    # Behaviour pointing into sleep is moved to wake + offset.
    signals = _signals("completion", 10 * 60, 0, 6)
    learned = learn_timing(signals, now=NOW, anchor=anchor)
    assert learned is not None and learned.local_hour == 18


async def _seed_evening_behaviour(
    session: AsyncSession, user: User,
) -> None:
    """Completions the evening before due + snoozes to the evening."""
    for i in range(5):
        due_day = date(2026, 12, 1) + timedelta(days=3 * i)
        session.add(Commitment(
            owner_user_id=user.id, title=f"Done {i}", status="completed",
            completed_at=datetime(
                due_day.year, due_day.month, due_day.day, 3, 0,
            ) - timedelta(days=1),  # 19:00 Vancouver the evening before
            data={"due_date": due_day.isoformat(), "deadline_timezone": TZ},
        ))
    for i in range(3):
        due_day = date(2026, 12, 20) + timedelta(days=i)
        commitment = Commitment(
            owner_user_id=user.id, title=f"Snoozed {i}", status="planned",
            data={"due_date": due_day.isoformat(), "deadline_timezone": TZ},
        )
        session.add(commitment)
        await session.flush()
        original = Notification(
            owner_user_id=user.id, commitment_id=commitment.id,
            kind="commitment_due", title=commitment.title,
            scheduled_for=datetime(due_day.year, due_day.month, due_day.day, 17, 0),
            status="delivered",
            idempotency_key=f"due:{commitment.id}",
            created_at=NOW - timedelta(days=10 - i),
        )
        session.add(original)
        await session.flush()
        session.add(Notification(
            owner_user_id=user.id, commitment_id=commitment.id,
            kind="commitment_due", title=commitment.title,
            # Snoozed from 09:00 local to 19:00 local the day before due.
            scheduled_for=datetime(
                due_day.year, due_day.month, due_day.day, 3, 0)
            - timedelta(days=1),
            status="delivered",
            idempotency_key=f"snooze:{original.id}:{i}",
            payload={"delivery": {"snooze_of": str(original.id)}},
            created_at=NOW - timedelta(days=10 - i),
        ))
    await session.commit()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_learned_timing_applies_only_without_chosen_preset(
    session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user, {})  # never chose a preset
    await _seed_evening_behaviour(session, mock_user)
    record = Commitment(
        owner_user_id=mock_user.id, title="Essay", status="planned",
        data={"due_date": "2027-01-10", "deadline_timezone": TZ},
    )
    session.add(record)
    await session.flush()
    await apply_deadline_default(session, record)
    assert record.data["reminder_default"] == "learned"
    assert record.data["reminder_lead_days"] == 1
    assert 17 <= record.data["reminder_local_hour"] <= 20
    assert record.data["reminder_learned"]["evidence"]
    # The learned time is what actually schedules (evening before, local).
    scheduled = reminder_time(record)
    assert scheduled is not None
    local = scheduled.replace(tzinfo=UTC).astimezone(
        __import__("zoneinfo").ZoneInfo(TZ))
    assert local.date() == date(2027, 1, 9)
    assert 17 <= local.hour <= 20


@pytest.mark.asyncio
@pytest.mark.integration
async def test_chosen_preset_and_explicit_item_beat_learning(
    session: AsyncSession, mock_user: User,
) -> None:
    # Explicitly choosing "standard" is a choice learning must not override.
    await _profile(session, mock_user, {"deadline_reminder": "standard"})
    await _seed_evening_behaviour(session, mock_user)
    record = Commitment(
        owner_user_id=mock_user.id, title="Essay", status="planned",
        data={"due_date": "2027-01-10", "deadline_timezone": TZ},
    )
    session.add(record)
    await session.flush()
    await apply_deadline_default(session, record)
    assert record.data["reminder_default"] == "standard"
    assert "reminder_lead_days" not in record.data

    # Per-item explicit timing is untouched even with no preset.
    explicit = Commitment(
        owner_user_id=mock_user.id, title="Explicit", status="planned",
        data={"due_date": "2027-01-10", "deadline_timezone": TZ,
              "reminder_lead_days": 3, "reminder_local_hour": 8},
    )
    session.add(explicit)
    await session.flush()
    await apply_deadline_default(session, explicit)
    assert explicit.data["reminder_lead_days"] == 3
    assert "reminder_default" not in explicit.data


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reminder_default_endpoint_explains_learning(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
) -> None:
    await _profile(session, mock_user, {"language": "fr"})
    await _seed_evening_behaviour(session, mock_user)
    response = await async_client.get("/api/v1/commitments/reminder-default")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["preset"] == "standard"
    assert body["preset_chosen"] is False
    assert body["learned_applies"] is True
    assert body["learned"]["lead_days"] == 1
    assert body["learned"]["evidence"]

    # Any-life cards carry language, labels and the same explanation.
    response = await async_client.get("/api/v1/anylife/surface")
    assert response.status_code == 200, response.text
    surface = response.json()
    assert surface["language"] == "fr"
    assert surface["labels"]["your_day"] == "Votre journée"
    assert surface["labels"]["reminder_timing"] == "Quand les rappels arrivent"
    assert surface["reminder_timing"]["learned_applies"] is True
