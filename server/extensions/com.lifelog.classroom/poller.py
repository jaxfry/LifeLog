from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from lifelog_sdk import PollContext, PollPage, SourceRecord, stable_revision

API_ROOT = "https://classroom.googleapis.com/v1/"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"


def _parse_datetime(value: object | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _due_at(value: dict[str, Any], timezone_name: str) -> str | None:
    due_date = value.get("dueDate")
    if not isinstance(due_date, dict):
        return None
    due_time = value.get("dueTime") if isinstance(value.get("dueTime"), dict) else {}
    if not all(due_date.get(part) is not None for part in ("year", "month", "day")):
        return None
    local = datetime(
        int(due_date["year"]),
        int(due_date["month"]),
        int(due_date["day"]),
        int(due_time.get("hours", 23)),
        int(due_time.get("minutes", 59)),
        tzinfo=ZoneInfo(timezone_name),
    )
    return local.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _observation(contract: str, external_key: str, data: dict[str, Any], *, deleted: bool = False) -> dict[str, Any]:
    updated_at = _parse_datetime(data.get("updated_at"))
    payload = {key: item for key, item in data.items() if item is not None}
    return {
        "contract": contract,
        "external_key": external_key,
        "external_revision": stable_revision({"data": payload, "deleted": deleted}),
        "source_updated_at": updated_at.isoformat() if updated_at else None,
        "occurred_at": updated_at.isoformat() if updated_at else None,
        "deleted": deleted,
        "data": payload,
        "present_fields": list(payload),
    }


def _record(observation: dict[str, Any]) -> SourceRecord:
    return SourceRecord.replace(
        observation["external_key"],
        observation,
        revision=observation["external_revision"],
        source_updated_at=_parse_datetime(observation["source_updated_at"]),
    )


def _course(value: dict[str, Any]) -> SourceRecord:
    course_id = str(value["id"])
    observation = _observation(
        "school.course_section.observed.v1",
        f"course:{course_id}",
        {
            "display_name": value.get("name") or f"Google Classroom course {course_id}",
            "section": value.get("section"),
            "room": value.get("room"),
            "description": value.get("description"),
            "alternate_link": value.get("alternateLink"),
            "provider_state": value.get("courseState"),
            "updated_at": value.get("updateTime") or value.get("creationTime"),
        },
        deleted=value.get("courseState") in {"DECLINED", "SUSPENDED"},
    )
    return _record(observation)


def _work(course_id: str, value: dict[str, Any], timezone_name: str) -> SourceRecord:
    work_id = str(value["id"])
    work_type = str(value.get("workType") or "ASSIGNMENT")
    observation = _observation(
        "school.work.observed.v1",
        f"coursework:{course_id}:{work_id}",
        {
            "course_external_key": f"course:{course_id}",
            "title": value.get("title") or f"Google Classroom work {work_id}",
            "description": value.get("description"),
            "kind": "quiz" if "QUESTION" in work_type else "assignment",
            "due_at": _due_at(value, timezone_name),
            "not_before": value.get("scheduledTime"),
            "weighting_points": value.get("maxPoints"),
            "alternate_link": value.get("alternateLink"),
            "updated_at": value.get("updateTime") or value.get("creationTime"),
        },
        deleted=value.get("state") == "DELETED",
    )
    return _record(observation)


def _material(course_id: str, value: dict[str, Any]) -> SourceRecord:
    material_id = str(value["id"])
    materials = value.get("materials") if isinstance(value.get("materials"), list) else []
    observation = _observation(
        "school.material.observed.v1",
        f"material:{course_id}:{material_id}",
        {
            "course_external_key": f"course:{course_id}",
            "title": value.get("title") or f"Google Classroom material {material_id}",
            "description": value.get("description"),
            "url": value.get("alternateLink"),
            "provider_materials": materials,
            "updated_at": value.get("updateTime") or value.get("creationTime"),
        },
        deleted=value.get("state") == "DELETED",
    )
    return _record(observation)


def _submission(course_id: str, value: dict[str, Any]) -> list[SourceRecord]:
    work_id = str(value["courseWorkId"])
    submission_id = str(value["id"])
    raw_state = str(value.get("state") or "NEW")
    states = {
        "NEW": "unknown",
        "CREATED": "draft",
        "TURNED_IN": "submitted",
        "RETURNED": "returned",
        "RECLAIMED_BY_STUDENT": "reclaimed",
    }
    key = f"submission:{course_id}:{work_id}:{submission_id}"
    observation = _observation(
        "school.submission.observed.v1",
        key,
        {
            "work_external_key": f"coursework:{course_id}:{work_id}",
            "attempt_key": submission_id,
            "state": states.get(raw_state, "unknown"),
            "submitted_at": (
                value.get("updateTime")
                if raw_state in {"TURNED_IN", "RETURNED"}
                else None
            ),
            "late": value.get("late"),
            "alternate_link": value.get("alternateLink"),
            "updated_at": value.get("updateTime") or value.get("creationTime"),
        },
    )
    records = [_record(observation)]
    grade = value.get("assignedGrade")
    if grade is not None:
        result = _observation(
            "school.result.observed.v1",
            f"result:{course_id}:{work_id}:{submission_id}",
            {
                "work_external_key": f"coursework:{course_id}:{work_id}",
                "attempt_key": submission_id,
                "score": grade,
                "draft_score": value.get("draftGrade"),
                "updated_at": value.get("updateTime"),
            },
        )
        records.append(_record(result))
    return records


async def _access_token(context: PollContext, client: httpx.AsyncClient) -> str:
    """Use a supplied short-lived token or mint one from encrypted OAuth secrets."""
    access_token = context.secrets.get("access_token")
    if access_token:
        return access_token
    refresh_token = context.require_secret("refresh_token")
    client_secret = context.require_secret("client_secret")
    client_id = str(context.config.get("oauth_client_id") or context.config.get("client_id") or context.secrets.get("client_id") or "")
    if not client_id:
        raise ValueError("Google Classroom source requires config.client_id")
    response = await client.post(
        OAUTH_TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        raise ValueError("Google OAuth returned an invalid token response")
    return payload["access_token"]


async def poll(config: dict[str, Any]) -> PollPage:
    context = PollContext.model_validate(config)
    checkpoint = context.checkpoint_for()
    phase = str(checkpoint.get("phase") or "courses")
    course_ids = [str(item) for item in checkpoint.get("course_ids", [])]
    course_index = int(checkpoint.get("course_index") or 0)
    page_token = checkpoint.get("page_token")
    timezone_name = str(context.config.get("timezone") or "UTC")
    ZoneInfo(timezone_name)
    params: dict[str, Any] = {"pageSize": 100}
    if page_token:
        params["pageToken"] = page_token
    if phase == "courses":
        path = "courses"
        params["studentId"] = "me"
        params["courseStates"] = ["ACTIVE", "ARCHIVED"]
    else:
        if course_index >= len(course_ids):
            return PollPage(next_checkpoint={"phase": "courses"})
        course_id = course_ids[course_index]
        if phase == "work":
            path = f"courses/{course_id}/courseWork"
            params["orderBy"] = "updateTime desc"
        elif phase == "materials":
            path = f"courses/{course_id}/courseWorkMaterials"
            params["orderBy"] = "updateTime desc"
        else:
            path = f"courses/{course_id}/courseWork/-/studentSubmissions"
            params["userId"] = "me"
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        token = await _access_token(context, client)
        response = await client.get(
            API_ROOT + path,
            params=params,
            headers={"Authorization": f"Bearer {token}"},
        )
        response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Google Classroom returned an invalid collection")
    collection_key = {
        "courses": "courses",
        "work": "courseWork",
        "materials": "courseWorkMaterial",
        "submissions": "studentSubmissions",
    }[phase]
    values = payload.get(collection_key, [])
    if not isinstance(values, list):
        raise ValueError("Google Classroom returned an invalid collection")
    next_token = payload.get("nextPageToken")
    if phase == "courses":
        records = [_course(value) for value in values]
        accumulated = [*course_ids, *[str(value["id"]) for value in values]]
        next_checkpoint = (
            {"phase": "courses", "course_ids": accumulated, "page_token": next_token}
            if next_token
            else {"phase": "work", "course_ids": accumulated, "course_index": 0}
        )
    else:
        course_id = course_ids[course_index]
        if phase == "work":
            records = [_work(course_id, value, timezone_name) for value in values]
            next_phase = "work" if course_index + 1 < len(course_ids) else "materials"
        elif phase == "materials":
            records = [_material(course_id, value) for value in values]
            next_phase = "materials" if course_index + 1 < len(course_ids) else "submissions"
        else:
            records = [item for value in values for item in _submission(course_id, value)]
            next_phase = "submissions" if course_index + 1 < len(course_ids) else "courses"
        next_checkpoint = (
            {**checkpoint, "page_token": next_token}
            if next_token
            else {
                "phase": next_phase,
                "course_ids": course_ids if next_phase != "courses" else [],
                "course_index": course_index + 1 if next_phase == phase else 0,
            }
        )
    completed_cycle = phase == "submissions" and not next_token and next_checkpoint["phase"] == "courses"
    return PollPage(records=records, next_checkpoint=next_checkpoint, has_more=not completed_cycle)
