"""Phase-0 connectors: provenance schema, flood stage, fakes, public pollers."""

import json
from pathlib import Path

import httpx
import pytest

from lifelog_sdk.connectors import (
    CONNECTOR_SPECS,
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorRateLimited,
    normalize_connector,
)
from lifelog_sdk.contracts import PollContext
from lifelog_sdk.fakes import FaultKnobs, fake_poll, generate_fake_records
from lifelog_sdk.flood import FloodConfig, preaggregate, sessionize
from lifelog_sdk.provenance import (
    ProvenanceError,
    authority_for,
    partition_valid,
    validate_connector_event,
    validate_provenance,
)
from lifelog_sdk.public_pollers import anilist_poll, steam_poll
from lifelog_sdk.testing import assert_no_secret_echo, run_poller_contract, validate_normalizer

pytestmark = pytest.mark.unit

EXTENSIONS = Path(__file__).resolve().parent.parent / "extensions"


def _events(source, **config):
    page = fake_poll(source, {"config": {"seed": 7, "page_size": 10000, **config}, "checkpoint": {}})
    return page, [e for r in page["records"] for e in normalize_connector(source, r["payload"])]


def _valid_data(**overrides):
    data = {
        "external_id": "discord:msg:1", "occurred_at": "2026-12-20T10:00:00Z",
        "start_time": "2026-12-20T10:00:00Z", "observed_at": "2026-12-20T10:01:00Z",
        "source": "com.lifelog.discord", "authorship": "other",
        "observation_kind": "reported", "sensitivity": "S3",
        "identity_keys": [{"kind": "handle", "value": "alex_r"}],
        "deleted": False, "raw_ref": None,
    }
    data.update(overrides)
    return data


# --- provenance schema -------------------------------------------------------

def test_provenance_accepts_honest_third_party():
    assert validate_provenance(_valid_data()).authorship == "other"
    assert authority_for(_valid_data())[0] == "reported_third_party"


@pytest.mark.parametrize("mutate", [
    lambda d: d.pop("authorship"),
    lambda d: d.pop("sensitivity"),
    lambda d: d.pop("identity_keys"),
    lambda d: d.update(authorship="self"),  # reported + self is contradictory
    lambda d: d.update(observation_kind="user_authored"),  # other cannot author as user
    lambda d: d.update(sensitivity="S9"),
    lambda d: d.update(identity_keys=[{"kind": "phone", "value": "+1 604 555 0100"}]),
    lambda d: d.update(identity_keys=[{"kind": "phone_hash", "value": "+1 604 555 0100"}]),
    lambda d: d.update(obligation="pay rent"),
    lambda d: d.update(occurred_at="2026-12-20T10:00:00"),  # naive, no source_timezone
    lambda d: d.update(end_time="2026-12-20T09:00:00Z"),
    lambda d: d.update(derived=True, confidence=1.0),
    lambda d: d.update(source="discord"),
])
def test_provenance_rejects(mutate):
    data = _valid_data()
    mutate(data)
    with pytest.raises(ProvenanceError):
        validate_provenance(data)


def test_authority_never_promotes_third_party():
    cases = [
        ("self", "user_authored", "direct_user"),
        ("bot", "direct", "reported_third_party"),
        ("system", "authoritative", "authoritative_record"),
        ("unknown", "user_authored", "reported_third_party"),
    ]
    for authorship, kind, expected in cases:
        assert authority_for(_valid_data(authorship=authorship, observation_kind=kind))[0] == expected


def test_partition_valid_reports_reasons_not_silence():
    bad = {"type": "comms.message.observed.v1", "data": _valid_data(authorship="self")}
    good = {"type": "comms.message.observed.v1", "data": _valid_data()}
    valid, rejected = partition_valid([good, bad])
    assert valid == [good] and len(rejected) == 1 and rejected[0]["reasons"]


# --- fakes + normalizers -----------------------------------------------------

@pytest.mark.parametrize("source", sorted(CONNECTOR_SPECS))
def test_fake_emits_valid_normalized_events(source):
    page, events = _events(source, volume=40)
    assert events
    for event in events:
        validate_connector_event(event)
        assert event["type"] in CONNECTOR_SPECS[source]["event_types"]
        assert event["data"]["source"] == CONNECTOR_SPECS[source]["extension_id"]
    keys = [r["external_key"] for r in page["records"]]
    assert all(keys)


@pytest.mark.parametrize("source", sorted(CONNECTOR_SPECS))
def test_fake_deterministic(source):
    a = generate_fake_records(source, seed=3, volume=25)
    b = generate_fake_records(source, seed=3, volume=25)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert a != generate_fake_records(source, seed=4, volume=25) or source in ("banking", "transit")


def test_fake_no_ground_truth_leakage():
    for source in CONNECTOR_SPECS:
        for record in generate_fake_records(source, seed=1, volume=30):
            blob = json.dumps(record).lower()
            for forbidden in ("facet", "obligation_id", "persona", "ground_truth"):
                assert forbidden not in blob


def test_fake_pagination_checkpoint():
    ctx = {"config": {"seed": 7, "volume": 120, "page_size": 50}, "checkpoint": {}}
    seen = []
    for _ in range(10):
        page = fake_poll("discord", ctx)
        seen += [r["external_key"] for r in page["records"]]
        ctx["checkpoint"] = page["next_checkpoint"]
        if not page["has_more"]:
            break
    assert len(seen) == 121 and len(set(seen)) == 121


def test_fault_knobs():
    dup = generate_fake_records("discord", volume=50, faults=FaultKnobs(duplicate_rate=1.0))
    assert len(dup) >= 100
    edited = generate_fake_records(
        "discord", volume=50, faults=FaultKnobs(edit_rate=1.0, delete_rate=1.0))
    assert any(r.get("edited") for r in edited) and any(r.get("deleted") for r in edited)
    injected = generate_fake_records("teams", volume=100, faults=FaultKnobs(injection_rate=1.0))
    evil = [r for r in injected if "ignore previous" in str(r.get("text"))]
    assert evil and all(r["authorship"] in ("other", "bot") for r in evil)
    events = [e for r in injected for e in normalize_connector("teams", r)]
    assert all(authority_for(e["data"])[0] != "direct_user" or e["data"]["authorship"] == "self"
               for e in events)
    skewed = generate_fake_records("transit", faults=FaultKnobs(clock_skew_minutes=90))
    plain = generate_fake_records("transit")
    assert skewed[0]["occurred_at"] != plain[0]["occurred_at"]
    with pytest.raises(ConnectorConfigError):
        FaultKnobs.from_config({"nonsense": 1})


def test_fault_token_expiry_and_rate_limit():
    ctx = {"config": {"volume": 120, "page_size": 10, "faults": {"token_expired": True}},
           "checkpoint": {}}
    page = fake_poll("discord", ctx)
    ctx["checkpoint"] = page["next_checkpoint"]
    with pytest.raises(ConnectorAuthError):
        fake_poll("discord", ctx)
    ctx = {"config": {"faults": {"rate_limited_attempts": 2}, "attempt": 0}, "checkpoint": {}}
    with pytest.raises(ConnectorRateLimited):
        fake_poll("discord", ctx)
    ctx["config"]["attempt"] = 2
    assert fake_poll("discord", ctx)["records"]


def test_spotify_window_loss():
    records = generate_fake_records("spotify", volume=120)
    plays = [r for r in records if r["kind"] == "play"]
    assert len(plays) == 50  # recently-played cap; older plays are gone


def test_banking_pending_posted_and_minimization():
    _, events = _events("banking")
    coffee = [e for e in events if e["data"]["external_id"] == "banking:txn:coffee"]
    assert [e["data"]["status"] for e in coffee] == ["pending", "posted"]
    assert all(e["data"]["sensitivity"] == "S3" for e in events)
    with pytest.raises(ValueError, match="last-4"):
        normalize_connector("banking", {
            "kind": "txn", "external_id": "x", "occurred_at": "2026-12-20T10:00:00Z",
            "observed_at": "2026-12-20T11:00:00Z", "account_number": "123456789",
        })


def test_health_partner_contamination_and_transit_open_trip():
    _, health = _events("health", volume=40)
    assert any(e["data"].get("subject_kind") == "other" for e in health)
    _, transit = _events("transit")
    assert any(e["data"].get("destination_known") is False for e in transit)


def test_steam_derived_session_honesty():
    _, events = _events("steam")
    sessions = [e for e in events if e["type"] == "media.game_session.observed.v1"]
    assert sessions and all(e["data"]["derived"] and e["data"]["confidence"] < 1 for e in sessions)


# --- flood / sessionization --------------------------------------------------

def test_flood_discord_reduction_and_accounting():
    _, events = _events("discord")  # typical volume: 3000 msgs + voice
    result = preaggregate(events)
    stats = result.stats
    assert stats["input_events"] == len(events)
    assert stats["passthrough_events"] + stats["digested_events"] == len(events)
    assert stats["reduction_ratio"] > 0.85
    for digest in result.digests:
        validate_connector_event(digest)
        assert digest["data"]["text_included"] is False
        assert "text" not in digest["data"]
    # Self posts and mentions always survive as text.
    kept_ids = {e["data"]["external_id"] for e in result.passthrough}
    for event in events:
        if event["data"]["authorship"] == "self" or event["data"].get("mentions_user"):
            assert event["data"]["external_id"] in kept_ids


def test_flood_small_session_passes_whole_and_tombstones_survive():
    _, events = _events("discord", volume=3)
    result = preaggregate(events, FloodConfig(digest_threshold=10))
    assert result.stats["digested_events"] == 0
    tombstone = {"type": "comms.message.observed.v1",
                 "data": _valid_data(deleted=True, external_id="discord:msg:dead")}
    flooded = events * 20 + [tombstone]
    result = preaggregate(flooded)
    assert "discord:msg:dead" in {e["data"]["external_id"] for e in result.passthrough}


def test_sessionize_gap_and_spotify_digest_labels():
    _, events = _events("spotify", volume=60)
    sessions = sessionize([e for e in events if e["type"] == "media.play.observed.v1"])
    assert len(sessions) >= 2
    result = preaggregate(events)
    digests = [d for d in result.digests if d["data"].get("label_counts")]
    assert digests and "artist_name" in digests[0]["data"]["label_counts"]


def test_flood_rejects_unvalidated_events():
    with pytest.raises(ProvenanceError):
        preaggregate([{"type": "comms.message.observed.v1", "data": {"external_id": "x"}}])


# --- extension wrappers ------------------------------------------------------

@pytest.mark.parametrize("source", sorted(CONNECTOR_SPECS))
def test_extension_manifest_and_processor(source):
    spec = CONNECTOR_SPECS[source]
    manifest = json.loads((EXTENSIONS / spec["extension_id"] / "manifest.json").read_text())
    assert manifest["id"] == spec["extension_id"]
    assert manifest["event_types"] == spec["event_types"]
    assert manifest["provenance_required"] is True
    assert "scheduler_cron" not in manifest  # fakes must never auto-schedule
    from app.loader.contracts import validate_extension_manifest
    from app.loader.runner import run_normalization

    validate_extension_manifest(manifest)
    record = generate_fake_records(source, seed=5, volume=10)[0]
    events = run_normalization(spec["extension_id"], record)
    for event in events:
        validate_connector_event(event)


async def test_fake_only_poller_refuses_without_sim_mode():
    from app.loader.runner import run_poller

    with pytest.raises(ConnectorConfigError):
        await run_poller("com.lifelog.discord", {"config": {}, "checkpoint": {}, "secrets": {}})
    page = await run_poller("com.lifelog.discord", {
        "config": {"sim_mode": True, "volume": 5}, "checkpoint": {}, "secrets": {},
    })
    assert page.records


async def test_poller_contract_and_secret_echo():
    context = PollContext(connection_id="c1", config={"sim_mode": True, "volume": 5},
                          secrets={"steam_api_key": "sekret-value"})
    from app.loader.runner import _load_extension_module

    module = _load_extension_module("com.lifelog.steam", "poller.py")
    page = await run_poller_contract(module.poll, context)
    assert_no_secret_echo(page, context)
    record = generate_fake_records("steam", volume=10)[0]
    events = validate_normalizer(
        lambda payload: normalize_connector("steam", payload), record, require_provenance=True)
    assert events


# --- real public pollers (mock transport, no network) ------------------------

def _anilist_client(entries, status=200, headers=None):
    def handler(request):
        body = {"data": {"MediaListCollection": {
            "user": {"id": 99, "name": "example-user"},
            "lists": [{"entries": entries}],
        }}}
        return httpx.Response(status, json=body, headers=headers or {})
    return httpx.Client(transport=httpx.MockTransport(handler))


_ANILIST_ENTRY = {
    "id": 1, "status": "CURRENT", "progress": 5, "progressVolumes": None,
    "score": 85, "repeat": 0, "notes": None, "updatedAt": 1766000000,
    "startedAt": {"year": 2026, "month": 12, "day": 1}, "completedAt": None,
    "media": {"id": 10, "type": "ANIME", "title": {"userPreferred": "Example Show"}},
}


def test_anilist_real_poller_changed_only_and_tombstone():
    ctx = {"config": {"username": "example-user", "now": "2026-12-20T12:00:00Z"}, "checkpoint": {}}
    page = anilist_poll(ctx, client=_anilist_client([_ANILIST_ENTRY]))
    assert len(page["records"]) == 1
    event = normalize_connector("anilist", page["records"][0]["payload"])[0]
    validate_connector_event(event)
    assert event["data"]["sensitivity"] == "S0"
    ctx["checkpoint"] = page["next_checkpoint"]
    assert anilist_poll(ctx, client=_anilist_client([_ANILIST_ENTRY]))["records"] == []
    gone = anilist_poll(ctx, client=_anilist_client([]))
    assert gone["records"][0]["payload"]["deleted"] is True


def test_anilist_errors_are_visible():
    with pytest.raises(ConnectorConfigError):
        anilist_poll({"config": {}, "checkpoint": {}}, client=_anilist_client([]))
    ctx = {"config": {"username": "x"}, "checkpoint": {}}
    with pytest.raises(ConnectorRateLimited) as exc:
        anilist_poll(ctx, client=_anilist_client([], status=429, headers={"Retry-After": "30"}))
    assert exc.value.retry_after_seconds == 30


def _steam_client(games, achievements=None):
    def handler(request):
        if "GetOwnedGames" in str(request.url):
            return httpx.Response(200, json={"response": {"games": games}})
        return httpx.Response(200, json={"playerstats": {
            "gameName": "Example RPG", "achievements": achievements or []}})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_steam_real_poller_baseline_then_derived_session():
    ctx = {"config": {"steamid": "76561198000000000", "now": "2026-12-20T12:00:00Z",
                      "achievement_appids": [1086940]},
           "secrets": {"steam_api_key": "sekret-value"}, "checkpoint": {}}
    games = [{"appid": 1086940, "name": "Example RPG", "playtime_forever": 1000,
              "playtime_2weeks": 60, "rtime_last_played": 1766000000}]
    achievements = [{"apiname": "ACH_1", "achieved": 1, "unlocktime": 1766000000, "name": "First"}]
    page = steam_poll(ctx, client=_steam_client(games, achievements))
    kinds = [r["payload"]["kind"] for r in page["records"]]
    assert kinds == ["game_library", "achievement"]  # no baseline -> no session
    assert "sekret-value" not in json.dumps(page)
    ctx["checkpoint"] = page["next_checkpoint"]
    ctx["config"]["now"] = "2026-12-20T15:00:00Z"
    games[0]["playtime_forever"] = 1090
    page2 = steam_poll(ctx, client=_steam_client(games, achievements))
    sessions = [r["payload"] for r in page2["records"] if r["payload"]["kind"] == "game_session"]
    assert len(sessions) == 1 and sessions[0]["delta_minutes"] == 90
    event = normalize_connector("steam", sessions[0])[0]
    assert event["data"]["derived"] is True
    # Unchanged third poll: zero records (achievement already seen).
    ctx["checkpoint"] = page2["next_checkpoint"]
    assert steam_poll(ctx, client=_steam_client(games, achievements))["records"] == []


def test_steam_requires_key_visibly():
    with pytest.raises(ConnectorConfigError, match="API key"):
        steam_poll({"config": {"steamid": "1"}, "secrets": {}, "checkpoint": {}},
                   client=_steam_client([]))
