from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from central_server.ingestion_service import main as ingestion_main


SAMPLE_PAYLOAD = {
    "source_id": "test-device-01",
    "sent_at_timestamp_utc": "2026-01-15T15:00:00Z",
    "events": [
        {
            "timestamp": "2026-01-15T14:55:00Z",
            "type": "desktop_activity.window",
            "data": {"app": "VSCode", "title": "editor", "duration_seconds": 300},
        }
    ],
}


@pytest.mark.parametrize(
    "bad_token",
    [
        "",
        "your_secret_token_here",
        "your-secret-key-change-in-production",
        "admin123",
    ],
)
def test_ingestion_startup_rejects_default_or_empty_token(monkeypatch, bad_token):
    monkeypatch.setenv("INGESTION_AUTH_TOKEN", bad_token)
    monkeypatch.delenv("SERVER_AUTH_TOKEN", raising=False)

    with pytest.raises(ValueError, match="INGESTION_AUTH_TOKEN"):
        ingestion_main.validate_ingestion_config()

    with pytest.raises(ValueError, match="INGESTION_AUTH_TOKEN"):
        with TestClient(ingestion_main.app):
            pass


def test_ingest_rejects_missing_or_invalid_bearer_token_without_publishing(monkeypatch):
    monkeypatch.setenv("INGESTION_AUTH_TOKEN", "super-strong-ingestion-token-xyz")
    monkeypatch.delenv("SERVER_AUTH_TOKEN", raising=False)

    mock_publish = AsyncMock(return_value=True)
    with patch.object(ingestion_main, "publish_to_rabbitmq", mock_publish):
        with TestClient(ingestion_main.app) as client:
            # Missing Authorization header
            resp = client.post("/api/v1/ingest", json=SAMPLE_PAYLOAD)
            assert resp.status_code == 401
            assert mock_publish.call_count == 0

            # Wrong scheme
            resp = client.post(
                "/api/v1/ingest",
                json=SAMPLE_PAYLOAD,
                headers={"Authorization": "Basic dXNlcjpwYXNz"},
            )
            assert resp.status_code == 401
            assert mock_publish.call_count == 0

            # Wrong token
            resp = client.post(
                "/api/v1/ingest",
                json=SAMPLE_PAYLOAD,
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert resp.status_code == 401
            assert mock_publish.call_count == 0


def test_ingest_accepts_valid_bearer_token_and_preserves_schema(monkeypatch):
    monkeypatch.setenv("INGESTION_AUTH_TOKEN", "super-strong-ingestion-token-xyz")
    monkeypatch.delenv("SERVER_AUTH_TOKEN", raising=False)

    mock_publish = AsyncMock(return_value=True)
    with patch.object(ingestion_main, "publish_to_rabbitmq", mock_publish):
        with TestClient(ingestion_main.app) as client:
            resp = client.post(
                "/api/v1/ingest",
                json=SAMPLE_PAYLOAD,
                headers={"Authorization": "Bearer super-strong-ingestion-token-xyz"},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "success"
            assert body["source_id"] == "test-device-01"
            assert body["received_events"] == 1
            assert mock_publish.call_count == 1
