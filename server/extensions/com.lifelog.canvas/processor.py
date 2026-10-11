from typing import Any

from lifelog_sdk.school import validate_school_observation


def normalize(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = payload if isinstance(payload, list) else [payload]
    normalized = []
    for record in records:
        if not isinstance(record, dict):
            continue
        observation = validate_school_observation(record)
        normalized.append(
            {
                "type": observation.contract,
                "data": observation.model_dump(mode="json"),
            }
        )
    return normalized
