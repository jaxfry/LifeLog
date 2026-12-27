from typing import Any


def normalize(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize polled iCalendar VEVENT records into calendar_event envelopes."""
    records = payload if isinstance(payload, list) else [payload]
    normalized: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        uid = str(record.get("uid") or "").strip()
        summary = str(record.get("summary") or "").strip()
        if not uid or not summary:
            continue
        normalized.append(
            {
                "type": "calendar_event",
                "data": {
                    **record,
                    "uid": uid,
                    "summary": summary,
                    "external_id": uid,
                    "source": record.get("source", "ics"),
                },
            }
        )
    return normalized
