import pytest

from app.loader.runner import run_normalization


@pytest.mark.unit
def test_macos_context_preserves_source_authorship() -> None:
    result = run_normalization(
        "com.lifelog.macos",
        {
            "id": "snapshot-1",
            "type": "desktop_context",
            "start_time": "2026-10-26T12:00:00Z",
            "data": {"text": "An observed document", "authorship": "user", "source": "note", "app": "Preview"},
        },
    )
    assert len(result) == 1
    data = result[0]["data"]
    assert data["authorship"] == "source"
    assert data["observation_kind"] == "direct"
    assert data["source"] == "macos_accessibility"
    assert data["external_id"] == "snapshot-1"
    assert result[0]["type"] != "note"


@pytest.mark.unit
@pytest.mark.parametrize(
    "payload",
    [
        {"type": "note", "data": {"text": "wrong route"}},
        {"type": "desktop_context", "data": {"text": "hidden", "_lifelog_excluded": True}},
        {"type": "desktop_context", "data": {"text": ""}},
        {"type": "desktop_context", "data": []},
    ],
)
def test_macos_context_rejects_invalid_or_excluded(payload: dict) -> None:
    assert run_normalization("com.lifelog.macos", payload) == []


@pytest.mark.unit
def test_native_activity_preserves_short_visits_and_away_time() -> None:
    base = {
        "id": "a",
        "type": "activity_interval",
        "start_time": "2026-10-26T12:00:00Z",
        "end_time": "2026-10-26T12:00:01Z",
    }
    active = run_normalization(
        "com.lifelog.macos",
        {
            **base,
            "data": {
                "app": "Browser",
                "bundle_id": "browser",
                "title": "A page",
                "url": "https://example.com",
                "status": "active",
                "duration": "1.0",
            },
        },
    )
    assert [record["type"] for record in active] == ["device_status", "app_usage", "browsing"]
    assert active[1]["data"]["duration"] == 1
    away = run_normalization("com.lifelog.macos", {**base, "data": {"status": "afk", "duration": "10"}})
    assert len(away) == 1
    assert away[0]["data"]["status"] == "afk"


@pytest.mark.unit
def test_browser_context_keeps_url_and_source_evidence() -> None:
    events = run_normalization(
        "com.lifelog.macos",
        {
            "type": "browser_context",
            "data": {
                "text": "A relevant article excerpt",
                "url": "https://example.com/article",
                "source": "browser_dom",
                "coverage": "visible_dom_text",
                "authorship": "user",
            },
        },
    )
    assert events[0]["data"]["url"] == "https://example.com/article"
    assert events[0]["data"]["authorship"] == "source"
    assert events[0]["data"]["source"] == "browser_dom"


@pytest.mark.unit
def test_browser_audio_does_not_turn_idle_into_work() -> None:
    result = run_normalization(
        "com.lifelog.macos",
        {
            "type": "activity_interval",
            "data": {
                "status": "afk",
                "duration": "30",
                "audible": "true",
                "url": "https://example.com/video",
                "bundle_id": "browser",
            },
        },
    )
    assert [event["type"] for event in result] == ["device_status", "media_playback"]
    assert result[0]["data"]["status"] == "afk"
    assert result[1]["data"]["input_status"] == "afk"
