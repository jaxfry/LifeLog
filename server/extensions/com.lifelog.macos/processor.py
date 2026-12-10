"""Normalize native observations; the client never downloads extension code."""

from typing import Any


def normalize(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Preserve source text and observed intervals without inferring authorship."""
    kind = payload.get("type")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("_lifelog_excluded"):
        return []
    common = {
        "external_id": payload.get("id"),
        "start_time": payload.get("start_time"),
        "end_time": payload.get("end_time"),
        "source": "lifelog_macos",
        "observation_kind": "direct",
        "authorship": "source",
    }
    if kind == "activity_interval":
        try:
            duration = float(data.get("duration", 0))
        except (ValueError, TypeError):
            return []
        if not 0 < duration < 604800 or data.get("status") not in {"active", "afk", "suspended"}:
            return []
        common["duration"] = duration
        result = [
            {
                "type": "device_status",
                "data": {**common, "status": "not-afk" if data["status"] == "active" else data["status"]},
            }
        ]
        if data["status"] == "active" and data.get("bundle_id"):
            usage = {**common, **{key: data.get(key) for key in ("app", "bundle_id", "title", "url", "audible")}}
            result.append({"type": "app_usage", "data": usage})
            if data.get("url", "").startswith(("https://", "http://")):
                result.append({"type": "browsing", "data": usage})
        if data.get("audible") in (True, "true"):
            result.append(
                {
                    "type": "media_playback",
                    "data": {
                        **common,
                        **{key: data.get(key) for key in ("app", "bundle_id", "title", "url")},
                        "status": "browser_audio_audible",
                        "input_status": data["status"],
                    },
                }
            )
        return result
    if kind not in {"desktop_context", "browser_context"}:
        return []
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        return []
    return [
        {
            "type": kind,
            "data": {
                **{
                    key: data[key]
                    for key in ("app", "bundle_id", "window_title", "url", "content_hash", "audible")
                    if key in data
                },
                **common,
                "text": text[:24000],
                "source": data["source"]
                if data.get("source") in {"browser_dom", "screen_ocr"}
                else "macos_accessibility",
                "coverage": data.get("coverage", "bounded_static_text"),
            },
        }
    ]
