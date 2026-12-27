import json
import logging
import os
import sqlite3
import stat
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from aw_core.models import Event as AWEvent

from local_daemon import cache, config, daemon, sender
from local_daemon.collector import (
    ActivityWatchCollector,
    EVENT_TYPE_AFK,
    EVENT_TYPE_WEB,
    EVENT_TYPE_WINDOW,
)
from local_daemon.privacy import PrivacyFilter, PrivacyPolicy, load_privacy_policy


def test_privacy_filter_denylists_private_browsing_and_url_stripping():
    policy = PrivacyPolicy(
        deny_apps=["1Password", "Signal*"],
        deny_domains=["chase.com", "mail.proton.me"],
        deny_title_patterns=[r"\bpassword\b", r"tax return"],
        block_private_browsing=True,
        strip_url_query_params=True,
    )
    pf = PrivacyFilter(policy)

    # Denied app (exact, case-insensitive)
    allowed, _, _, _, reason = pf.evaluate_and_sanitize("1password", "Vault", None)
    assert not allowed and reason == "denied_app"

    # Denied app (wildcard)
    allowed, _, _, _, reason = pf.evaluate_and_sanitize("Signal Desktop", "Chat", None)
    assert not allowed and reason == "denied_app"

    # Denied domain (subdomain match)
    allowed, _, _, _, reason = pf.evaluate_and_sanitize(
        "Chrome", "Banking", "https://secure.chase.com/account?id=123"
    )
    assert not allowed and reason == "denied_domain"

    # Denied title regex
    allowed, _, _, _, reason = pf.evaluate_and_sanitize(
        "VSCode", "Reset Password Notes", None
    )
    assert not allowed and reason == "denied_title_pattern"

    # Private browsing via title marker
    allowed, _, _, _, reason = pf.evaluate_and_sanitize(
        "Chrome", "News - Google Chrome (Incognito)", "https://news.example.com"
    )
    assert not allowed and reason == "private_browsing"

    # Private browsing via raw flag
    allowed, _, _, _, reason = pf.evaluate_and_sanitize(
        "Firefox", "Some Page", "https://example.com", raw_data={"incognito": True}
    )
    assert not allowed and reason == "private_browsing"

    # Allowed event has query parameters stripped
    allowed, app, title, url, reason = pf.evaluate_and_sanitize(
        "Chrome",
        "Python Docs",
        "https://docs.python.org/3/library/urllib.html?token=secret_token&session=xyz",
    )
    assert allowed
    assert reason is None
    assert app == "Chrome"
    assert title == "Python Docs"
    assert url == "https://docs.python.org/3/library/urllib.html"


def test_load_privacy_policy_from_json_and_env(tmp_path, monkeypatch):
    policy_file = tmp_path / "privacy.json"
    policy_file.write_text(
        json.dumps(
            {
                "deny_apps": ["Bitwarden"],
                "deny_domains": ["bank.example.com"],
                "deny_title_patterns": ["confidential"],
                "block_private_browsing": True,
                "strip_url_query_params": True,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PRIVACY_DENY_APPS", "KeePassXC")
    monkeypatch.setenv("PRIVACY_DENY_DOMAINS", "health.example.org")

    policy = load_privacy_policy(str(policy_file))
    assert "Bitwarden" in policy.deny_apps
    assert "KeePassXC" in policy.deny_apps
    assert "bank.example.com" in policy.deny_domains
    assert "health.example.org" in policy.deny_domains
    assert policy.block_private_browsing is True
    assert policy.strip_url_query_params is True


def test_collector_filters_events_and_does_not_log_raw_titles(tmp_path, monkeypatch, caplog):
    policy = PrivacyPolicy(
        deny_apps=["1Password"],
        deny_domains=["mybank.com"],
        deny_title_patterns=[r"secret"],
        block_private_browsing=True,
        strip_url_query_params=True,
    )
    with patch("local_daemon.collector.ActivityWatchClient", return_value=MagicMock()):
        collector = ActivityWatchCollector(privacy_filter=PrivacyFilter(policy))

    now = datetime(2026, 1, 15, 14, 0, 0, tzinfo=timezone.utc)
    caplog.set_level(logging.DEBUG)

    # Short event should not leak raw title in logs
    short_ev = AWEvent(
        timestamp=now,
        duration=timedelta(seconds=1),
        data={"app": "Notes", "title": "ULTRA_SENSITIVE_SHORT_TITLE"},
    )
    assert collector._process_aw_event(short_ev, EVENT_TYPE_WINDOW, "dev-1") is None
    assert "ULTRA_SENSITIVE_SHORT_TITLE" not in caplog.text

    # Denied app
    denied_app_ev = AWEvent(
        timestamp=now,
        duration=timedelta(seconds=30),
        data={"app": "1Password", "title": "Master Vault Credentials"},
    )
    assert collector._process_aw_event(denied_app_ev, EVENT_TYPE_WINDOW, "dev-1") is None
    assert "Master Vault Credentials" not in caplog.text

    # Denied domain
    denied_web_ev = AWEvent(
        timestamp=now,
        duration=timedelta(seconds=30),
        data={"app": "Chrome", "title": "Checking Account", "url": "https://login.mybank.com/auth?pin=9999"},
    )
    assert collector._process_aw_event(denied_web_ev, EVENT_TYPE_WEB, "dev-1") is None
    assert "pin=9999" not in caplog.text

    # Allowed web event -> query stripped
    allowed_web_ev = AWEvent(
        timestamp=now,
        duration=timedelta(seconds=45),
        data={
            "app": "Chrome",
            "title": "FastAPI Docs",
            "url": "https://fastapi.tiangolo.com/tutorial/?secret=abc123",
        },
    )
    processed = collector._process_aw_event(allowed_web_ev, EVENT_TYPE_WEB, "dev-1")
    assert processed is not None
    assert processed["data"]["url"] == "https://fastapi.tiangolo.com/tutorial/"
    assert "secret=abc123" not in json.dumps(processed, default=str)

    # AFK event passes through unaffected
    afk_ev = AWEvent(timestamp=now, duration=timedelta(seconds=2), data={"status": "afk"})
    processed_afk = collector._process_aw_event(afk_ev, EVENT_TYPE_AFK, "dev-1")
    assert processed_afk is not None
    assert processed_afk["data"]["app"] == "AFK"


def test_encrypted_cache_at_rest_and_owner_only_permissions(tmp_path, monkeypatch):
    db_file = tmp_path / "local_daemon_cache.sqlite"
    key_file = tmp_path / "local_daemon_cache.sqlite.key"
    monkeypatch.setattr(cache, "DB_PATH", str(db_file))
    monkeypatch.setattr(config, "LOCAL_CACHE_ENCRYPTION_KEY", "")
    monkeypatch.setattr(config, "LOCAL_CACHE_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOCAL_CACHE_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("LOCAL_CACHE_KEY_PATH", raising=False)

    cache.initialize_cache()

    sensitive_title = "Quarterly Budget Review - Confidential"
    sensitive_url = "https://docs.internal.example/budget"
    event = {
        "event_hash": "hash-enc-1",
        "timestamp": datetime(2026, 1, 15, 15, 0, 0, tzinfo=timezone.utc),
        "event_type": EVENT_TYPE_WEB,
        "source": "activitywatch",
        "device_id": "laptop-1",
        "data": {
            "app": "Chrome",
            "title": sensitive_title,
            "url": sensitive_url,
            "duration_seconds": 120.0,
        },
    }
    assert cache.add_event_to_cache(event) is True

    # Verify owner-only permissions (0o600) on SQLite DB and key file
    db_mode = stat.S_IMODE(os.stat(db_file).st_mode)
    key_mode = stat.S_IMODE(os.stat(key_file).st_mode)
    assert db_mode == 0o600
    assert key_mode == 0o600

    # Inspect raw SQLite 'data' column on disk: no plaintext titles or URLs
    conn = sqlite3.connect(str(db_file))
    try:
        raw_data_col = conn.execute("SELECT data FROM event_cache").fetchone()[0]
    finally:
        conn.close()
    assert sensitive_title not in raw_data_col
    assert sensitive_url not in raw_data_col
    assert "Chrome" not in raw_data_col

    # Round-trip decryption via get_batched_events
    batched = cache.get_batched_events(limit=10)
    assert len(batched) == 1
    assert batched[0]["data"]["title"] == sensitive_title
    assert batched[0]["data"]["url"] == sensitive_url


def test_daemon_and_sender_fail_fast_on_placeholder_token(monkeypatch):
    monkeypatch.setattr(config, "SERVER_AUTH_TOKEN", "your_secret_token_here")
    with pytest.raises(ValueError, match="SERVER_AUTH_TOKEN"):
        config.validate_auth_token()

    with pytest.raises(ValueError, match="SERVER_AUTH_TOKEN"):
        sender.send_data_to_server([])

    assert daemon.start_daemon() is False

    # Empty token also rejected
    monkeypatch.setattr(config, "SERVER_AUTH_TOKEN", "")
    with pytest.raises(ValueError, match="SERVER_AUTH_TOKEN"):
        config.validate_auth_token()

    # Valid token passes and attaches Bearer header
    monkeypatch.setattr(config, "SERVER_AUTH_TOKEN", "valid-strong-token-999")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.raise_for_status.return_value = None
    with patch("local_daemon.sender.requests.post", return_value=mock_resp) as mock_post:
        ok = sender.send_data_to_server(
            [
                {
                    "timestamp": "2026-01-15T15:00:00+00:00",
                    "event_type": EVENT_TYPE_WINDOW,
                    "data": {"app": "VSCode", "title": "main.py", "duration_seconds": 60},
                }
            ]
        )
    assert ok is True
    sent_headers = mock_post.call_args.kwargs["headers"]
    assert sent_headers["Authorization"] == "Bearer valid-strong-token-999"
