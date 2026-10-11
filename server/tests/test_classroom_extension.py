import json
from pathlib import Path

import httpx
import pytest

from app.loader.contracts import ExtensionManifest
from app.loader.runner import _load_extension_module, run_normalization
from lifelog_sdk import AcademicWorkObservation, PollContext
from lifelog_sdk.testing import assert_no_secret_echo


@pytest.mark.unit
def test_classroom_manifest_is_narrow_source_adapter():
    manifest = ExtensionManifest.model_validate(
        json.loads(
            (Path(__file__).parents[1] / "extensions/com.lifelog.classroom/manifest.json").read_text()
        )
    )
    assert manifest.capabilities == ["collector", "normalizer"]
    assert manifest.commitment_mappings == []
    assert manifest.life_areas[0].slug == "school"


@pytest.mark.unit
def test_classroom_normalizer_emits_registered_school_contract():
    payload = AcademicWorkObservation(
        external_key="coursework:7:42",
        external_revision="revision-2",
        data={
            "course_external_key": "course:7",
            "title": "Limits worksheet",
            "due_at": "2026-09-13T06:59:00Z",
        },
        present_fields={"course_external_key", "title", "due_at"},
    ).model_dump(mode="json")
    assert run_normalization("com.lifelog.classroom", payload) == [
        {"type": "school.work.observed.v1", "data": payload}
    ]


class _ClassroomClient:
    get_responses: list[httpx.Response] = []
    post_responses: list[httpx.Response] = []
    gets: list[tuple[str, dict, dict]] = []
    posts: list[tuple[str, dict]] = []

    def __init__(self, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, url, *, params, headers):
        self.gets.append((str(url), params, headers))
        return self.get_responses.pop(0)

    async def post(self, url, *, data):
        self.posts.append((str(url), data))
        return self.post_responses.pop(0)


def _response(status: int, payload, *, method: str = "GET") -> httpx.Response:
    return httpx.Response(
        status,
        json=payload,
        request=httpx.Request(method, "https://classroom.googleapis.com/v1/test"),
    )


def _context(
    checkpoint: dict | None = None,
    *,
    secrets: dict[str, str] | None = None,
) -> PollContext:
    return PollContext(
        connection_id="00000000-0000-0000-0000-000000000001",
        config={"timezone": "America/Vancouver", "client_id": "google-client-id"},
        secrets=secrets or {"access_token": "top-secret-token"},
        checkpoint=checkpoint or {},
    )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_classroom_courses_pagination_and_archived_history(monkeypatch):
    poller = _load_extension_module("com.lifelog.classroom", "poller.py")
    monkeypatch.setattr(poller.httpx, "AsyncClient", _ClassroomClient)
    _ClassroomClient.gets = []
    _ClassroomClient.get_responses = [
        _response(
            200,
            {
                "courses": [{"id": "7", "name": "Calculus 12", "courseState": "ARCHIVED"}],
                "nextPageToken": "page-2",
            },
        ),
        _response(200, {"courses": [{"id": "8", "name": "English 12", "courseState": "ACTIVE"}]}),
    ]
    first = await poller.poll(_context().model_dump())
    assert first.has_more is True
    assert first.next_checkpoint == {
        "phase": "courses",
        "course_ids": ["7"],
        "page_token": "page-2",
    }
    assert first.records[0].payload["deleted"] is False
    assert first.records[0].payload["data"]["provider_state"] == "ARCHIVED"
    assert _ClassroomClient.gets[0][1]["studentId"] == "me"
    assert _ClassroomClient.gets[0][1]["courseStates"] == ["ACTIVE", "ARCHIVED"]
    assert_no_secret_echo(first, _context())

    second = await poller.poll(_context(first.next_checkpoint).model_dump())
    assert second.next_checkpoint == {
        "phase": "work",
        "course_ids": ["7", "8"],
        "course_index": 0,
    }
    assert _ClassroomClient.gets[1][1]["pageToken"] == "page-2"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_classroom_work_material_submission_and_result(monkeypatch):
    poller = _load_extension_module("com.lifelog.classroom", "poller.py")
    monkeypatch.setattr(poller.httpx, "AsyncClient", _ClassroomClient)
    _ClassroomClient.get_responses = [
        _response(
            200,
            {
                "courseWork": [
                    {
                        "id": "42",
                        "title": "Limits worksheet",
                        "workType": "ASSIGNMENT",
                        "dueDate": {"year": 2026, "month": 9, "day": 12},
                    }
                ]
            },
        ),
        _response(200, {"courseWorkMaterial": [{"id": "9", "title": "Formula sheet"}]}),
        _response(
            200,
            {
                "studentSubmissions": [
                    {
                        "id": "attempt-1",
                        "courseWorkId": "42",
                        "state": "RETURNED",
                        "assignedGrade": 18,
                        "updateTime": "2026-09-14T20:00:00Z",
                    }
                ]
            },
        ),
    ]
    work = await poller.poll(
        _context({"phase": "work", "course_ids": ["7"], "course_index": 0}).model_dump()
    )
    assert work.records[0].payload["data"]["due_at"] == "2026-09-13T06:59:00Z"
    assert work.next_checkpoint["phase"] == "materials"

    material = await poller.poll(_context(work.next_checkpoint).model_dump())
    assert material.records[0].payload["contract"] == "school.material.observed.v1"
    assert material.next_checkpoint["phase"] == "submissions"

    submitted = await poller.poll(_context(material.next_checkpoint).model_dump())
    assert [item.payload["contract"] for item in submitted.records] == [
        "school.submission.observed.v1",
        "school.result.observed.v1",
    ]
    assert submitted.records[0].payload["data"]["state"] == "returned"
    assert submitted.has_more is False
    assert submitted.next_checkpoint == {"phase": "courses", "course_ids": [], "course_index": 0}


@pytest.mark.asyncio
@pytest.mark.unit
async def test_classroom_refreshes_oauth_without_echoing_secrets(monkeypatch):
    poller = _load_extension_module("com.lifelog.classroom", "poller.py")
    monkeypatch.setattr(poller.httpx, "AsyncClient", _ClassroomClient)
    secrets = {"refresh_token": "refresh-secret", "client_secret": "client-secret"}
    context = _context(secrets=secrets)
    _ClassroomClient.posts = []
    _ClassroomClient.gets = []
    _ClassroomClient.post_responses = [_response(200, {"access_token": "minted-token"}, method="POST")]
    _ClassroomClient.get_responses = [_response(200, {"courses": []})]

    page = await poller.poll(context.model_dump())
    assert _ClassroomClient.posts[0] == (
        "https://oauth2.googleapis.com/token",
        {
            "client_id": "google-client-id",
            "client_secret": "client-secret",
            "refresh_token": "refresh-secret",
            "grant_type": "refresh_token",
        },
    )
    assert _ClassroomClient.gets[0][2]["Authorization"] == "Bearer minted-token"
    assert_no_secret_echo(page, context)


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("status", [401, 429])
async def test_classroom_surfaces_provider_failures(monkeypatch, status):
    poller = _load_extension_module("com.lifelog.classroom", "poller.py")
    monkeypatch.setattr(poller.httpx, "AsyncClient", _ClassroomClient)
    _ClassroomClient.get_responses = [_response(status, {"error": "provider failure"})]
    with pytest.raises(httpx.HTTPStatusError):
        await poller.poll(_context().model_dump())
