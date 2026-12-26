"""Cycle-2 lane D: brief/search/chat performance + clock-skew flagging.

Pins: compact brief must not pay for full-only sections, bulk visibility
verdicts must match the per-target ones they replaced, and future
captured_at / skewed ingest client_timestamp are flagged, not dropped
(c2-sync leftover). Synthetic data only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import MemoryPolicy
from app.models.intelligence import MemoryDependency
from tests.conftest import test_engine

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def test_future_captured_at_flagged_not_rejected(async_client, mock_user: User):
    future = datetime.now(UTC) + timedelta(hours=2)
    response = await async_client.post("/api/v1/captures/notes", json={
        "text": "Physics task due Friday", "captured_at": future.isoformat(),
        "context_hints": {"clock_skew": {"seconds": 1}},  # client forgery ignored
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["clock_skew"] is True
    assert abs(body["clock_skew_seconds"] - 7200) < 120
    stamped = body["capture"]["context_hints"]["clock_skew"]
    assert abs(stamped["seconds"] - 7200) < 120

    past = datetime.now(UTC) - timedelta(hours=2)  # offline backfill: not skew
    response = await async_client.post("/api/v1/captures/notes", json={
        "text": "Ordinary note from earlier", "captured_at": past.isoformat(),
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["clock_skew"] is False
    assert body["clock_skew_seconds"] is None
    assert "clock_skew" not in body["capture"]["context_hints"]


async def test_ingest_client_timestamp_skew_flagged(async_client, mock_device_auth):
    for offset, expected in [(timedelta(hours=-2), -7200), (timedelta(hours=2), 7200)]:
        stamp = datetime.now(UTC) + offset
        response = await async_client.post("/api/v1/ingest", json={
            "extension_id": "test-ext", "payload": {"skew": str(offset)},
            "client_timestamp": stamp.isoformat(),
        }, headers={"X-API-Key": "dummy-key"})
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["clock_skew"] is True
        assert abs(body["clock_skew_seconds"] - expected) < 120

    response = await async_client.post("/api/v1/ingest", json={
        "extension_id": "test-ext", "payload": {"skew": "none"},
        "client_timestamp": datetime.now(UTC).isoformat(),
    }, headers={"X-API-Key": "dummy-key"})
    assert response.status_code == 201, response.text
    assert response.json()["clock_skew"] is False


async def test_visible_and_blocked_matches_separate_calls(
    session: AsyncSession, mock_user: User,
):
    from app.services.context import (
        blocked_targets,
        visible_and_blocked_targets,
        visible_targets,
    )

    now = _now()
    plain = Capture(user_id=mock_user.id, kind="note", captured_at=now, status="ready")
    private = Capture(user_id=mock_user.id, kind="note", captured_at=now, status="ready")
    excluded = Capture(user_id=mock_user.id, kind="note", captured_at=now, status="ready",
                       privacy={"excluded": True})
    session.add_all([plain, private, excluded])
    await session.flush()
    session.add(MemoryPolicy(user_id=mock_user.id, target_type="capture",
                             target_id=private.id, visibility="private"))
    # A claim deriving from the private capture inherits the block.
    claim_id = uuid.uuid4()
    session.add(MemoryDependency(owner_user_id=mock_user.id, source_type="capture",
                                 source_id=private.id, target_type="memory_claim",
                                 target_id=claim_id))
    await session.commit()
    targets = [("capture", plain.id), ("capture", private.id),
               ("capture", excluded.id), ("memory_claim", claim_id)]

    visible, blocked = await visible_and_blocked_targets(
        session, user_id=mock_user.id, targets=targets, area_ids=None)
    assert visible == await visible_targets(
        session, user_id=mock_user.id, targets=targets, area_ids=None)
    assert blocked == await blocked_targets(
        session, user_id=mock_user.id, targets=targets, area_ids=None)
    assert visible == {("capture", plain.id)}
    assert ("memory_claim", claim_id) in blocked


async def test_compact_brief_skips_full_only_sections(
    session: AsyncSession, async_client, mock_user: User,
):
    now = _now()
    for i in range(30):
        session.add(Capture(user_id=mock_user.id, kind="note", status="ready",
                            captured_at=now - timedelta(days=i % 7),
                            text_content=f"Physics note {i}"))
        session.add(MemoryClaim(
            owner_user_id=mock_user.id, kind="attribute", predicate="observed",
            extractor="test", extraction_version=1, ontology_version="1",
            derivation_key=f"perf-{i}", learned_at=now - timedelta(days=i % 7),
            valid_from=now - timedelta(days=i % 7),
            data={"statement": f"Observation {i}",
                  "subject": {"name": f"Subject {i}", "context": "school"},
                  "observed_at": (now - timedelta(days=i % 7)).isoformat()},
        ))
    await session.commit()
    issued = await async_client.post("/api/v1/clients/grants", json={
        "name": "Solace", "scope_all_areas": True, "capabilities": ["read"]})
    assert issued.status_code == 201, issued.text
    token = issued.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    counts = {}
    for mode in ("compact", "full"):
        counter = {"n": 0}

        def count(conn, cursor, statement, params, context, executemany, counter=counter):
            counter["n"] += 1

        event.listen(test_engine.sync_engine, "before_cursor_execute", count)
        try:
            response = await async_client.get(
                f"/api/v1/clients/brief?moment=wake&mode={mode}&max_chars=16000",
                headers=headers)
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", count)
        assert response.status_code == 200, response.text
        counts[mode] = counter["n"]
        if mode == "compact":
            assert response.json()["mode"] == "compact"
            assert "active_threads" not in response.json()
    # Threads/questions/recent/activity/user-context are full-only work.
    assert counts["compact"] < counts["full"], counts


async def test_list_threads_hides_private_claims(session: AsyncSession, mock_user: User):
    from app.services.experience import list_threads

    now = _now()
    claims = []
    for i in range(3):
        claim = MemoryClaim(
            owner_user_id=mock_user.id, kind="attribute", predicate="observed",
            extractor="test", extraction_version=1, ontology_version="1",
            derivation_key=f"thread-{i}", learned_at=now, valid_from=now,
            data={"statement": f"Visible observation {i}",
                  "subject": {"name": f"Subject {i}", "context": "school"},
                  "observed_at": now.isoformat()},
        )
        claims.append(claim)
        session.add(claim)
    await session.flush()
    session.add(MemoryPolicy(user_id=mock_user.id, target_type="memory_claim",
                             target_id=claims[0].id, visibility="private"))
    await session.commit()

    result = await list_threads(session, owner=mock_user.id, area=None, highlights=True)
    titles = [item["title"] for item in result["items"]]
    assert "Subject 0" not in titles
    assert len(result["items"]) == 2
