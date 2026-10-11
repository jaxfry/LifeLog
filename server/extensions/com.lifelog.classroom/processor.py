from typing import Any

from lifelog_sdk.school import validate_school_observation


def normalize(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    records = payload if isinstance(payload, list) else [payload]
    return [
        {
            "type": observation.contract,
            "data": observation.model_dump(mode="json"),
        }
        for record in records
        if isinstance(record, dict)
        for observation in [validate_school_observation(record)]
    ]
