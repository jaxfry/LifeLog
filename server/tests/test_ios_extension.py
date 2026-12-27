import pytest

from app.loader.runner import run_normalization


def test_ios_signal_normalizer_preserves_observation_and_identity():
    events = run_normalization(
        "com.lifelog.ios",
        {
            "id": "5312A722-730F-42F6-8F47-6A2DF4F5F39C",
            "type": "visit",
            "start_time": "2026-08-13T09:12:00Z",
            "end_time": "2026-08-13T10:04:00Z",
            "data": {
                "latitude": "49.2827",
                "longitude": "-123.1207",
                "source": "core_location_visit",
            },
        },
    )

    assert events == [
        {
            "type": "visit",
            "data": {
                "latitude": "49.2827",
                "longitude": "-123.1207",
                "source": "core_location_visit",
                "external_id": "5312A722-730F-42F6-8F47-6A2DF4F5F39C",
                "start_time": "2026-08-13T09:12:00Z",
                "end_time": "2026-08-13T10:04:00Z",
                "observation_kind": "direct",
            },
        }
    ]


def test_ios_signal_normalizer_drops_unknown_signal_types():
    assert run_normalization("com.lifelog.ios", {"type": "raw_keystrokes", "data": {}}) == []


def test_ios_signal_normalizer_accepts_batched_device_observations():
    events = run_normalization(
        "com.lifelog.ios",
        {
            "format": "lifelog.ios.signal-batch.v1",
            "events": [
                {
                    "id": "battery-1",
                    "type": "battery",
                    "start_time": "2026-08-21T17:00:00Z",
                    "data": {"level": "0.74", "source": "ios_device"},
                },
                {"id": "unsafe-1", "type": "raw_keystrokes", "data": {}},
            ],
        },
    )

    assert len(events) == 1
    assert events[0]["type"] == "battery"
    assert events[0]["data"]["external_id"] == "battery-1"


def test_ios_signal_normalizer_preserves_payload_external_id():
    events = run_normalization(
        "com.lifelog.ios",
        {
            "id": "obs-uuid-1",
            "type": "reminder",
            "start_time": "2026-09-01T10:00:00Z",
            "data": {
                "external_id": "ek-reminder-42",
                "title": "Submit lab report",
                "calendar": "School",
                "due": "2026-09-05T17:00:00Z",
            },
        },
    )
    assert len(events) == 1
    assert events[0]["data"]["external_id"] == "ek-reminder-42"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_ios_ingest_produces_entities_relations_measurements_and_commitments(
    async_client,
    session,
    mock_user,
    mock_device_auth,
):
    import json
    from datetime import datetime
    from pathlib import Path
    from uuid import UUID

    from sqlmodel import select

    from app.models.config import Extension
    from app.models.context import ReviewItem
    from app.models.files import Commitment
    from app.models.kernel import Entity, Measurement, Relation
    from app.workers.process import process_log

    session.add(mock_user)
    mock_device_auth.user_id = mock_user.id
    session.add(mock_device_auth)

    manifest_data = json.loads(
        (Path(__file__).parents[1] / "extensions/com.lifelog.ios/manifest.json").read_text()
    )
    session.add(
        Extension(
            id="com.lifelog.ios",
            version=manifest_data["version"],
            api_version=manifest_data["api_version"],
            config=manifest_data,
            is_active=True,
        )
    )
    await session.commit()

    payloads = [
        {
            "id": "cal-obs-1",
            "type": "calendar",
            "start_time": "2026-09-10T09:00:00Z",
            "end_time": "2026-09-10T10:00:00Z",
            "data": {
                "external_id": "ek-cal-1",
                "title": "Chemistry Lab",
                "location": "Science Hall 102",
                "calendar": "University",
            },
        },
        {
            "id": "rem-obs-1",
            "type": "reminder",
            "start_time": "2026-09-08T08:00:00Z",
            "data": {
                "external_id": "ek-rem-1",
                "title": "Buy lab goggles",
                "calendar": "School",
                "completed": "false",
                "priority": "1",
                "due": "2026-09-09T18:00:00Z",
            },
        },
        {
            "id": "health-obs-1",
            "type": "health",
            "start_time": "2026-09-08T07:30:00Z",
            "end_time": "2026-09-08T07:31:00Z",
            "data": {
                "healthkit_uuid": "hk-1",
                "sample_type": "HKQuantityTypeIdentifierHeartRate",
                "value": "72.5",
                "unit": "count/min",
                "source": "Apple Watch",
            },
        },
        {
            "id": "steps-obs-1",
            "type": "steps",
            "start_time": "2026-09-08T08:00:00Z",
            "end_time": "2026-09-08T09:00:00Z",
            "data": {
                "steps": "4250",
                "distance_m": "3120.5",
                "floors_ascended": "4",
                "source": "core_motion_pedometer",
            },
        },
        {
            "id": "visit-obs-1",
            "type": "visit",
            "start_time": "2026-09-08T11:00:00Z",
            "end_time": "2026-09-08T12:00:00Z",
            "data": {
                "latitude": "49.2827",
                "longitude": "-123.1207",
                "horizontal_accuracy_m": "15",
                "source": "core_location_visit",
            },
        },
        {
            "id": "contact-obs-1",
            "type": "contact",
            "start_time": "2026-09-08T12:00:00Z",
            "data": {
                "external_id": "cn-1",
                "name": "Dr. Rivera",
                "email": "rivera@university.edu",
                "organization": "Chemistry Dept",
            },
        },
    ]

    for payload in payloads:
        resp = await async_client.post(
            "/api/v1/ingest",
            json={"extension_id": "com.lifelog.ios", "payload": payload},
        )
        assert resp.status_code == 201
        await process_log(session, UUID(resp.json()["id"]))

    entities = (
        await session.execute(select(Entity).where(Entity.owner_user_id == mock_user.id))
    ).scalars().all()
    entity_names = {e.name for e in entities}
    assert {
        "Chemistry Lab",
        "Science Hall 102",
        "Buy lab goggles",
        "HKQuantityTypeIdentifierHeartRate",
        "core_motion_pedometer",
        "core_location_visit",
        "Dr. Rivera",
    } <= entity_names

    relations = (await session.execute(select(Relation))).scalars().all()
    assert any(r.predicate == "located_at" for r in relations)
    assert any(r.predicate == "concerns" for r in relations)

    measurements = (await session.execute(select(Measurement))).scalars().all()
    metrics = {m.metric: m.value for m in measurements}
    assert metrics["health_sample"] == 72.5
    assert metrics["steps"] == 4250.0
    assert metrics["distance_m"] == 3120.5
    assert metrics["floors_ascended"] == 4.0

    commitments = (
        await session.execute(
            select(Commitment).where(Commitment.owner_user_id == mock_user.id)
        )
    ).scalars().all()
    by_title = {c.title: c for c in commitments}
    assert "Chemistry Lab" in by_title
    assert "Buy lab goggles" in by_title
    assert by_title["Buy lab goggles"].due_at == datetime(2026, 9, 9, 18, 0)

    # Updating the reminder due date supersedes the prior commitment and surfaces an Inbox review item
    updated_resp = await async_client.post(
        "/api/v1/ingest",
        json={
            "extension_id": "com.lifelog.ios",
            "payload": {
                "id": "rem-obs-2",
                "type": "reminder",
                "start_time": "2026-09-08T09:00:00Z",
                "data": {
                    "external_id": "ek-rem-1",
                    "title": "Buy lab goggles",
                    "calendar": "School",
                    "due": "2026-09-11T18:00:00Z",
                },
            },
        },
    )
    assert updated_resp.status_code == 201
    await process_log(session, UUID(updated_resp.json()["id"]))

    old_rem = by_title["Buy lab goggles"]
    await session.refresh(old_rem)
    assert old_rem.status == "cancelled"
    assert old_rem.superseded_by is not None
    new_rem = await session.get(Commitment, old_rem.superseded_by)
    assert new_rem is not None
    assert new_rem.due_at == datetime(2026, 9, 11, 18, 0)

    reviews = (
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == mock_user.id,
                ReviewItem.kind == "commitment_revision",
            )
        )
    ).scalars().all()
    assert len(reviews) == 1

