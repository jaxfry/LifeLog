import pytest

from central_server.api_service import auth as api_auth
from central_server.api_service.core.settings import Settings


VALID_SECRET = "a-very-strong-random-jwt-secret-key-for-tests-9876543210"
VALID_INGESTION_TOKEN = "a-very-strong-random-ingestion-token-1234567890"


def test_settings_rejects_default_or_empty_credentials():
    valid_hash = api_auth.get_password_hash("MyStr0ng!Pass")

    # Reject default admin123 password
    s_default_pass = Settings(
        SECRET_KEY=VALID_SECRET,
        LIFELOG_PASSWORD="admin123",
        INGESTION_AUTH_TOKEN=VALID_INGESTION_TOKEN,
    )
    with pytest.raises(ValueError, match="LIFELOG_PASSWORD"):
        s_default_pass.validate_security_settings()

    # Reject plaintext non-bcrypt password
    s_plain_pass = Settings(
        SECRET_KEY=VALID_SECRET,
        LIFELOG_PASSWORD="some-plaintext-password",
        INGESTION_AUTH_TOKEN=VALID_INGESTION_TOKEN,
    )
    with pytest.raises(ValueError, match="bcrypt"):
        s_plain_pass.validate_security_settings()

    # Reject default SECRET_KEY
    s_default_secret = Settings(
        SECRET_KEY="your-secret-key-change-in-production",
        LIFELOG_PASSWORD=valid_hash,
        INGESTION_AUTH_TOKEN=VALID_INGESTION_TOKEN,
    )
    with pytest.raises(ValueError, match="SECRET_KEY"):
        s_default_secret.validate_security_settings()

    # Reject placeholder ingestion token
    s_default_token = Settings(
        SECRET_KEY=VALID_SECRET,
        LIFELOG_PASSWORD=valid_hash,
        INGESTION_AUTH_TOKEN="your_secret_token_here",
    )
    with pytest.raises(ValueError, match="INGESTION_AUTH_TOKEN"):
        s_default_token.validate_security_settings()

    # Reject empty values
    s_empty = Settings(SECRET_KEY="", LIFELOG_PASSWORD="", INGESTION_AUTH_TOKEN="")
    with pytest.raises(ValueError) as exc_info:
        s_empty.validate_security_settings()
    msg = str(exc_info.value)
    assert "SECRET_KEY" in msg
    assert "LIFELOG_PASSWORD" in msg
    assert "INGESTION_AUTH_TOKEN" in msg

    # Valid configuration passes
    s_valid = Settings(
        SECRET_KEY=VALID_SECRET,
        LIFELOG_PASSWORD=valid_hash,
        INGESTION_AUTH_TOKEN=VALID_INGESTION_TOKEN,
    )
    s_valid.validate_security_settings()


def test_authenticate_user_uses_bcrypt_and_rejects_plaintext(monkeypatch):
    hashed = api_auth.get_password_hash("correct-horse-battery-staple")
    monkeypatch.setattr(api_auth.settings, "LIFELOG_USERNAME", "admin")
    monkeypatch.setattr(api_auth.settings, "LIFELOG_PASSWORD", hashed)

    assert api_auth.verify_password("correct-horse-battery-staple", hashed) is True
    assert api_auth.verify_password("wrong-password", hashed) is False
    assert api_auth.authenticate_user("admin", "correct-horse-battery-staple") is True
    assert api_auth.authenticate_user("admin", "wrong-password") is False
    assert api_auth.authenticate_user("other", "correct-horse-battery-staple") is False

    # Even if LIFELOG_PASSWORD were plaintext, authenticate_user MUST reject plaintext comparison
    monkeypatch.setattr(api_auth.settings, "LIFELOG_PASSWORD", "admin123")
    assert api_auth.verify_password("admin123", "admin123") is False
    assert api_auth.authenticate_user("admin", "admin123") is False


def test_api_token_endpoint_and_startup_validation(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from central_server.api_service.api_v1.endpoints import auth as auth_router

    hashed = api_auth.get_password_hash("StrongJournalPass!42")
    monkeypatch.setattr(api_auth.settings, "SECRET_KEY", VALID_SECRET)
    monkeypatch.setattr(api_auth.settings, "LIFELOG_USERNAME", "admin")
    monkeypatch.setattr(api_auth.settings, "LIFELOG_PASSWORD", hashed)
    monkeypatch.setattr(api_auth.settings, "INGESTION_AUTH_TOKEN", VALID_INGESTION_TOKEN)

    test_app = FastAPI()
    test_app.include_router(auth_router.router, prefix="/api/v1/auth")

    with TestClient(test_app) as client:
        ok_resp = client.post(
            "/api/v1/auth/token",
            data={"username": "admin", "password": "StrongJournalPass!42"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["token_type"] == "bearer"
        assert ok_resp.json()["access_token"]

        bad_resp = client.post(
            "/api/v1/auth/token",
            data={"username": "admin", "password": "wrong-password"},
        )
        assert bad_resp.status_code == 401

