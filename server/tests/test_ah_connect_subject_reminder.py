"""Megaloop AH backend seams behind the web UI (REAUDIT-c7 ranked 2/3/4).

- Connecting a source needs no cron: the adapter manifest cadence is
  inherited at create time.
- A grant scoped to one person needs no Life Area, and an explicit
  person grant is wall-filtered even before that partition holds
  anything (no owner-row leak through search or LIFE.md).
- Reminder correction is a tap on the reminder (too early / too late /
  never) that moves it one rung and teaches learned timing; a chosen
  preset can be handed back to learning.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.config import Extension
from app.models.files import Commitment, Notification
from app.models.planning import PlanningProfile
from app.services import subjects as subj
from app.services.client_grants import issue_grant, resolve_grant_areas
from app.services.mcp_server import handle_mcp_rpc
from app.services.reminder_learning import gather_signals, shift_timing
from app.services.retrieval import upsert_search_document


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _owner(session: AsyncSession, name: str) -> User:
    user = User(username=name, hashed_password="x", is_active=True)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


@pytest.mark.asyncio
@pytest.mark.integration
async def test_connect_inherits_manifest_cadence_no_cron_typed(
    async_client, session, mock_user,
) -> None:
    session.add(Extension(
        id="com.lifelog.calendar", version="0.2.0",
        config={
            "id": "com.lifelog.calendar", "version": "0.2.0",
            "capabilities": ["collector", "normalizer"],
            "poll_cadence_hint": "*/15 * * * *",
            "oauth": {"provider": "google_calendar"},
        },
    ))
    await session.commit()
    response = await async_client.post("/api/v1/sources", json={
        "extension_id": "com.lifelog.calendar",
        "name": "Google Calendar",
        "config": {},
        "secrets": {},
    })
    assert response.status_code == 201, response.text
    assert response.json()["schedule_cron"] == "*/15 * * * *"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_subject_only_grant_needs_no_life_area_and_does_not_leak_self(
    session: AsyncSession,
) -> None:
    owner = await _owner(session, "ah-grant-owner")
    client = await subj.create_subject(
        session, owner_user_id=owner.id, display_name="Client A",
        kind="client", consent_basis="contract")
    # Owner content exists; the client partition is still empty. This
    # is exactly when an unfiltered explicit grant would leak.
    cap = Capture(user_id=owner.id, kind="note", status="ready",
                  captured_at=_now(), text_content="selftoken dentist")
    session.add(cap)
    await session.commit()
    await upsert_search_document(
        session, source_type="capture", source_id=cap.id, title="note",
        content=cap.text_content, occurred_at=cap.captured_at,
        metadata={"owner_user_id": str(owner.id)})
    await session.commit()

    grant, _ = await issue_grant(
        session, owner_user_id=owner.id, name="client-app",
        capabilities=["read"], subject_ids=[client.id])
    assert grant.area_ids == [] and not grant.scope_all_areas
    areas, err = await resolve_grant_areas(session, grant, None)
    assert err is None and areas is None

    body, code = await handle_mcp_rpc(session, grant, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "lifelog_search",
                   "arguments": {"query": "selftoken"}},
    })
    assert code == 200 and body is not None
    result = body["result"]["structuredContent"]
    assert result["hits"] == []

    body, code = await handle_mcp_rpc(session, grant, {
        "jsonrpc": "2.0", "id": 2, "method": "resources/read",
        "params": {"uri": "lifelog://life-md"},
    })
    assert code == 200 and body is not None
    assert "selftoken" not in json.dumps(body)
    assert body.get("error") is not None

    # No scope at all is still refused, in plain words.
    with pytest.raises(ValueError, match="Choose a scope"):
        await issue_grant(
            session, owner_user_id=owner.id, name="scopeless",
            capabilities=["read"])


def test_shift_timing_moves_one_rung() -> None:
    # Standard morning-of, too early -> evening of; too late -> evening before.
    assert shift_timing(None, "too_early", has_due_time=True) == {
        "lead_days": 0, "local_hour": 19, "local_minute": 0}
    assert shift_timing(None, "too_late", has_due_time=True) == {
        "lead_days": 1, "local_hour": 19, "local_minute": 0}
    # Date-only deadlines never land on hours-before rungs.
    rung = shift_timing(
        {"lead_days": 0, "local_hour": 19, "local_minute": 0},
        "too_early", has_due_time=False)
    assert rung == {"lead_days": 0, "local_hour": 19, "local_minute": 0}
    # With a due time, evening-of too-early -> 2 hours before.
    assert shift_timing(
        {"lead_days": 0, "local_hour": 19, "local_minute": 0},
        "too_early", has_due_time=True) == {"lead_minutes": 120}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reminder_feedback_moves_teaches_and_never_clears(
    async_client, session, mock_user,
) -> None:
    commitment = Commitment(
        owner_user_id=mock_user.id, title="Passport renewal",
        status="planned", due_at=_now() + timedelta(days=3),
        data={"deadline_timezone": "UTC", "user_confirmed": True})
    session.add(commitment)
    await session.commit()
    await session.refresh(commitment)

    response = await async_client.post(
        f"/api/v1/commitments/{commitment.id}/reminder-feedback",
        json={"label": "too_late"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["timing"] == {
        "lead_days": 1, "local_hour": 19, "local_minute": 0}
    assert body["scheduled_for"] is not None

    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == mock_user.id))).scalars().one()
    entries = profile.data["reminder_feedback"]
    assert entries[-1]["label"] == "too_late"
    assert entries[-1]["local_minutes"] == 19 * 60
    signals = await gather_signals(
        session, mock_user.id, timezone_name="UTC",
        profile_data=profile.data)
    feedback = [s for s in signals if s.kind == "feedback"]
    assert len(feedback) == 1 and feedback[0].weight == 1.5

    response = await async_client.post(
        f"/api/v1/commitments/{commitment.id}/reminder-feedback",
        json={"label": "never"})
    assert response.status_code == 200, response.text
    assert response.json()["cleared"] is True
    await session.refresh(commitment)
    assert commitment.data["reminder_disabled"] is True
    outstanding = list((await session.execute(select(Notification).where(
        Notification.commitment_id == commitment.id,
        Notification.status == "pending"))).scalars())
    assert outstanding == []
    # Never teaches nothing: still exactly one feedback signal.
    await session.refresh(profile)
    assert len(profile.data["reminder_feedback"]) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_chosen_preset_can_be_handed_back_to_learning(
    async_client, session, mock_user,
) -> None:
    response = await async_client.put(
        "/api/v1/commitments/reminder-default",
        json={"preset": "previous_evening", "timezone": "UTC"})
    assert response.status_code == 200, response.text
    assert response.json()["preset_chosen"] is True

    response = await async_client.put(
        "/api/v1/commitments/reminder-default",
        json={"preset": "learned", "timezone": "UTC"})
    assert response.status_code == 200, response.text
    assert response.json()["preset_chosen"] is False

    response = await async_client.get("/api/v1/commitments/reminder-default")
    assert response.status_code == 200
    assert response.json()["preset_chosen"] is False
    profile = (await session.execute(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == mock_user.id))).scalars().one()
    assert "deadline_reminder" not in profile.data


def test_classroom_joined_the_oauth_broker_read_only() -> None:
    from lifelog_sdk.oauth import provider_for_extension, validate_scopes
    from lifelog_sdk.connectors import ConnectorConfigError

    provider = provider_for_extension("com.lifelog.classroom")
    assert provider.key == "google_classroom"
    assert all(scope.endswith(".readonly")
               for scope in provider.allowed_scopes)
    with pytest.raises(ConnectorConfigError):
        validate_scopes(provider, [
            "https://www.googleapis.com/auth/classroom.coursework.me"])
