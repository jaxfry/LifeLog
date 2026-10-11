from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from lifelog_sdk import PollContext, PollPage, SourceRecord, stable_revision


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_datetime(value: object | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _next_link(response: httpx.Response, base_url: str) -> str | None:
    value = response.links.get("next", {}).get("url")
    if not value:
        return None
    expected = urlparse(base_url)
    actual = urlparse(value)
    if (actual.scheme, actual.netloc) != (expected.scheme, expected.netloc):
        raise ValueError("Canvas returned a cross-origin pagination URL")
    return value


def _observation(contract: str, external_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    updated_at = _parse_datetime(payload.get("updated_at"))
    return {
        "contract": contract,
        "external_key": external_key,
        "external_revision": stable_revision(payload),
        "source_updated_at": updated_at.isoformat() if updated_at else None,
        "occurred_at": updated_at.isoformat() if updated_at else None,
        "deleted": bool(payload.get("deleted_at") or payload.get("workflow_state") == "deleted"),
        "data": payload,
        "present_fields": list(payload),
    }


def _course_record(value: dict[str, Any]) -> SourceRecord:
    course_id = str(value["id"])
    term = value.get("term") if isinstance(value.get("term"), dict) else {}
    data = {
        "display_name": value.get("name") or value.get("course_code") or f"Canvas course {course_id}",
        "code": value.get("course_code"),
        "term_name": term.get("name"),
        "term_external_key": f"canvas-term:{term.get('id')}" if term.get("id") is not None else None,
        "term_starts_on": (term.get("start_at") or value.get("start_at") or "")[:10] or None,
        "term_ends_on": (term.get("end_at") or value.get("end_at") or "")[:10] or None,
        "timezone": value.get("time_zone"),
        "updated_at": value.get("updated_at"),
    }
    observation = _observation(
        "school.course_section.observed.v1",
        f"course:{course_id}",
        {key: item for key, item in data.items() if item is not None},
    )
    return SourceRecord.replace(
        f"course:{course_id}",
        observation,
        revision=observation["external_revision"],
        source_updated_at=_parse_datetime(observation["source_updated_at"]),
    )


def _work_record(course_id: str, value: dict[str, Any]) -> SourceRecord:
    assignment_id = str(value["id"])
    data = {
        "course_external_key": f"course:{course_id}",
        "title": value.get("name") or f"Canvas assignment {assignment_id}",
        "description": value.get("description"),
        "kind": "quiz" if value.get("is_quiz_assignment") else "assignment",
        "due_at": value.get("due_at"),
        "not_before": value.get("unlock_at"),
        "submission_method": ", ".join(value.get("submission_types") or []),
        "updated_at": value.get("updated_at"),
    }
    observation = _observation(
        "school.work.observed.v1",
        f"assignment:{assignment_id}",
        {key: item for key, item in data.items() if item is not None},
    )
    observation["deleted"] = bool(
        value.get("deleted_at") or value.get("workflow_state") == "deleted"
    )
    observation["external_revision"] = stable_revision(
        {"data": observation["data"], "deleted": observation["deleted"]}
    )
    return SourceRecord.replace(
        f"assignment:{assignment_id}",
        observation,
        revision=observation["external_revision"],
        source_updated_at=_parse_datetime(observation["source_updated_at"]),
    )


def _submission_records(course_id: str, value: dict[str, Any]) -> list[SourceRecord]:
    assignment_id = value.get("assignment_id")
    if assignment_id is None:
        return []
    workflow = str(value.get("workflow_state") or "unknown")
    if value.get("missing"):
        state = "missing"
    elif value.get("graded_at") or workflow == "graded":
        state = "graded"
    elif value.get("submitted_at") or workflow in {"submitted", "pending_review"}:
        state = "submitted"
    else:
        state = "unknown"
    attempt = value.get("attempt") or "default"
    key = f"submission:{course_id}:{assignment_id}:{attempt}"
    data = {
        "work_external_key": f"assignment:{assignment_id}",
        "attempt_key": str(attempt),
        "state": state,
        "submitted_at": value.get("submitted_at"),
        "graded_at": value.get("graded_at"),
        "score": value.get("score"),
        "late": value.get("late"),
        "updated_at": value.get("graded_at") or value.get("submitted_at") or value.get("updated_at"),
    }
    observation = _observation(
        "school.submission.observed.v1",
        key,
        {field: item for field, item in data.items() if item is not None},
    )
    records = [
        SourceRecord.replace(
            key,
            observation,
            revision=observation["external_revision"],
            source_updated_at=_parse_datetime(observation["source_updated_at"]),
        )
    ]
    if any(value.get(field) is not None for field in ("score", "grade", "graded_at")):
        result_data = {
            "work_external_key": f"assignment:{assignment_id}",
            "attempt_key": str(attempt),
            "score": value.get("score"),
            "points_possible": value.get("points_possible"),
            "grade": value.get("grade"),
            "feedback": value.get("submission_comments"),
            "updated_at": value.get("graded_at") or value.get("updated_at"),
        }
        points = value.get("points_possible")
        if value.get("score") is not None and points:
            result_data["percentage"] = float(value["score"]) / float(points) * 100
        result = _observation(
            "school.result.observed.v1",
            f"result:{course_id}:{assignment_id}:{attempt}",
            {field: item for field, item in result_data.items() if item is not None},
        )
        records.append(
            SourceRecord.replace(
                result["external_key"],
                result,
                revision=result["external_revision"],
                source_updated_at=_parse_datetime(result["source_updated_at"]),
            )
        )
    return records


def _material_record(course_id: str, value: dict[str, Any]) -> SourceRecord:
    file_id = str(value["id"])
    data = {
        "course_external_key": f"course:{course_id}",
        "title": value.get("display_name") or value.get("filename") or f"Canvas file {file_id}",
        "description": value.get("description"),
        "url": value.get("url"),
        "mime_type": value.get("content-type"),
        "size_bytes": value.get("size"),
        "updated_at": value.get("updated_at") or value.get("modified_at"),
    }
    observation = _observation(
        "school.material.observed.v1",
        f"material:{file_id}",
        {field: item for field, item in data.items() if item is not None},
    )
    return SourceRecord.replace(
        f"material:{file_id}",
        observation,
        revision=observation["external_revision"],
        source_updated_at=_parse_datetime(observation["source_updated_at"]),
    )


async def poll(config: dict[str, Any]) -> PollPage:
    context = PollContext.model_validate(config)
    base_url = str(context.config.get("base_url") or "").rstrip("/") + "/"
    if base_url == "/":
        raise ValueError("Canvas source requires config.base_url")
    token = context.require_secret("access_token")
    checkpoint = context.checkpoint_for()
    phase = str(checkpoint.get("phase") or "courses")
    course_ids = [str(item) for item in checkpoint.get("course_ids", [])]
    course_index = int(checkpoint.get("course_index") or 0)
    cursor_url = checkpoint.get("cursor_url")
    headers = {"Authorization": f"Bearer {token}"}

    if phase == "courses":
        url = cursor_url or urljoin(base_url, "api/v1/courses")
        params = None if cursor_url else {
            "enrollment_state": "active",
            "include[]": "term",
            "per_page": 100,
        }
    else:
        if course_index >= len(course_ids):
            return PollPage(
                next_checkpoint={"phase": "courses", "last_completed_at": _now().isoformat()},
            )
        course_id = course_ids[course_index]
        if phase == "assignments":
            url = cursor_url or urljoin(base_url, f"api/v1/courses/{course_id}/assignments")
            params = None if cursor_url else {"per_page": 100, "order_by": "due_at"}
        elif phase == "materials":
            url = cursor_url or urljoin(base_url, f"api/v1/courses/{course_id}/files")
            params = None if cursor_url else {"per_page": 100, "sort": "updated_at", "order": "desc"}
        else:
            url = cursor_url or urljoin(base_url, f"api/v1/courses/{course_id}/students/submissions")
            params = None if cursor_url else {
                "student_ids[]": "self",
                "include[]": "assignment",
                "per_page": 100,
            }

    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        response = await client.get(url, params=params, headers=headers)
        response.raise_for_status()
    values = response.json()
    if not isinstance(values, list):
        raise ValueError("Canvas returned a non-list collection")
    next_url = _next_link(response, base_url)

    if phase == "courses":
        records = [_course_record(value) for value in values]
        accumulated = [*course_ids, *[str(value["id"]) for value in values]]
        next_checkpoint = (
            {"phase": "courses", "course_ids": accumulated, "cursor_url": next_url}
            if next_url
            else {"phase": "assignments", "course_ids": accumulated, "course_index": 0}
        )
    elif phase == "assignments":
        records = [_work_record(course_ids[course_index], value) for value in values]
        next_checkpoint = (
            {**checkpoint, "cursor_url": next_url}
            if next_url
            else {
                "phase": "assignments" if course_index + 1 < len(course_ids) else "materials",
                "course_ids": course_ids,
                "course_index": course_index + 1 if course_index + 1 < len(course_ids) else 0,
            }
        )
    elif phase == "materials":
        records = [_material_record(course_ids[course_index], value) for value in values]
        next_checkpoint = (
            {**checkpoint, "cursor_url": next_url}
            if next_url
            else {
                "phase": "materials" if course_index + 1 < len(course_ids) else "submissions",
                "course_ids": course_ids,
                "course_index": course_index + 1 if course_index + 1 < len(course_ids) else 0,
            }
        )
    else:
        records = [
            record
            for value in values
            for record in _submission_records(course_ids[course_index], value)
        ]
        next_checkpoint = (
            {**checkpoint, "cursor_url": next_url}
            if next_url
            else {
                "phase": "submissions" if course_index + 1 < len(course_ids) else "courses",
                "course_ids": course_ids if course_index + 1 < len(course_ids) else [],
                "course_index": course_index + 1 if course_index + 1 < len(course_ids) else 0,
                "last_completed_at": _now().isoformat() if course_index + 1 >= len(course_ids) else None,
            }
        )
    completed_cycle = (
        phase == "submissions"
        and next_url is None
        and course_index + 1 >= len(course_ids)
    )
    return PollPage(
        records=records,
        next_checkpoint=next_checkpoint,
        has_more=not completed_cycle,
    )
