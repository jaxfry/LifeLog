"""Any-life platform P0s: personal day, commitment shapes, attribution.

Persona fixtures: rotating-shift nurse (day != calendar date), freelancer
(money owed *to* her), new parent (interval feeding, baby as subject,
partner as other actor). Synthetic data only; clocks injected where the
surface allows it. America/Vancouver is on permanent DST (UTC-7) from Mar 2026.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.files import Commitment, Notification
from app.models.ingest import Event, RawLog
from app.models.planning import PlanningProfile
from app.services.commitment_shapes import shape_state, validate_shape
from app.services.escalation import escalation_entries
from app.services.mcp_server import compile_context_brief
from app.services.personal_day import (
    personal_day_label,
    propose_from_activity,
    propose_from_sleep_windows,
    resolve_personal_day,
    resolve_wall_time,
    shift_out_of_sleep,
)

TZ = "America/Vancouver"
ZONE = ZoneInfo(TZ)


def _utc(local: datetime) -> datetime:
    """Naive local wall time -> naive UTC."""
    return local.replace(tzinfo=ZONE).astimezone(UTC).replace(tzinfo=None)


NURSE_ANCHOR = {
    "boundary_time": "17:00",  # wakes 17:00 before night shift
    "sleep_start": "08:00",
    "sleep_end": "16:00",
    "digest_offset_minutes": 40,
    "source": "ratified",
    "confidence": 0.9,
}


async def _grant(session: AsyncSession, user: User) -> ClientAccessGrant:
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=True, area_ids=[],
    )
    session.add(grant)
    await session.commit()
    return grant


# ------------------------------------------------------------- personal day

@pytest.mark.unit
def test_nurse_personal_day_spans_midnight() -> None:
    # 03:00 local on Jan 5, mid night-shift: still Jan 4's personal day.
    now = _utc(datetime(2027, 1, 5, 3, 0))
    day = resolve_personal_day(now, TZ, NURSE_ANCHOR)
    assert day.label == date(2027, 1, 4)
    assert day.start_utc == _utc(datetime(2027, 1, 4, 17, 0))
    assert day.end_utc == _utc(datetime(2027, 1, 5, 17, 0))
    assert day.source == "ratified"
    # Due "tonight" 03:00 buckets to the same personal day, not tomorrow.
    assert personal_day_label(now, TZ, NURSE_ANCHOR) == date(2027, 1, 4)
    # Unanchored = legacy calendar date exactly.
    legacy = resolve_personal_day(now, TZ, None)
    assert legacy.label == date(2027, 1, 5)
    assert legacy.source == "default"


@pytest.mark.unit
def test_rotating_roster_segments() -> None:
    anchor = {
        "boundary_time": "07:00",
        "segments": [
            {"from_date": "2027-01-06", "boundary_time": "17:00",
             "label": "nights", "sleep_start": "08:00", "sleep_end": "16:00"},
            {"from_date": "2027-01-10", "boundary_time": "07:00",
             "label": "days off"},
        ],
        "source": "ratified",
    }
    # Day-shift stretch: 02:00 Jan 5 belongs to Jan 4 (woke 07:00).
    assert personal_day_label(_utc(datetime(2027, 1, 5, 2)), TZ, anchor) == date(2027, 1, 4)
    # Night stretch: 03:00 Jan 8 belongs to Jan 7 (woke 17:00).
    night = resolve_personal_day(_utc(datetime(2027, 1, 8, 3)), TZ, anchor)
    assert night.label == date(2027, 1, 7)
    assert night.segment_label == "nights"
    # Recovery transition is honestly long, not split at midnight.
    recovery = resolve_personal_day(_utc(datetime(2027, 1, 9, 20)), TZ, anchor)
    assert recovery.label == date(2027, 1, 9)
    assert recovery.end_utc == _utc(datetime(2027, 1, 10, 7, 0))


@pytest.mark.unit
def test_dst_wall_time_disclosed_not_silent() -> None:
    instant, flag = resolve_wall_time(date(2026, 3, 8), time(2, 30), ZONE)
    assert flag == "nonexistent_shifted_forward"
    assert instant == datetime(2026, 3, 8, 10, 30)  # 03:30 PDT
    # BC stays on permanent DST after Mar 2026, so fall-back ambiguity
    # is exercised in Toronto (still switches): first 01:30 is EDT.
    instant, flag = resolve_wall_time(
        date(2026, 11, 1), time(1, 30), ZoneInfo("America/Toronto"),
    )
    assert flag == "ambiguous_first_occurrence"
    assert instant == datetime(2026, 11, 1, 5, 30)
    instant, flag = resolve_wall_time(date(2027, 1, 4), time(17, 0), ZONE)
    assert flag is None and instant == datetime(2027, 1, 5, 0, 0)  # PDT (permanent DST)


@pytest.mark.unit
def test_propose_anchor_from_sleep_windows_and_activity() -> None:
    windows = [
        (_utc(datetime(2027, 1, day, 8, 5)), _utc(datetime(2027, 1, day, 16, 10)))
        for day in range(1, 6)
    ]
    proposal = propose_from_sleep_windows(windows, TZ)
    assert proposal is not None
    assert proposal.boundary_time == time(16, 10)
    assert proposal.confidence > 0.5
    assert proposal.evidence and "sleep" in proposal.evidence[0]
    # Too little evidence proposes nothing rather than guessing.
    assert propose_from_sleep_windows(windows[:2], TZ) is None

    stamps = [
        _utc(datetime(2027, 1, day, hour, 15))
        for day in range(1, 8) for hour in range(7, 24)
    ]
    activity = propose_from_activity(stamps, TZ)
    assert activity is not None
    assert activity.boundary_time == time(7, 0)
    assert activity.confidence <= 0.6  # weak evidence stays labelled weak


@pytest.mark.unit
def test_shift_out_of_sleep_never_wakes() -> None:
    scheduled = _utc(datetime(2027, 1, 6, 10, 0))  # inside 08:00-16:00 sleep
    shifted, reason = shift_out_of_sleep(
        scheduled, TZ, NURSE_ANCHOR,
        deadline_utc=_utc(datetime(2027, 1, 7, 3, 0)),
    )
    assert reason == "deferred_to_wake"
    assert shifted == _utc(datetime(2027, 1, 6, 16, 0))
    # Deadline before wake: fire just before sleep instead of during it.
    shifted, reason = shift_out_of_sleep(
        scheduled, TZ, NURSE_ANCHOR,
        deadline_utc=_utc(datetime(2027, 1, 6, 12, 0)),
    )
    assert reason == "moved_before_sleep"
    assert shifted == _utc(datetime(2027, 1, 6, 7, 59))


@pytest.mark.unit
def test_escalation_buckets_by_personal_day() -> None:
    from app.models.context import ReviewItem

    item = ReviewItem(
        id=uuid.uuid4(), user_id=uuid.uuid4(), kind="source_obligation",
        source_type="capture", source_id=uuid.uuid4(),
        title="Track this obligation? Registration renewal", status="pending",
    )
    due_at = _utc(datetime(2027, 1, 5, 3, 0))  # tonight, mid-shift
    previews = {item.id: {
        "source_available": True, "title": "Registration renewal",
        "due_at": due_at.isoformat(), "due_date": "2027-01-05",
        "timezone": TZ,
    }}
    now = _utc(datetime(2027, 1, 4, 18, 0))  # just woke, before shift
    entries = escalation_entries(
        [item], previews, now=now, today=date(2027, 1, 4),
        due_label=lambda instant: personal_day_label(instant, TZ, NURSE_ANCHOR),
    )
    assert entries[0]["bucket"] == "due_today"
    # Calendar bucketing would have called it tomorrow.
    legacy = escalation_entries(
        [item], previews, now=now, today=date(2027, 1, 4),
    )
    assert legacy[0]["bucket"] == "due_tomorrow"


# --------------------------------------------------------- commitment shapes

@pytest.mark.unit
def test_interval_shape_parent_feeding() -> None:
    now = datetime(2027, 1, 4, 12, 0)
    data = {"shape": validate_shape({
        "type": "interval", "every_minutes": 180, "tolerance_minutes": 30,
        "last_done_at": (now - timedelta(minutes=150)).isoformat(),
        "inferred": True,
    })}
    state = shape_state(data, due_at=None, not_before=None, now=now)
    assert state is not None
    assert state["state"] == "due"
    assert state["minutes_since_last"] == 150
    assert state["inferred"] is True  # observed rhythm, not a prescription
    assert state["time_semantics"] == "interval"
    # No last-done evidence: unknown, never an invented schedule.
    unknown = shape_state(
        {"shape": validate_shape({"type": "interval", "every_minutes": 180})},
        due_at=None, not_before=None, now=now,
    )
    assert unknown is not None and unknown["state"] == "unknown"
    assert unknown["next_due_at"] is None


@pytest.mark.unit
def test_window_threshold_owed_states() -> None:
    now = datetime(2027, 1, 20, 12, 0)
    window = shape_state(
        {"shape": validate_shape({
            "type": "window",
            "window_start": "2027-01-18T00:00:00",
            "window_end": "2027-01-21T00:00:00",
        })},
        due_at=None, not_before=None, now=now,
    )
    assert window is not None and window["state"] == "closing"

    threshold = shape_state(
        {"shape": validate_shape({
            "type": "threshold", "metric": "odometer_km",
            "comparator": "gte", "threshold_value": 80000,
            "current_value": 79400, "warn_within": 800, "unit": "km",
        })},
        due_at=None, not_before=None, now=now,
    )
    assert threshold is not None and threshold["state"] == "due_soon"

    owed = shape_state(
        {"shape": validate_shape({
            "type": "owed_to_me", "counterparty": "Client B",
            "amount": 2400, "currency": "cad", "state": "sent",
            "sent_at": "2026-12-20T00:00:00", "due_at": "2027-01-08T00:00:00",
        })},
        due_at=None, not_before=None, now=now,
    )
    assert owed is not None
    assert owed["state"] == "late" and owed["days_late"] == 12
    assert owed["currency"] == "CAD"

    with pytest.raises(ValueError):
        validate_shape({"type": "interval"})
    with pytest.raises(ValueError):
        validate_shape({"type": "owed_to_me", "amount": 10})
    with pytest.raises(ValueError):
        validate_shape({"type": "window", "window_start": "2027-01-02T00:00:00",
                        "window_end": "2027-01-01T00:00:00"})


# ------------------------------------------------------------ integration

@pytest.mark.asyncio
@pytest.mark.integration
async def test_nurse_brief_buckets_tonight_as_today(
    session: AsyncSession, mock_user: User,
) -> None:
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=TZ,
        data={"personal_day": NURSE_ANCHOR},
    ))
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Registration renewal",
        status="planned", due_at=_utc(datetime(2027, 1, 5, 3, 0)),
        data={"deadline_timezone": TZ, "date_status": "resolved",
              "due_local_date": "2027-01-05"},
    ))
    await session.commit()
    grant = await _grant(session, mock_user)
    # 18:00 local Jan 4: just woke, before the night shift.
    brief = await compile_context_brief(
        session, grant, max_chars=6000, now=_utc(datetime(2027, 1, 4, 18, 0)),
    )
    assert brief["personal_day"]["label"] == "2027-01-04"
    assert brief["personal_day"]["source"] == "ratified"
    assert brief["counts"]["due_today"] == 1
    assert brief["counts"]["due_tomorrow"] == 0
    entry = brief["open_commitments"][0]
    assert entry["is_due_today"] is True
    assert entry["due_date"] == "2027-01-05"  # stated date stays honest


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nurse_digest_follows_wake_not_calendar(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import attention

    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=TZ,
        data={"personal_day": NURSE_ANCHOR},
    ))
    await session.commit()
    # 10:00 local: asleep after nights. Legacy digest would be 18:00
    # calendar; anchored digest is wake (17:00) + 40m, labelled Jan 5.
    monkeypatch.setattr(
        attention, "_now", lambda: _utc(datetime(2027, 1, 5, 10, 0)),
    )
    scheduled, label = await attention._digest_schedule(
        session, mock_user.id, attention.AttentionSettings(level="digest"),
    )
    assert scheduled == _utc(datetime(2027, 1, 5, 17, 40))
    assert label == "2027-01-05"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reminder_never_lands_in_sleep(
    session: AsyncSession, mock_user: User,
    async_client: AsyncClient,
) -> None:
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone=TZ,
        data={"personal_day": NURSE_ANCHOR},
    ))
    await session.commit()
    due = _utc(datetime(2027, 1, 7, 3, 0))
    response = await async_client.post("/api/v1/commitments", json={
        "title": "Renew registration", "due_at": due.isoformat() + "Z",
        "data": {"reminder_at": _utc(datetime(2027, 1, 6, 10, 0)).isoformat() + "Z",
                 "deadline_timezone": TZ},
    })
    assert response.status_code == 201, response.text
    notification = (await session.execute(select(Notification))).scalars().one()
    # 10:00 reminder is inside sleep; deferred to wake 16:00, before due.
    assert notification.scheduled_for == _utc(datetime(2027, 1, 6, 16, 0))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_freelancer_owed_to_me_lifecycle(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    due = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=12)
    response = await async_client.post("/api/v1/commitments", json={
        "title": "Invoice 14 — Client B",
        "shape": {
            "type": "owed_to_me", "counterparty": "Client B",
            "amount": 2400, "currency": "CAD", "state": "sent",
            "sent_at": (due - timedelta(days=19)).isoformat(),
            "due_at": due.isoformat(),
        },
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["data"]["shape"]["type"] == "owed_to_me"
    assert body["due_at"] is not None  # chase date on the spine
    record_id = body["id"]

    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(session, grant, max_chars=6000)
    entry = brief["open_commitments"][0]
    assert entry["shape_state"]["state"] == "late"
    assert entry["shape_state"]["counterparty"] == "Client B"
    assert brief["counts"]["overdue"] == 1

    # Chase, then paid: sent != paid until the money actually arrives.
    shape = {**body["data"]["shape"], "state": "chased", "chase_count": 1,
             "last_chased_at": datetime.now(UTC).replace(tzinfo=None).isoformat()}
    response = await async_client.patch(
        f"/api/v1/commitments/{record_id}", json={"shape": shape},
    )
    assert response.status_code == 200, response.text
    response = await async_client.post(
        f"/api/v1/commitments/{record_id}/outcome", json={"state": "paid"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"
    assert response.json()["data"]["shape"]["state"] == "paid"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_parent_interval_subject_and_other_actor(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    session.add(PlanningProfile(owner_user_id=mock_user.id, timezone=TZ))
    await session.commit()
    last_feed = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=150)
    response = await async_client.post("/api/v1/commitments", json={
        "title": "Feed",
        "subject": {"kind": "other", "label": "baby"},
        "shape": {
            "type": "interval", "every_minutes": 180,
            "tolerance_minutes": 30, "last_done_at": last_feed.isoformat(),
            "inferred": True,
        },
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["data"]["subject"] == {"kind": "other", "label": "baby"}
    assert body["data"]["time_semantics"] == "interval"
    assert body["due_at"] is None  # interval is not a deadline
    record_id = body["id"]
    notification = (await session.execute(select(Notification))).scalars().one()
    assert notification.scheduled_for == last_feed + timedelta(minutes=180)

    # Partner logs a feed from the shared phone: actor=other, subject=baby.
    response = await async_client.post("/api/v1/captures/notes", json={
        "text": "fed left side, 20 min",
        "actor_kind": "other", "actor_label": "partner",
        "subject_kind": "other", "subject_label": "baby",
    })
    assert response.status_code == 201, response.text
    capture = response.json()["capture"]
    assert capture["actor_kind"] == "other"
    assert capture["subject_label"] == "baby"
    assert capture["attribution_source"] == "explicit"

    # Owner's own note about the baby briefs with its subject; the
    # partner's capture is quarantined from the owner's recent activity.
    response = await async_client.post("/api/v1/captures/notes", json={
        "text": "clinic card photo taken",
        "subject_kind": "other", "subject_label": "baby",
    })
    assert response.status_code == 201, response.text
    grant = await _grant(session, mock_user)
    brief = await compile_context_brief(session, grant, max_chars=8000)
    snippets = [item["snippet"] for item in brief["recent_captures"]]
    assert any("clinic card" in snippet for snippet in snippets)
    assert not any("fed left side" in snippet for snippet in snippets)
    entry = brief["open_commitments"][0]
    assert entry["shape_state"]["state"] in {"due", "due_soon"}
    assert entry["subject"]["label"] == "baby"

    # Progress (a feed) resets the interval clock and re-arms reminder.
    fed_at = datetime.now(UTC).replace(tzinfo=None)
    response = await async_client.post(
        f"/api/v1/commitments/{record_id}/progress",
        json={"observed_at": fed_at.isoformat(), "unit": "feed"},
    )
    assert response.status_code == 201, response.text
    record = await session.get(Commitment, uuid.UUID(record_id))
    assert record is not None
    assert record.data["shape"]["last_done_at"] == fed_at.isoformat()
    # Next cycle gets its own reminder (per-cycle key), old one retired.
    session.expire_all()  # API wrote through a different session
    notifications = list((await session.execute(select(Notification))).scalars())
    pending = [n for n in notifications if n.status == "pending"]
    assert len(pending) == 1
    assert pending[0].scheduled_for == fed_at + timedelta(minutes=180)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_attribution_defaults_and_correction_sticks(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    response = await async_client.post("/api/v1/captures/notes", json={
        "text": "shared tablet note", "actor_kind": "unknown",
    })
    assert response.status_code == 201, response.text
    capture = response.json()["capture"]
    assert capture["actor_kind"] == "unknown"
    assert capture["subject_kind"] == "self"
    # One-tap correction: "yes, that was me" — explicit, confidence 1.
    response = await async_client.patch(
        f"/api/v1/captures/{capture['id']}/attribution",
        json={"actor_kind": "owner"},
    )
    assert response.status_code == 200, response.text
    corrected = response.json()["capture"]
    assert corrected["actor_kind"] == "owner"
    assert corrected["attribution_confidence"] == 1.0
    assert corrected["attribution_source"] == "explicit"

    # Source events default to unknown actor, never assumed owner.
    log = RawLog(device_id="scale-1", extension_id="test", payload_hash="x")
    session.add(log)
    await session.flush()
    event = Event(
        owner_user_id=mock_user.id, source_log_id=log.id,
        event_type="weight", start_time=datetime.now(UTC).replace(tzinfo=None),
        data={"kg": 70},
    )
    session.add(event)
    await session.commit()
    assert event.actor_kind == "unknown"
    assert event.subject_kind == "unknown"
    stored = (await session.execute(select(Capture))).scalars().first()
    assert stored is not None and stored.actor_kind == "owner"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_personal_day_propose_then_ratify(
    session: AsyncSession, mock_user: User, async_client: AsyncClient,
) -> None:
    response = await async_client.put("/api/v1/planning/profile", json={
        "timezone": TZ, "quiet_hours": {"start": "08:00", "end": "16:00"},
    })
    assert response.status_code == 200, response.text
    # Proposal is inferred + evidenced, but changes nothing yet.
    response = await async_client.post("/api/v1/planning/personal-day/propose")
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["anchor"] is None
    assert view["proposal"]["boundary_time"] == "16:00"
    assert view["proposal"]["status"] == "proposed"
    assert view["current"]["source"] == "default"
    # Ratify as-is (empty body = accept proposal).
    response = await async_client.put("/api/v1/planning/personal-day", json={
        "timezone": TZ,
    })
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["anchor"]["boundary_time"] == "16:00"
    assert view["anchor"]["source"] == "ratified"
    assert view["proposal"] is None
    assert view["current"]["source"] == "ratified"
    # Profile PUT must not wipe the ratified anchor.
    response = await async_client.put("/api/v1/planning/profile", json={
        "timezone": TZ, "quiet_hours": {"start": "08:00", "end": "16:00"},
    })
    assert response.status_code == 200, response.text
    response = await async_client.get("/api/v1/planning/personal-day")
    assert response.json()["anchor"]["boundary_time"] == "16:00"
    # Clearing returns to calendar bucketing.
    response = await async_client.delete("/api/v1/planning/personal-day")
    assert response.json()["anchor"] is None
    assert response.json()["current"]["source"] == "default"
