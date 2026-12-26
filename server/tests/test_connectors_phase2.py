"""Phase-2 connectors: real Gmail/Calendar/Spotify pollers, mock-verified.

All synthetic: httpx.MockTransport stands in for Google/Spotify, the
access token is a fake string, no real credential or network anywhere.
Covers changed-only, tombstones, expired-cursor resync, rate limits,
queue budgets, secret non-echo, and brief/recall flood reuse.
"""

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from lifelog_sdk.connectors import (
    CONNECTOR_SPECS,
    ConnectorAuthError,
    ConnectorRateLimited,
    normalize_connector,
)
from lifelog_sdk.oauth_pollers import calendar_poll, gmail_poll, spotify_poll
from lifelog_sdk.provenance import validate_connector_event

pytestmark = pytest.mark.unit

SELF = "self@example.org"
TOKEN = "fake-access-token-value"
NOW = "2026-12-20T12:00:00Z"


def _ctx(checkpoint=None, **config):
    return {
        "config": {"now": NOW, **config},
        "secrets": {"access_token": TOKEN},
        "checkpoint": checkpoint or {},
    }


def _payloads(page):
    return [record["payload"] for record in page["records"]]


def _events(source, page):
    events = [e for p in _payloads(page) for e in normalize_connector(source, p)]
    for event in events:
        validate_connector_event(event)
    return events


# --- Gmail mock --------------------------------------------------------------

def _b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _gmail_message(message_id, *, sender="Alex R <alex.r@example.org>",
                   subject="lab report", body="did you finish the lab?",
                   labels=("INBOX",), list_id=None, attachment=False,
                   html_body=None, internal_ms=1766224800000):
    headers = [
        {"name": "From", "value": sender},
        {"name": "To", "value": f"Self <{SELF}>"},
        {"name": "Subject", "value": subject},
    ]
    if list_id:
        headers.append({"name": "List-Id", "value": f"Digest <{list_id}>"})
        headers.append({"name": "List-Unsubscribe", "value": "<https://x.example/u>"})
    parts = []
    if html_body:
        parts.append({"mimeType": "text/html", "filename": "",
                      "body": {"data": _b64(html_body), "size": len(html_body)}})
    elif body:
        parts.append({"mimeType": "text/plain", "filename": "",
                      "body": {"data": _b64(body), "size": len(body)}})
    if attachment:
        parts.append({"mimeType": "application/pdf", "filename": "notes.pdf",
                      "body": {"attachmentId": "att-1", "size": 2048}})
    return {
        "id": message_id, "threadId": f"t-{message_id}",
        "labelIds": list(labels), "snippet": "snip",
        "historyId": "900", "internalDate": str(internal_ms),
        "payload": {"mimeType": "multipart/mixed", "headers": headers,
                    "parts": parts},
    }


class FakeGmail:
    def __init__(self, messages, *, history_pages=None, list_pages=None,
                 profile_history="1000", fail=None):
        self.messages = {m["id"]: m for m in messages}
        self.history_pages = list(history_pages or [])
        self.list_pages = list_pages  # list of (ids, next_token)
        self.profile_history = profile_history
        self.fail = fail or {}  # path substring -> (status, body, headers)
        self.requests = []

    def client(self):
        def handler(request):
            url = str(request.url)
            self.requests.append(request)
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
            for needle, (status, body, headers) in self.fail.items():
                if needle in url:
                    return httpx.Response(status, json=body, headers=headers)
            path = urlparse(url).path
            params = parse_qs(urlparse(url).query)
            if path.endswith("/profile"):
                return httpx.Response(200, json={
                    "emailAddress": SELF, "historyId": self.profile_history})
            if path.endswith("/messages"):
                if self.list_pages is not None:
                    token = (params.get("pageToken") or [None])[0]
                    index = int(token) if token else 0
                    ids, next_token = self.list_pages[index]
                else:
                    ids, next_token = list(self.messages), None
                return httpx.Response(200, json={
                    "messages": [{"id": i, "threadId": f"t-{i}"} for i in ids],
                    **({"nextPageToken": next_token} if next_token else {}),
                })
            if "/messages/" in path:
                message_id = path.rsplit("/", 1)[1]
                message = self.messages.get(message_id)
                if message is None:
                    return httpx.Response(404, json={"error": {"code": 404}})
                return httpx.Response(200, json=message)
            if path.endswith("/history"):
                if self.history_pages:
                    return httpx.Response(200, json=self.history_pages.pop(0))
                return httpx.Response(200, json={"historyId": "2000"})
            return httpx.Response(404, json={})
        return httpx.Client(transport=httpx.MockTransport(handler))


def test_gmail_initial_sync_anchors_history_and_normalizes():
    fake = FakeGmail([
        _gmail_message("m1", attachment=True),
        _gmail_message("m2", sender="News <news@bulk.example.org>",
                       subject="Weekly digest", list_id="digest.example.org",
                       html_body="<p>top <b>stories</b></p><script>evil()</script>",
                       labels=("INBOX", "CATEGORY_PROMOTIONS")),
        _gmail_message("m3", sender=f"Self <{SELF}>", subject="re: lab",
                       labels=("SENT",)),
    ])
    page = gmail_poll(_ctx(), client=fake.client())
    assert page["has_more"] is False
    checkpoint = page["next_checkpoint"]
    # Anchored at profile history BEFORE listing; overlap dedupes later.
    assert checkpoint["history_id"] == "1000"
    assert checkpoint["phase"] == "incremental"
    assert checkpoint["self_addresses"] == [SELF]
    events = _events("gmail", page)
    by_id = {e["data"]["external_id"]: e["data"] for e in events}
    assert by_id["gmail:msg:m1"]["authorship"] == "other"
    assert by_id["gmail:msg:m1"]["mentions_user"] is True
    assert by_id["gmail:msg:m1"]["attachments"] == [
        {"filename": "notes.pdf", "mime_type": "application/pdf",
         "size_bytes": 2048}]
    assert by_id["gmail:msg:m2"]["authorship"] == "bot"
    assert by_id["gmail:msg:m2"]["container"]["id"] == "digest.example.org"
    assert "evil" not in by_id["gmail:msg:m2"]["text"]
    assert "stories" in by_id["gmail:msg:m2"]["text"]
    assert by_id["gmail:msg:m3"]["authorship"] == "self"
    assert TOKEN not in json.dumps(page)


def test_gmail_incremental_changed_only_tombstone_and_label_change():
    fake = FakeGmail([_gmail_message("m1"), _gmail_message("m2")])
    page = gmail_poll(_ctx(), client=fake.client())
    checkpoint = page["next_checkpoint"]

    # Nothing changed: zero records, cursor advances.
    page2 = gmail_poll(_ctx(checkpoint), client=fake.client())
    assert page2["records"] == []
    assert page2["next_checkpoint"]["history_id"] == "2000"

    # m1 deleted, m2 label change (refetch shows new labels), m3 added.
    fake.messages["m2"] = _gmail_message("m2", labels=("INBOX", "STARRED"))
    fake.messages["m3"] = _gmail_message("m3", subject="new mail")
    fake.history_pages = [{
        "historyId": "2100",
        "history": [
            {"messagesDeleted": [{"message": {"id": "m1"}}]},
            {"labelsAdded": [{"message": {"id": "m2"}, "labelIds": ["STARRED"]}]},
            {"messagesAdded": [{"message": {"id": "m3"}}]},
        ],
    }]
    page3 = gmail_poll(_ctx(page2["next_checkpoint"]), client=fake.client())
    events = _events("gmail", page3)
    by_id = {e["data"]["external_id"]: e["data"] for e in events}
    assert by_id["gmail:msg:m1"]["deleted"] is True
    # Tombstone keeps the original occurred_at from checkpoint meta.
    assert by_id["gmail:msg:m1"]["occurred_at"].startswith("2025-12-20")
    assert "STARRED" in by_id["gmail:msg:m2"]["labels"]
    assert by_id["gmail:msg:m3"]["subject"] == "new mail"
    assert page3["next_checkpoint"]["history_id"] == "2100"

    # Re-delivery of the same history page emits nothing (revisions).
    fake.history_pages = [{
        "historyId": "2100",
        "history": [
            {"messagesDeleted": [{"message": {"id": "m1"}}]},
            {"messagesAdded": [{"message": {"id": "m3"}}]},
        ],
    }]
    page4 = gmail_poll(_ctx(page3["next_checkpoint"]), client=fake.client())
    assert page4["records"] == []


def test_gmail_history_expired_resyncs_without_reemitting_unchanged():
    fake = FakeGmail([_gmail_message("m1")])
    page = gmail_poll(_ctx(), client=fake.client())
    fake.fail = {"/history": (404, {"error": {"code": 404}}, {})}
    page2 = gmail_poll(_ctx(page["next_checkpoint"]), client=fake.client())
    assert page2["records"] == []  # unchanged mail does not re-emit
    assert page2["next_checkpoint"]["resync_reason"] == "history_expired"
    assert page2["next_checkpoint"]["phase"] == "incremental"


def test_gmail_queue_budget_pages_without_loss_or_dupes():
    fake = FakeGmail([_gmail_message(f"m{i}") for i in range(3)])
    seen = []
    checkpoint = {}
    for _ in range(5):
        page = gmail_poll(_ctx(checkpoint, max_records_per_poll=1),
                          client=fake.client())
        seen.extend(p["external_id"] for p in _payloads(page))
        checkpoint = page["next_checkpoint"]
        if not page["has_more"]:
            break
    assert sorted(seen) == ["gmail:msg:m0", "gmail:msg:m1", "gmail:msg:m2"]
    assert checkpoint["phase"] == "incremental"


def test_gmail_metadata_only_is_s2_and_body_free():
    fake = FakeGmail([_gmail_message("m1")])
    page = gmail_poll(_ctx(metadata_only=True), client=fake.client())
    event = _events("gmail", page)[0]
    assert event["data"]["sensitivity"] == "S2"
    assert not event["data"].get("text")


def test_gmail_errors_rate_limit_auth_and_no_token():
    fake = FakeGmail([], fail={"/profile": (429, {}, {"Retry-After": "42"})})
    with pytest.raises(ConnectorRateLimited) as exc:
        gmail_poll(_ctx(), client=fake.client())
    assert exc.value.retry_after_seconds == 42

    fake = FakeGmail([], fail={"/profile": (403, {"error": {"errors": [
        {"reason": "userRateLimitExceeded"}]}}, {"Retry-After": "7"})})
    with pytest.raises(ConnectorRateLimited) as exc:
        gmail_poll(_ctx(), client=fake.client())
    assert exc.value.retry_after_seconds == 7

    fake = FakeGmail([], fail={"/profile": (401, {"error": {}}, {})})
    with pytest.raises(ConnectorAuthError) as exc:
        gmail_poll(_ctx(), client=fake.client())
    assert TOKEN not in str(exc.value)

    with pytest.raises(ConnectorAuthError, match="not connected"):
        gmail_poll({"config": {}, "secrets": {}, "checkpoint": {}},
                   client=fake.client())


# --- Calendar mock -----------------------------------------------------------

def _cal_event(event_id, *, summary="Physics lecture", status="confirmed",
               organizer=None, attendees=None, start=None, end=None,
               description=None, recurring=None):
    event = {
        "id": event_id, "status": status, "summary": summary,
        "start": start or {"dateTime": "2026-12-20T17:00:00Z",
                           "timeZone": "America/Vancouver"},
        "end": end or {"dateTime": "2026-12-20T18:00:00Z",
                       "timeZone": "America/Vancouver"},
        "organizer": organizer or {"email": "prof@example.org",
                                   "displayName": "Prof"},
        "attendees": attendees if attendees is not None else [
            {"email": SELF, "self": True, "responseStatus": "accepted"}],
    }
    if description:
        event["description"] = description
    if recurring:
        event["recurringEventId"] = recurring
    return event


class FakeCalendar:
    def __init__(self, calendars, events, *, fail=None):
        # calendars: list of calendarList entries; events: cal_id -> list
        # of response bodies consumed in order.
        self.calendars = calendars
        self.events = {k: list(v) for k, v in events.items()}
        self.fail = fail or {}
        self.requests = []

    def client(self):
        def handler(request):
            url = str(request.url)
            self.requests.append(request)
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
            for needle, (status, body, headers) in self.fail.items():
                if needle in url:
                    return httpx.Response(status, json=body, headers=headers)
            path = urlparse(url).path
            if path.endswith("/users/me/calendarList"):
                return httpx.Response(200, json={"items": self.calendars})
            if "/calendars/" in path and path.endswith("/events"):
                calendar_id = path.split("/calendars/")[1].rsplit("/events", 1)[0]
                from urllib.parse import unquote
                calendar_id = unquote(calendar_id)
                bodies = self.events.get(calendar_id) or []
                if bodies:
                    return httpx.Response(200, json=bodies.pop(0))
                return httpx.Response(200, json={"items": [],
                                                 "nextSyncToken": "sync-x"})
            return httpx.Response(404, json={})
        return httpx.Client(transport=httpx.MockTransport(handler))


_MAIN_CAL = {"id": SELF, "summary": "Main", "primary": True, "selected": True,
             "accessRole": "owner", "timeZone": "America/Vancouver"}


def test_calendar_initial_sync_selected_only_and_normalizes():
    fake = FakeCalendar(
        [_MAIN_CAL,
         {"id": "hidden@example.org", "summary": "Hidden", "selected": False,
          "accessRole": "reader", "timeZone": "UTC"},
         {"id": "busy@example.org", "summary": "Partner", "selected": True,
          "accessRole": "freeBusyReader", "timeZone": "UTC"}],
        {
            SELF: [{"items": [
                _cal_event("e1", description="bring notes"),
                _cal_event("e2", summary="Dentist", status="cancelled"),
                _cal_event("e3", summary="Birthday",
                           start={"date": "2026-12-21"},
                           end={"date": "2026-12-22"},
                           organizer={"email": SELF, "self": True},
                           attendees=[]),
            ], "nextSyncToken": "sync-1", "timeZone": "America/Vancouver"}],
            "busy@example.org": [{"items": [
                _cal_event("b1", summary=None, organizer={}, attendees=[]),
            ], "nextSyncToken": "sync-b"}],
        },
    )
    page = calendar_poll(_ctx(), client=fake.client())
    events = _events("calendar", page)
    by_id = {e["data"]["external_id"]: e["data"] for e in events}
    assert f"calendar:{SELF}:e1" in by_id
    assert by_id[f"calendar:{SELF}:e1"]["authorship"] == "other"  # organizer
    assert by_id[f"calendar:{SELF}:e1"]["sensitivity"] == "S3"  # description
    assert by_id[f"calendar:{SELF}:e1"]["rsvp_status"] == "accepted"
    assert by_id[f"calendar:{SELF}:e2"]["deleted"] is True  # cancellation
    birthday = by_id[f"calendar:{SELF}:e3"]
    assert birthday["authorship"] == "self"
    assert birthday["all_day"] is True
    # All-day anchors at calendar-tz midnight (America/Vancouver is
    # UTC-7 in the tz database for Dec 2026), not UTC midnight.
    assert birthday["occurred_at"] == "2026-12-21T07:00:00Z"
    busy = by_id["calendar:busy@example.org:b1"]
    assert busy["free_busy_only"] is True
    assert not busy.get("title")
    assert not any("hidden" in key for key in by_id)
    checkpoint = page["next_checkpoint"]
    assert checkpoint["calendars"][SELF]["sync_token"] == "sync-1"
    assert TOKEN not in json.dumps(page)


def test_calendar_incremental_sync_token_changed_only():
    fake = FakeCalendar([_MAIN_CAL], {SELF: [
        {"items": [_cal_event("e1")], "nextSyncToken": "sync-1"},
        # Incremental: e1 unchanged re-delivery + e2 new.
        {"items": [_cal_event("e1"), _cal_event("e2", summary="Gym")],
         "nextSyncToken": "sync-2"},
    ]})
    page = calendar_poll(_ctx(), client=fake.client())
    assert len(page["records"]) == 1
    page2 = calendar_poll(_ctx(page["next_checkpoint"]), client=fake.client())
    assert [p["external_id"] for p in _payloads(page2)] == [
        f"calendar:{SELF}:e2"]
    assert page2["next_checkpoint"]["calendars"][SELF]["sync_token"] == "sync-2"
    # Incremental request carried syncToken and no timeMin/orderBy.
    params = parse_qs(urlparse(str(fake.requests[-1].url)).query)
    assert params["syncToken"] == ["sync-1"]
    assert "timeMin" not in params and "orderBy" not in params


def test_calendar_sync_expired_resync_tombstones_vanished():
    fake = FakeCalendar([_MAIN_CAL], {SELF: [
        {"items": [_cal_event("e1"), _cal_event("e2", summary="Gym")],
         "nextSyncToken": "sync-1"},
    ]})
    page = calendar_poll(_ctx(), client=fake.client())

    class GoneThenFull(FakeCalendar):
        pass

    fake2 = FakeCalendar([_MAIN_CAL], {SELF: [
        {"items": [_cal_event("e1")], "nextSyncToken": "sync-9"},
    ]})
    original = fake2.client

    def client_with_410():
        calls = {"events": 0}
        inner = original()

        def handler(request):
            if "/events" in str(request.url):
                calls["events"] += 1
                if calls["events"] == 1:
                    return httpx.Response(410, json={"error": {"code": 410}})
            return inner.send(request)
        return httpx.Client(transport=httpx.MockTransport(handler))

    page2 = calendar_poll(_ctx(page["next_checkpoint"]),
                          client=client_with_410())
    events = _events("calendar", page2)
    # e1 unchanged (no re-emit); e2 vanished in window -> tombstone.
    assert len(events) == 1
    assert events[0]["data"]["external_id"] == f"calendar:{SELF}:e2"
    assert events[0]["data"]["deleted"] is True
    state = page2["next_checkpoint"]["calendars"][SELF]
    assert state["resync_reason"] == "sync_token_expired"
    assert state["sync_token"] == "sync-9"


def test_calendar_errors():
    fake = FakeCalendar([], {}, fail={"calendarList": (429, {}, {"Retry-After": "9"})})
    with pytest.raises(ConnectorRateLimited) as exc:
        calendar_poll(_ctx(), client=fake.client())
    assert exc.value.retry_after_seconds == 9
    with pytest.raises(ConnectorAuthError, match="not connected"):
        calendar_poll({"config": {}, "secrets": {}, "checkpoint": {}},
                      client=fake.client())


# --- Spotify mock ------------------------------------------------------------

def _play(track_id, played_at, name=None):
    return {
        "played_at": played_at,
        "track": {"id": track_id, "name": name or f"Song {track_id}",
                  "duration_ms": 180000,
                  "artists": [{"name": "Artist A"}],
                  "album": {"name": "Album"}},
        "context": {"type": "playlist", "uri": "spotify:playlist:p1"},
    }


class FakeSpotify:
    def __init__(self, plays, playlists, *, top=None, fail=None):
        self.plays = plays
        self.playlists = playlists
        self.top = top or {"artists": [], "tracks": []}
        self.fail = fail or {}
        self.requests = []

    def client(self):
        def handler(request):
            url = str(request.url)
            self.requests.append(request)
            assert request.headers["Authorization"] == f"Bearer {TOKEN}"
            for needle, (status, body, headers) in self.fail.items():
                if needle in url:
                    return httpx.Response(status, json=body, headers=headers)
            path = urlparse(url).path
            if path.endswith("/me"):
                return httpx.Response(200, json={"id": "user-1"})
            if path.endswith("/me/player/recently-played"):
                return httpx.Response(200, json={"items": self.plays})
            if path.endswith("/me/playlists"):
                return httpx.Response(200, json={
                    "items": self.playlists, "next": None})
            if path.endswith("/me/top/artists"):
                return httpx.Response(200, json={"items": self.top["artists"]})
            if path.endswith("/me/top/tracks"):
                return httpx.Response(200, json={"items": self.top["tracks"]})
            return httpx.Response(404, json={})
        return httpx.Client(transport=httpx.MockTransport(handler))


_PLAYLIST = {"id": "p1", "name": "focus", "snapshot_id": "snap-1",
             "owner": {"id": "user-1", "display_name": "Self"},
             "tracks": {"total": 42}}


def test_spotify_plays_playlists_changed_only_and_tombstone():
    fake = FakeSpotify(
        [_play("t2", "2026-12-20T11:00:00Z"),
         _play("t1", "2026-12-20T10:00:00Z")],
        [_PLAYLIST,
         {"id": "p2", "name": "theirs", "snapshot_id": "snap-9",
          "owner": {"id": "other-1", "display_name": "Other"},
          "tracks": {"total": 3}}],
    )
    page = spotify_poll(_ctx(), client=fake.client())
    events = _events("spotify", page)
    plays = [e["data"] for e in events if e["type"] == "media.play.observed.v1"]
    assert len(plays) == 2
    assert plays[0]["artist_name"] == "Artist A"
    playlists = {e["data"]["external_id"]: e["data"] for e in events
                 if e["type"] == "media.playlist.observed.v1"}
    assert playlists["spotify:playlist:p1"]["authorship"] == "self"
    assert playlists["spotify:playlist:p2"]["authorship"] == "other"
    checkpoint = page["next_checkpoint"]
    assert checkpoint["after_ms"] == int(
        datetime(2026, 12, 20, 11, tzinfo=UTC).timestamp() * 1000)
    assert TOKEN not in json.dumps(page)

    # Same window re-polled: cursor + seen-set + snapshot revisions
    # mean zero records.
    page2 = spotify_poll(_ctx(checkpoint), client=fake.client())
    assert page2["records"] == []
    params = parse_qs(urlparse(str(fake.requests[-2].url)).query)
    assert params["after"] == [str(checkpoint["after_ms"])]

    # Playlist changes + p2 vanishes -> update + tombstone.
    fake.plays = []
    fake.playlists = [{**_PLAYLIST, "snapshot_id": "snap-2",
                       "tracks": {"total": 43}}]
    page3 = spotify_poll(_ctx(page2["next_checkpoint"]), client=fake.client())
    events3 = _events("spotify", page3)
    by_id = {e["data"]["external_id"]: e["data"] for e in events3}
    assert by_id["spotify:playlist:p1"]["track_count"] == 43
    assert by_id["spotify:playlist:p2"]["deleted"] is True


def test_spotify_window_loss_flagged_not_hidden():
    base = datetime(2026, 12, 20, 10, tzinfo=UTC)
    plays = [_play(f"t{i}", (base + timedelta(minutes=i)).isoformat()
                   .replace("+00:00", "Z")) for i in range(50)]
    checkpoint = {"self_id": "user-1",
                  "after_ms": int((base - timedelta(days=2)).timestamp() * 1000),
                  "seen_play_ids": []}
    fake = FakeSpotify(plays, [])
    page = spotify_poll(_ctx(checkpoint, include_playlists=False),
                        client=fake.client())
    assert len(page["records"]) == 50
    loss = page["next_checkpoint"]["window_loss_possible"]
    assert loss["cursor_ms"] == checkpoint["after_ms"]
    assert loss["oldest_returned_ms"] > loss["cursor_ms"]


def test_spotify_top_snapshot_opt_in_changed_only():
    fake = FakeSpotify([], [], top={
        "artists": [{"id": "a1", "name": "Artist A"}],
        "tracks": [{"id": "t1", "name": "Song t1"}],
    })
    page = spotify_poll(_ctx(include_top=True, include_playlists=False),
                        client=fake.client())
    events = _events("spotify", page)
    assert events[0]["type"] == "media.top_snapshot.observed.v1"
    page2 = spotify_poll(
        _ctx(page["next_checkpoint"], include_top=True,
             include_playlists=False), client=fake.client())
    assert page2["records"] == []


def test_spotify_errors():
    fake = FakeSpotify([], [], fail={"/me": (429, {}, {"Retry-After": "3"})})
    with pytest.raises(ConnectorRateLimited) as exc:
        spotify_poll(_ctx(), client=fake.client())
    assert exc.value.retry_after_seconds == 3
    fake = FakeSpotify([], [], fail={"/me": (401, {}, {})})
    with pytest.raises(ConnectorAuthError) as exc:
        spotify_poll(_ctx(), client=fake.client())
    assert TOKEN not in str(exc.value)
    with pytest.raises(ConnectorAuthError, match="not connected"):
        spotify_poll({"config": {}, "secrets": {}, "checkpoint": {}},
                     client=fake.client())


# --- Extension wiring --------------------------------------------------------

@pytest.mark.asyncio
async def test_extension_pollers_real_sim_and_no_token():
    from app.loader.runner import run_poller

    for extension_id in ("com.lifelog.gmail", "com.lifelog.calendar",
                         "com.lifelog.spotify"):
        # No token, no sim: visible reconnect error, never synthetic data.
        with pytest.raises(ConnectorAuthError):
            await run_poller(extension_id, {
                "config": {}, "checkpoint": {}, "secrets": {}})
        page = await run_poller(extension_id, {
            "config": {"sim_mode": True, "volume": 5},
            "checkpoint": {}, "secrets": {}})
        assert page.records
    for source in ("gmail", "calendar", "spotify"):
        assert CONNECTOR_SPECS[source]["real_poller"] is True


def test_manifests_declare_real_pollers():
    import pathlib

    from app.loader.contracts import validate_extension_manifest

    root = pathlib.Path(__file__).resolve().parents[1] / "extensions"
    for extension_id in ("com.lifelog.gmail", "com.lifelog.calendar",
                         "com.lifelog.spotify"):
        manifest = json.loads(
            (root / extension_id / "manifest.json").read_text())
        validate_extension_manifest(manifest)
        assert manifest["real_poller"] is True
        assert manifest["fake_available"] is True
        assert manifest["oauth"]["byo_client_id"] is True
        assert "scheduler_cron" not in manifest  # cadence hint only


# --- Brief / recall flood reuse ----------------------------------------------

def _row(event, start):
    return SimpleNamespace(
        id=uuid.uuid4(), event_type=event["type"], data=event["data"],
        start_time=start, end_time=None)


def _connector_rows():
    from lifelog_sdk.fakes import fake_poll

    rows = []
    base = datetime(2026, 12, 20, 8, tzinfo=UTC).replace(tzinfo=None)
    for source in ("gmail", "spotify"):
        page = fake_poll(source, {"config": {"seed": 7, "page_size": 10000},
                                  "checkpoint": {}})
        for record in page["records"]:
            for event in normalize_connector(source, record["payload"]):
                start = datetime.fromisoformat(
                    event["data"]["start_time"].replace("Z", "+00:00")
                ).replace(tzinfo=None)
                rows.append(_row(event, start or base))
    return rows


def test_connector_activity_digests_flood_keeps_signal_no_bodies():
    from app.services.flood_reader import connector_activity

    rows = _connector_rows()
    activity = connector_activity(rows)
    assert activity is not None
    assert activity["window_events"] == len(rows)
    assert activity["digested_events"] > 0
    assert activity["reader_events"] < activity["window_events"]
    assert activity["headlines"]
    assert all(d["text_included"] is False for d in activity["digests"])
    blob = json.dumps(activity)
    # No message bodies/snippets ride into the ambient summary.
    assert "body_text" not in blob and '"text"' not in blob
    assert connector_activity([]) is None


def test_timeline_bundle_flood_selects_connector_events():
    from app.services.timeline import _build_evidence_bundle

    rows = _connector_rows()
    text, evidence_map = _build_evidence_bundle(rows)
    assert "flood digest" in text
    # Digested stranger bodies never reach the timeline prompt, and
    # passthrough labels are headlines, not raw data dumps.
    assert "external_id" not in text
    assert "identity_keys" not in text
    assert evidence_map


@pytest.mark.asyncio
@pytest.mark.integration
async def test_brief_connector_activity_and_calendar_today(session, mock_user):
    from app.models.client_grants import ClientAccessGrant
    from app.models.ingest import Event, RawLog
    from app.services.mcp_server import compile_context_brief

    now = datetime(2026, 12, 20, 12, 0)  # naive UTC
    rows = _connector_rows()
    # Shift fake events into the brief's 24h window ending at `now`.
    for index, row in enumerate(rows):
        start = now - timedelta(hours=3) + timedelta(minutes=index)
        log = RawLog(device_id="source:test", extension_id="com.lifelog.gmail",
                     payload={}, payload_hash=uuid.uuid4().hex)
        session.add(log)
        await session.flush()
        data = dict(row.data)
        data["occurred_at"] = start.isoformat() + "Z"
        data["start_time"] = start.isoformat() + "Z"
        data["observed_at"] = start.isoformat() + "Z"
        session.add(Event(
            owner_user_id=mock_user.id, source_log_id=log.id,
            event_type=row.event_type, start_time=start, data=data))
    # A connector calendar event today + a cancelled one that must not brief.
    for title, deleted in (("Physics lecture", False), ("Cancelled thing", True)):
        log = RawLog(device_id="source:test",
                     extension_id="com.lifelog.calendar",
                     payload={}, payload_hash=uuid.uuid4().hex)
        session.add(log)
        await session.flush()
        start = now + timedelta(hours=2)
        session.add(Event(
            owner_user_id=mock_user.id, source_log_id=log.id,
            event_type="time.event.observed.v1", start_time=start,
            end_time=start + timedelta(hours=1),
            data={"title": title, "status": "cancelled" if deleted else "confirmed",
                  "deleted": deleted, "all_day": False}))
    grant = ClientAccessGrant(
        owner_user_id=mock_user.id, name="Solace", token_prefix="llg_x",
        token_hash=uuid.uuid4().hex, capabilities=["read"],
        scope_all_areas=True, area_ids=[])
    session.add(grant)
    await session.commit()

    brief = await compile_context_brief(session, grant, max_chars=20000, now=now)
    assert brief["connector_activity"] is not None
    assert brief["connector_activity"]["digested_events"] > 0
    assert brief["connector_digests"]
    assert all(d["text_included"] is False for d in brief["connector_digests"])
    titles = [entry["title"] for entry in brief["calendar_today"]]
    assert "Physics lecture" in titles
    assert "Cancelled thing" not in titles
