import json
from pathlib import Path

import httpx
import pytest

from app.loader.contracts import ExtensionManifest
from app.loader.runner import _load_extension_module, run_normalization
from lifelog_sdk import AcademicWorkObservation, PollContext
from lifelog_sdk.testing import assert_no_secret_echo


@pytest.mark.unit
def test_canvas_manifest_is_narrow_source_adapter():
    manifest = ExtensionManifest.model_validate(
        json.loads(
            (Path(__file__).parents[1] / "extensions/com.lifelog.canvas/manifest.json").read_text()
        )
    )
    assert manifest.capabilities == ["collector", "normalizer"]
    assert manifest.commitment_mappings == []
    assert manifest.life_areas[0].slug == "school"


@pytest.mark.unit
def test_canvas_normalizer_emits_registered_school_contract():
    payload = AcademicWorkObservation(
        external_key="assignment:42",
        external_revision="revision-2",
        data={
            "course_external_key": "course:7",
            "title": "Limits worksheet",
            "due_at": "2026-09-12T22:00:00Z",
        },
        present_fields={"course_external_key", "title", "due_at"},
    ).model_dump(mode="json")
    events = run_normalization("com.lifelog.canvas", payload)
    assert events == [{"type": "school.work.observed.v1", "data": payload}]


@pytest.mark.unit
def test_canvas_normalizer_rejects_unregistered_contract():
    with pytest.raises(ValueError, match="Unsupported School observation"):
        run_normalization(
            "com.lifelog.canvas",
            {
                "contract": "school.magic.observed.v1",
                "external_key": "magic:1",
                "data": {},
                "present_fields": [],
            },
        )


class _CanvasClient:
    responses: list[httpx.Response] = []
    requests: list[tuple[str, dict | None, dict]] = []

    def __init__(self, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, url, *, params, headers):
        self.requests.append((str(url), params, headers))
        return self.responses.pop(0)


def _response(status: int, payload, *, link: str | None = None) -> httpx.Response:
    headers = {"Link": f'<{link}>; rel="next"'} if link else {}
    return httpx.Response(
        status,
        json=payload,
        headers=headers,
        request=httpx.Request("GET", "https://canvas.example/api/v1/test"),
    )


def _canvas_context(checkpoint: dict | None = None) -> PollContext:
    return PollContext(
        connection_id="00000000-0000-0000-0000-000000000001",
        config={"base_url": "https://canvas.example"},
        secrets={"access_token": "top-secret-token"},
        checkpoint=checkpoint or {},
    )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_canvas_pagination_partial_fields_replay_and_secret_hygiene(monkeypatch):
    poller = _load_extension_module("com.lifelog.canvas", "poller.py")
    monkeypatch.setattr(poller.httpx, "AsyncClient", _CanvasClient)
    _CanvasClient.requests = []
    next_url = "https://canvas.example/api/v1/courses?page=2"
    _CanvasClient.responses = [_response(200, [{"id": 7, "name": "Calculus 12"}], link=next_url)]
    context = _canvas_context()
    first = await poller.poll(context.model_dump())
    assert first.has_more is True
    assert first.next_checkpoint["cursor_url"] == next_url
    assert first.records[0].payload["present_fields"] == ["display_name"]
    assert_no_secret_echo(first, context)
    assert _CanvasClient.requests[0][2]["Authorization"] == "Bearer top-secret-token"

    _CanvasClient.responses = [_response(200, [{"id": 8, "course_code": "ENG12"}])]
    second = await poller.poll(_canvas_context(first.next_checkpoint).model_dump())
    assert second.next_checkpoint == {
        "phase": "assignments",
        "course_ids": ["7", "8"],
        "course_index": 0,
    }

    assignment_checkpoint = {"phase": "assignments", "course_ids": ["7"], "course_index": 0}
    assignment_payload = [{"id": 42, "name": "Limits worksheet"}]
    _CanvasClient.responses = [_response(200, assignment_payload), _response(200, assignment_payload)]
    one = await poller.poll(_canvas_context(assignment_checkpoint).model_dump())
    two = await poller.poll(_canvas_context(assignment_checkpoint).model_dump())
    assert one.records[0].external_revision == two.records[0].external_revision
    observation = one.records[0].payload
    assert "due_at" not in observation["present_fields"]
    assert observation["deleted"] is False


@pytest.mark.asyncio
@pytest.mark.unit
async def test_canvas_material_result_deletion_and_error_contracts(monkeypatch):
    poller = _load_extension_module("com.lifelog.canvas", "poller.py")
    monkeypatch.setattr(poller.httpx, "AsyncClient", _CanvasClient)
    material_checkpoint = {"phase": "materials", "course_ids": ["7"], "course_index": 0}
    _CanvasClient.responses = [
        _response(200, [{"id": 9, "display_name": "Formula sheet", "url": "https://files.example/9"}])
    ]
    material = await poller.poll(_canvas_context(material_checkpoint).model_dump())
    assert material.records[0].payload["contract"] == "school.material.observed.v1"
    assert material.next_checkpoint["phase"] == "submissions"

    submission_checkpoint = {"phase": "submissions", "course_ids": ["7"], "course_index": 0}
    _CanvasClient.responses = [
        _response(
            200,
            [{"assignment_id": 42, "attempt": 1, "workflow_state": "graded", "score": 18, "points_possible": 20}],
        )
    ]
    graded = await poller.poll(_canvas_context(submission_checkpoint).model_dump())
    assert [item.payload["contract"] for item in graded.records] == [
        "school.submission.observed.v1",
        "school.result.observed.v1",
    ]
    assert graded.records[1].payload["data"]["percentage"] == 90
    assert graded.has_more is False

    deleted_assignment = {"phase": "assignments", "course_ids": ["7"], "course_index": 0}
    _CanvasClient.responses = [
        _response(200, [{"id": 42, "name": "Old worksheet", "workflow_state": "deleted"}])
    ]
    deleted = await poller.poll(_canvas_context(deleted_assignment).model_dump())
    assert deleted.records[0].payload["deleted"] is True

    _CanvasClient.responses = [
        _response(200, [], link="https://evil.example/steal-token")
    ]
    with pytest.raises(ValueError, match="cross-origin"):
        await poller.poll(_canvas_context().model_dump())

    _CanvasClient.responses = [_response(401, {"error": "expired"})]
    with pytest.raises(httpx.HTTPStatusError):
        await poller.poll(_canvas_context().model_dump())

    _CanvasClient.responses = [_response(429, {"error": "slow down"})]
    with pytest.raises(httpx.HTTPStatusError):
        await poller.poll(_canvas_context().model_dump())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_canvas_poll_source_connection_creates_commitment_and_supersedes_due_date_in_inbox(
    session,
    monkeypatch,
):
    from contextlib import asynccontextmanager
    from datetime import datetime

    from sqlmodel import select

    from app.models.auth import User
    from app.models.config import Extension
    from app.models.context import ReviewItem
    from app.models.files import Commitment
    from app.models.sources import SourceCheckpoint, SourceConnection
    from app.services.extension_runtime import poll_source_connection
    from app.services.source_secrets import set_source_secret

    manifest_data = json.loads(
        (Path(__file__).parents[1] / "extensions/com.lifelog.canvas/manifest.json").read_text()
    )
    user = User(username="canvas-e2e-owner", hashed_password="x")
    extension = Extension(
        id="com.lifelog.canvas",
        version=manifest_data["version"],
        api_version=manifest_data["api_version"],
        config=manifest_data,
        is_active=True,
    )
    session.add(user)
    session.add(extension)
    await session.flush()

    connection = SourceConnection(
        user_id=user.id,
        extension_id="com.lifelog.canvas",
        name="School Canvas",
        config={"base_url": "https://canvas.example", "assignment_acceptance": "review"},
    )
    session.add(connection)
    await session.flush()
    await set_source_secret(session, connection.id, "access_token", "canvas-secret-token")
    await session.commit()

    @asynccontextmanager
    async def session_factory():
        yield session

    poller = _load_extension_module("com.lifelog.canvas", "poller.py")
    monkeypatch.setattr("app.services.extension_runtime.async_session_factory", session_factory)
    monkeypatch.setattr(poller.httpx, "AsyncClient", _CanvasClient)

    # First sync cycle: courses -> assignments -> materials -> submissions
    _CanvasClient.requests = []
    _CanvasClient.responses = [
        _response(200, [{"id": 7, "name": "Calculus 12", "course_code": "CALC12"}]),
        _response(
            200,
            [
                {
                    "id": 42,
                    "name": "Problem Set 4",
                    "due_at": "2026-09-12T22:00:00Z",
                    "updated_at": "2026-09-01T10:00:00Z",
                }
            ],
        ),
        _response(200, []),
        _response(200, []),
    ]
    first_counts = await poll_source_connection(connection.id)
    assert first_counts == {"received": 2, "created": 2}

    checkpoint = (
        await session.execute(
            select(SourceCheckpoint).where(SourceCheckpoint.connection_id == connection.id)
        )
    ).scalars().one()
    assert checkpoint.value["phase"] == "courses"
    assert checkpoint.value.get("last_completed_at") is not None

    commitments = (
        await session.execute(
            select(Commitment).where(Commitment.owner_user_id == user.id)
        )
    ).scalars().all()
    assert len(commitments) == 1
    assert commitments[0].title == "Problem Set 4"
    assert commitments[0].due_at == datetime(2026, 9, 12, 22, 0)
    commitments[0].status = "planned"
    session.add(commitments[0])
    await session.commit()

    # Second sync cycle: assignment due date moved -> creates consequential Inbox review
    _CanvasClient.responses = [
        _response(200, [{"id": 7, "name": "Calculus 12", "course_code": "CALC12"}]),
        _response(
            200,
            [
                {
                    "id": 42,
                    "name": "Problem Set 4",
                    "due_at": "2026-09-15T22:00:00Z",
                    "updated_at": "2026-09-03T10:00:00Z",
                }
            ],
        ),
        _response(200, []),
        _response(200, []),
    ]
    second_counts = await poll_source_connection(connection.id)
    assert second_counts["received"] == 2
    assert second_counts["created"] == 1

    reviews = (
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == user.id,
                ReviewItem.kind == "commitment_update",
            )
        )
    ).scalars().all()
    assert len(reviews) == 1
    assert reviews[0].payload["changes"]["due_at"] == "2026-09-15T22:00:00"

