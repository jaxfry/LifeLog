"""Sim extension (DESIGN §3): generic normalized-event passthrough.

Contract: when the real connector lands it must pass the same renderer
fixtures. Emits {type, data{external_id, start_time, end_time, source,
observation_kind}} like com.lifelog.ios/processor.py.
"""
from typing import Any
import os

SOURCE = os.path.basename(os.path.dirname(os.path.abspath(__file__)))


def normalize(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("events"), list):
        records = payload["events"]
    else:
        records = payload if isinstance(payload, list) else [payload]
    out = []
    for record in records:
        if not isinstance(record, dict):
            continue
        data = record.get("data") if isinstance(record.get("data"), dict) else {}
        if data.get("_lifelog_excluded"):
            continue
        out.append({
            "type": str(record.get("type", "event")).strip().lower(),
            "data": {
                **data,
                "external_id": record.get("id"),
                "start_time": record.get("start_time"),
                "end_time": record.get("end_time"),
                "source": data.get("source", SOURCE),
                "observation_kind": "direct",
            },
        })
    return out
