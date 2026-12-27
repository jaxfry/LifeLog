"""CQ quarantine repair: inspect -> propose -> ratify -> replay.

Synthetic/local only. Covers the owed BU/CC surface: redacted-shape
inspection, local deterministic mapping proposal (no model call, no
egress), owner-ratified fingerprint-gated adapter, exactly-once
replay (including crash-after-landing retry), banking local-only,
legacy unreplayable entries, drift alarm status/ack, owner wall,
and the checkpoints endpoint never leaking boundary vault state.
"""

import uuid
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.auth import User
from app.models.ingest import Event, RawLog
from app.models.ownership import AgentAuditEvent
from app.models.sources import SourceCheckpoint, SourceConnection
from app.services.connector_boundary_wiring import (
    ingest_raw_for_connection,
    load_boundary_state,
    persist_boundary_state,
)

NOW = datetime(2027, 1, 10, 12, 0)


def _spotify_drift(name: str, track_id: str, played: str) -> dict:
    return {"data": {"playedAt": played,
                     "item": {"name": name, "artists": ["M83"],
                              "id": track_id}}}


async def _connection(session, user, extension_id, config=None):
    conn = SourceConnection(
        user_id=user.id, extension_id=extension_id, name="Src",
        config=config or {"raw_boundary": True, "boundary_ctx": {}},
        status="active", is_active=True)
    session.add(conn)
    await session.commit()
    return conn


async def _events(session, user):
    return list((await session.execute(select(Event).where(
        Event.owner_user_id == user.id))).scalars())


@pytest.mark.asyncio
async def test_spotify_drift_repair_end_to_end(async_client, session, mock_user):
    conn = await _connection(session, mock_user, "com.lifelog.spotify")
    records = [
        _spotify_drift("Midnight City", "trk1", "2027-01-05T18:02:11Z"),
        _spotify_drift("Wait", "trk2", "2027-01-05T18:06:11Z"),
        _spotify_drift("Outro", "trk3", "2027-01-05T18:10:11Z"),
    ]
    seeded = await ingest_raw_for_connection(session, conn, records, now=NOW)
    await session.commit()
    assert seeded["quarantined"] == 3 and seeded["events"] == []

    base = f"/api/v1/sources/{conn.id}/raw-boundary/quarantine"
    inspect = await async_client.get(base)
    assert inspect.status_code == 200, inspect.text
    payload = inspect.json()
    assert payload["egress"]["model_call"] is False
    assert payload["egress"]["values_leave_device"] is False
    assert payload["drift"]["pending"] == 3
    assert len(payload["groups"]) == 1
    group = payload["groups"][0]
    assert group["count"] == 3 and group["replayable_count"] == 3
    assert group["suggested_kind"] == "play"
    assert "data.item.name" in group["shape_paths"]
    # Vault records never surface.
    assert '"raw"' not in inspect.text

    proposed = await async_client.post(f"{base}/propose", json={
        "shape_fingerprint": group["shape_fingerprint"], "kind": "play"})
    assert proposed.status_code == 200, proposed.text
    proposal = proposed.json()
    assert proposal["model_call"] is False and proposal["egress"] is False
    assert proposal["field_map"]["track_name"] == "data.item.name"
    assert proposal["holdout"] == {
        "records": 3, "passed": 3, "pass": True, "failures": []}
    # Proposing again is idempotent, not a stack of copies.
    again = await async_client.post(f"{base}/propose", json={
        "shape_fingerprint": group["shape_fingerprint"], "kind": "play"})
    assert again.json()["id"] == proposal["id"]

    unconfirmed = await async_client.post(
        f"{base}/proposals/{proposal['id']}/ratify", json={"confirm": False})
    assert unconfirmed.status_code == 400
    ratified = await async_client.post(
        f"{base}/proposals/{proposal['id']}/ratify", json={"confirm": True})
    assert ratified.status_code == 200, ratified.text
    assert ratified.json()["adapter"]["validated_on"] == 3

    replayed = await async_client.post(f"{base}/replay", json={
        "shape_fingerprint": group["shape_fingerprint"]})
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["replayed"] == 3
    assert replayed.json()["events_landed"] == 3
    assert replayed.json()["drift"]["pending"] == 0
    events = await _events(session, mock_user)
    assert sorted(e.data["track_name"] for e in events) == [
        "Midnight City", "Outro", "Wait"]

    # Replay again: nothing pending, no second landing.
    second = await async_client.post(f"{base}/replay", json={})
    assert second.json()["replayed"] == 0
    assert len(await _events(session, mock_user)) == 3

    # Future records with the ratified shape repair automatically;
    # a different drift shape still quarantines (fingerprint gate).
    future = await ingest_raw_for_connection(session, conn, [
        _spotify_drift("New Song", "trk9", "2027-01-11T09:00:00Z"),
        {"ts": 1767630000000, "song": "Blue in Green", "artist": "Miles"},
    ], now=NOW)
    await session.commit()
    assert len(future["events"]) == 1 and future["quarantined"] == 1


@pytest.mark.asyncio
async def test_banking_repair_is_local_only(async_client, session, mock_user):
    conn = await _connection(
        session, mock_user, "com.lifelog.banking",
        config={"raw_boundary": True, "boundary_ctx": {
            "source_timezone": "America/Vancouver",
            "banking_date_format": "%Y-%m-%d", "currency": "CAD"}})
    records = [
        {"posted": "2027-01-09", "payee": "RENT SHARE CANARY",
         "debit": "450.00", "currency": "CAD",
         "pan": "4111111111111111", "txn_id": "b8"},
        {"posted": "2027-01-10", "payee": "GROCERY CANARY",
         "debit": "82.10", "currency": "CAD",
         "pan": "4111111111111111", "txn_id": "b9"},
    ]
    seeded = await ingest_raw_for_connection(session, conn, records, now=NOW)
    await session.commit()
    assert seeded["quarantined"] == 2
    # Vault is scrubbed at rest: no full PAN in persisted state.
    _row, state = await load_boundary_state(session, conn.id)
    assert "4111111111111111" not in repr(state)

    base = f"/api/v1/sources/{conn.id}/raw-boundary/quarantine"
    inspect = await async_client.get(base)
    assert inspect.status_code == 200, inspect.text
    for canary in ("CANARY", "450.00", "4111111111111111", "4111"):
        assert canary not in inspect.text
    group = inspect.json()["groups"][0]
    assert group["sample"]["headers_only"] is True
    assert inspect.json()["egress"]["banking_local_only"] is True

    # Wrong kind fails holdout/ratification; no adapter is installed.
    wrong = await async_client.post(f"{base}/propose", json={
        "shape_fingerprint": group["shape_fingerprint"], "kind": "balance"})
    assert wrong.status_code == 200, wrong.text
    assert wrong.json()["holdout"]["pass"] is False
    refused = await async_client.post(
        f"{base}/proposals/{wrong.json()['id']}/ratify",
        json={"confirm": True})
    assert refused.status_code == 422
    assert "CANARY" not in refused.text

    proposed = await async_client.post(f"{base}/propose", json={
        "shape_fingerprint": group["shape_fingerprint"], "kind": "txn"})
    proposal = proposed.json()
    assert proposal["field_map"]["amount_minor"] == "debit"
    assert proposal["transforms"]["amount_minor"] == "debit_to_signed_minor"
    assert proposal["holdout"]["pass"] is True
    ratified = await async_client.post(
        f"{base}/proposals/{proposal['id']}/ratify", json={"confirm": True})
    assert ratified.status_code == 200, ratified.text

    replayed = await async_client.post(f"{base}/replay", json={})
    assert replayed.json()["replayed"] == 2
    events = await _events(session, mock_user)
    assert sorted(e.data["amount_minor"] for e in events) == [-45000, -8210]
    assert "4111111111111111" not in repr([e.data for e in events])
    # Resolved vault copies are cleared; audit detail is content-free.
    session.expunge_all()  # API sessions committed newer state
    _row, state = await load_boundary_state(session, conn.id)
    assert all(e["raw"] is None for e in state["quarantine"])
    assert "CANARY" not in repr(state)
    audits = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == mock_user.id))).scalars())
    assert "CANARY" not in repr([a.detail for a in audits])
    assert any(a.action == "connector_quarantine_replayed" for a in audits)


@pytest.mark.asyncio
async def test_replay_crash_after_landing_is_exactly_once(
        async_client, session, mock_user):
    conn = await _connection(session, mock_user, "com.lifelog.spotify")
    record = _spotify_drift("Midnight City", "trk1", "2027-01-05T18:02:11Z")
    await ingest_raw_for_connection(session, conn, [record], now=NOW)
    await session.commit()
    base = f"/api/v1/sources/{conn.id}/raw-boundary/quarantine"
    group = (await async_client.get(base)).json()["groups"][0]
    proposal = (await async_client.post(f"{base}/propose", json={
        "shape_fingerprint": group["shape_fingerprint"],
        "kind": "play"})).json()
    await async_client.post(
        f"{base}/proposals/{proposal['id']}/ratify", json={"confirm": True})
    first = await async_client.post(f"{base}/replay", json={})
    assert first.json()["events_landed"] == 1
    assert len(await _events(session, mock_user)) == 1

    # Simulate a crash after the event landed but before disposition
    # state persisted: entry pending again, vault restored, seen-key
    # gone. The retry must land nothing twice.
    _row, state = await load_boundary_state(session, conn.id)
    entry = state["quarantine"][0]
    entry["status"] = "pending"
    entry["raw"] = record
    state["seen_keys"] = []
    await persist_boundary_state(session, conn, state, None, now=NOW)
    await session.commit()

    retry = await async_client.post(f"{base}/replay", json={})
    assert retry.status_code == 200, retry.text
    assert retry.json()["events_landed"] == 0
    assert len(await _events(session, mock_user)) == 1
    raw_logs = list((await session.execute(select(RawLog).where(
        RawLog.source_connection_id == conn.id))).scalars())
    assert len(raw_logs) == 1


@pytest.mark.asyncio
async def test_legacy_unreplayable_drift_ack_dismiss_and_owner_wall(
        async_client, session, mock_user):
    conn = await _connection(session, mock_user, "com.lifelog.spotify")
    fingerprint = "played_at,track"
    session.add(SourceCheckpoint(
        connection_id=conn.id, stream="connector_boundary", value={
            "seen_keys": [], "baseline_rate": 0.0,
            "totals": {"received": 5, "events": 0, "duplicates": 0,
                       "quarantined": 5},
            "alarms": [{
                "source": "spotify", "total": 5, "quarantined": 5,
                "quarantine_rate": 1.0, "baseline_rate": 0.0,
                "reason_codes": {"missing_essential": 5},
                "message": "spotify quarantine rate 100% (5/5)",
                "at": NOW.isoformat()}],
            "quarantine": [{
                "source": "spotify", "index": 0,
                "code": "missing_essential",
                "reasons": ["play has no played_at"],
                "shape_fingerprint": fingerprint,
                "sample": {"played_at": "2027-01-05T18:02:11Z",
                           "track": None},
                "at": NOW.isoformat()}],
        }))
    session.add(SourceCheckpoint(
        connection_id=conn.id, stream="default", value={"cursor": "x"}))
    await session.commit()

    base = f"/api/v1/sources/{conn.id}/raw-boundary/quarantine"
    payload = (await async_client.get(base)).json()
    assert payload["drift"]["status"] == "drift_alarm_open"
    assert payload["drift"]["unacknowledged_alarm"] is True
    group = payload["groups"][0]
    assert group["replayable_count"] == 0
    assert group["unreplayable_count"] == 1

    propose = await async_client.post(f"{base}/propose", json={
        "shape_fingerprint": fingerprint, "kind": "play"})
    assert propose.status_code == 409
    replay = await async_client.post(f"{base}/replay", json={})
    assert replay.json()["skipped_unreplayable"] == 1
    assert replay.json()["replayed"] == 0

    ack = await async_client.post(f"{base}/drift/ack", json={})
    assert ack.json()["drift"]["unacknowledged_alarm"] is False
    dismissed = await async_client.post(f"{base}/dismiss", json={
        "shape_fingerprint": fingerprint})
    assert dismissed.json()["dismissed"] == 1
    assert dismissed.json()["drift"]["pending"] == 0

    # Checkpoints API never exposes boundary/vault state.
    checkpoints = await async_client.get(f"/api/v1/sources/{conn.id}/checkpoints")
    assert checkpoints.status_code == 200
    assert [c["stream"] for c in checkpoints.json()] == ["default"]

    # Another owner's connection is invisible.
    other = User(username=f"cq-{uuid.uuid4().hex[:8]}",
                 hashed_password="x")
    session.add(other)
    await session.commit()
    other_conn = await _connection(session, other, "com.lifelog.spotify")
    denied = await async_client.get(
        f"/api/v1/sources/{other_conn.id}/raw-boundary/quarantine")
    assert denied.status_code == 404
    denied_replay = await async_client.post(
        f"/api/v1/sources/{other_conn.id}/raw-boundary/quarantine/replay",
        json={})
    assert denied_replay.status_code == 404
