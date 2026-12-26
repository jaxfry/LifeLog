"""Cycle 4 impl V: any-life surface API + shape extraction from captures.

Synthetic only. Covers: grounded proposal-only extraction (4 shapes,
negation rejected, nothing invented), scan quarantine for other-actor
captures, accept re-extraction + idempotency + forged-key rejection, and
the owner surface aggregating personal day / shapes / loops / attribution
queue / subject-wall groundwork / voice-ratify status honestly.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.open_loops import OpenLoop
from app.models.planning import PlanningProfile
from app.services.shape_extraction import extract_shape_proposals


def _capture(user: User, text: str, **kw) -> Capture:
    return Capture(
        user_id=user.id, kind="note", text_content=text,
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        actor_kind=kw.pop("actor_kind", "owner"),
        subject_kind=kw.pop("subject_kind", "self"),
        **kw,
    )


@pytest.mark.unit
def test_extractor_four_shapes_grounded_and_nothing_invented():
    interval = extract_shape_proposals("Feed the baby every 3 hours overnight.")
    assert interval[0]["shape"]["type"] == "interval"
    assert interval[0]["shape"]["every_minutes"] == 180
    assert interval[0]["shape"]["last_done_at"] is None  # unknown stays unknown
    assert interval[0]["evidence"] in "Feed the baby every 3 hours overnight."

    threshold = extract_shape_proposals(
        "Refill when the supply drops below 7 days.")
    assert threshold[0]["shape"]["comparator"] == "lte"
    assert threshold[0]["shape"]["current_value"] is None

    owed = extract_shape_proposals(
        "Acme Studio owes me CAD 1,200 by 2026-02-01.")
    assert owed[0]["shape"]["counterparty"] == "Acme Studio"
    assert owed[0]["shape"]["amount"] == 1200.0
    assert owed[0]["shape"]["state"] == "sent"  # sent != paid

    window = extract_shape_proposals(
        "Book the cabin sometime between 2026-01-03 and 2026-01-10.")
    assert window[0]["shape"]["type"] == "window"

    assert extract_shape_proposals("Not every 3 hours, that was the old plan.") == []
    assert extract_shape_proposals("A nice walk today.") == []
    assert extract_shape_proposals(None) == []
    for proposals in (interval, threshold, owed, window):
        assert proposals[0]["confidence"] <= 0.86  # extraction never ratifies


@pytest.mark.asyncio
async def test_scan_is_proposal_only_and_quarantines_other_actor(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    mine = _capture(mock_user, "Water the plants every 2 days.")
    theirs = _capture(mock_user, "Feed the cat every 4 hours.",
                      actor_kind="other", actor_label="Partner",
                      subject_kind="other", subject_label="Cat")
    session.add_all([mine, theirs])
    await session.commit()

    response = await async_client.post("/api/v1/anylife/shape-proposals/scan",
                                       json={})
    assert response.status_code == 200
    body = response.json()
    assert body["created"] == 0
    assert [p["capture_id"] for p in body["proposals"]] == [str(mine.id)]
    assert body["proposals"][0]["shape"]["every_minutes"] == 2880
    # Scanning created no commitment.
    assert (await session.execute(select(Commitment))).scalars().all() == []


@pytest.mark.asyncio
async def test_accept_ratifies_idempotently_and_rejects_forged_key(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    capture = _capture(mock_user, "Acme Studio owes me CAD 1,200 by 2026-02-01.")
    session.add(capture)
    await session.commit()
    scan = (await async_client.post(
        "/api/v1/anylife/shape-proposals/scan", json={})).json()
    proposal = scan["proposals"][0]

    forged = await async_client.post(
        "/api/v1/anylife/shape-proposals/accept",
        json={"capture_id": str(capture.id), "proposal_key": "f" * 32})
    assert forged.status_code == 409

    accepted = await async_client.post(
        "/api/v1/anylife/shape-proposals/accept",
        json={"capture_id": str(capture.id),
              "proposal_key": proposal["proposal_key"]})
    assert accepted.status_code == 200
    assert accepted.json()["created"] is True
    assert accepted.json()["shape"]["type"] == "owed_to_me"

    again = await async_client.post(
        "/api/v1/anylife/shape-proposals/accept",
        json={"capture_id": str(capture.id),
              "proposal_key": proposal["proposal_key"]})
    assert again.json()["created"] is False
    assert again.json()["commitment_id"] == accepted.json()["commitment_id"]

    # Accepted proposals disappear from later scans.
    rescan = (await async_client.post(
        "/api/v1/anylife/shape-proposals/scan", json={})).json()
    assert rescan["proposals"] == []


@pytest.mark.asyncio
async def test_surface_aggregates_honestly(
    async_client: AsyncClient, session: AsyncSession, mock_user: User,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    session.add(PlanningProfile(
        owner_user_id=mock_user.id, timezone="America/Vancouver",
        data={"personal_day_proposal": {
            "boundary_time": "17:00", "sleep_start": "08:00",
            "sleep_end": "16:00", "confidence": 0.74,
            "evidence": "wake times cluster near 17:00"}},
    ))
    session.add(Commitment(
        owner_user_id=mock_user.id, title="Feed the baby", status="planned",
        data={"shape": {"type": "interval", "every_minutes": 180,
                        "tolerance_minutes": 30, "last_done_at": None,
                        "inferred": True},
              "subject": {"kind": "other", "label": "Baby"}},
    ))
    session.add(OpenLoop(
        owner_user_id=mock_user.id, kind="owe_deliverable", state="proposed",
        origin="extraction", title="Send the contract",
        counterparty_key="acme", counterparty_label="Acme",
        dedupe_key=uuid.uuid4().hex, evidence=[{"quote": "I'll send it"}],
        confidence=0.7, opened_at=now - timedelta(days=2),
        why_now="promised Thursday",
    ))
    session.add(_capture(
        mock_user, "Partner logged a feed.", actor_kind="other",
        actor_label="Partner", subject_kind="other", subject_label="Baby",
        attribution_source="inferred", attribution_confidence=0.5))
    session.add(ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace clock", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read", "ratify"],
        scope_all_areas=True, area_ids=[], is_active=True))
    session.add(ClientAccessGrant(
        owner_user_id=mock_user.id, name="Old clock", token_prefix="llg_y",
        token_hash=uuid.uuid4().hex, capabilities=["read", "ratify"],
        scope_all_areas=True, area_ids=[], is_active=False,
        revoked_at=now))
    session.add(ReviewItem(
        user_id=mock_user.id, kind="commitment_acceptance",
        source_type="test", source_id=uuid.uuid4(), title="Accept?",
        status="pending"))
    await session.commit()

    response = await async_client.get("/api/v1/anylife/surface")
    assert response.status_code == 200
    assert "no-store" in response.headers.get("cache-control", "")
    body = response.json()

    assert body["personal_day"]["proposal"]["boundary_time"] == "17:00"
    assert body["personal_day"]["proposal_applied"] is False
    assert body["personal_day"]["anchor"] is None

    shaped = body["commitments"]["shaped"]
    assert len(shaped) == 1
    assert shaped[0]["shape_state"]["state"] == "unknown"
    assert shaped[0]["subject"] == {"kind": "other", "label": "Baby"}

    assert body["open_loops"][0]["state"] == "proposed"
    assert body["open_loops"][0]["why_now"] == "promised Thursday"

    queue = body["attribution_queue"]
    assert len(queue) == 1 and queue[0]["actor_label"] == "Partner"

    walls = body["subject_walls"]
    # Megaloop Y built the walls; the surface reports them as enforced,
    # with only untagged derived types + subject UI still not built.
    assert walls["state"] == "enforced"
    assert any("consent" in item for item in walls["enforced_today"])
    assert not any("claims" in item for item in walls["not_built"])  # AY tagged
    assert walls["partitions"] == []
    baby = next(s for s in walls["subjects"] if s["label"] == "Baby")
    assert baby["wall"] == "label"
    assert baby["quarantined_captures"] == 1
    assert baby["commitments"] == 1

    voice = body["voice_ratify"]
    assert voice["any_active_ratify_grant"] is True
    assert {g["name"]: g["active"] for g in voice["ratify_grants"]} == {
        "Solace clock": True, "Old clock": False}
    assert voice["pending_voice_ratifiable"] == 1
    assert voice["max_questions_per_day"] == 1
