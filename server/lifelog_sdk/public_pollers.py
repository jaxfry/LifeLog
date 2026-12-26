"""Real pollers that need no OAuth broker: AniList (public) and Steam (API key).

AniList public lists need no credentials at all -- the reference "easy
poller" (§5 item 9). Steam needs the user's own Web API key (BYO by
nature, §4.6); it arrives via ``PollContext.secrets`` and is never logged
or echoed. Both are changed-only: unchanged revisions produce zero
records, so most polls cost no re-ingestion or re-inference (§1.1).
429 is a hard stop for the cycle with Retry-After surfaced (§1.2).

``client`` is injectable for tests (httpx.MockTransport); production
callers pass nothing. ``config.now`` (ISO) overrides the clock for sim.
"""

from datetime import UTC, datetime
from typing import Any

import httpx

from lifelog_sdk.connectors import (
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorRateLimited,
    derive_steam_sessions,
)
from lifelog_sdk.contracts import PollPage, SourceRecord, stable_revision

ANILIST_URL = "https://graphql.anilist.co"
STEAM_BASE = "https://api.steampowered.com"

_ANILIST_QUERY = """
query ($userName: String, $type: MediaType) {
  MediaListCollection(userName: $userName, type: $type) {
    user { id name }
    lists { entries {
      id status progress progressVolumes score repeat notes updatedAt
      startedAt { year month day } completedAt { year month day }
      media { id type title { userPreferred } }
    } }
  }
}
"""


def _now(config: dict[str, Any]) -> datetime:
    raw = config.get("now")
    if raw:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    try:
        return float(raw) if raw else None
    except ValueError:
        return None


def _fuzzy_date(value: dict[str, Any] | None) -> str | None:
    if not value or not value.get("year"):
        return None
    return f"{int(value['year']):04d}-{int(value.get('month') or 1):02d}-{int(value.get('day') or 1):02d}"


def anilist_poll(
    context: dict[str, Any], *, client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Poll a public AniList list. Config: username (required), media_type."""
    config = context.get("config") or {}
    checkpoint = context.get("checkpoint") or {}
    username = str(config.get("username") or "").strip()
    if not username:
        raise ConnectorConfigError("anilist connector requires config.username (public list, no auth)")
    media_type = str(config.get("media_type") or "ANIME").upper()
    if media_type not in ("ANIME", "MANGA"):
        raise ConnectorConfigError("anilist media_type must be ANIME or MANGA")
    observed = _now(config)
    own_client = client is None
    client = client or httpx.Client(timeout=20)
    try:
        response = client.post(ANILIST_URL, json={
            "query": _ANILIST_QUERY,
            "variables": {"userName": username, "type": media_type},
        }, headers={"Accept": "application/json"})
    finally:
        if own_client:
            client.close()
    if response.status_code == 429:
        raise ConnectorRateLimited(_retry_after(response))
    if response.status_code in (401, 403):
        raise ConnectorAuthError("AniList list is private or access was denied; reconnect required")
    if response.status_code != 200:
        raise ConnectorConfigError(f"AniList request failed with HTTP {response.status_code}")
    body = response.json()
    if body.get("errors"):
        messages = "; ".join(str(e.get("message")) for e in body["errors"] if isinstance(e, dict))
        raise ConnectorConfigError(f"AniList error: {messages[:300]}")
    collection = (body.get("data") or {}).get("MediaListCollection") or {}
    user = collection.get("user") or {}
    previous: dict[str, str] = dict(checkpoint.get("revisions") or {})
    revisions: dict[str, str] = {}
    records: list[SourceRecord] = []
    for entry_list in collection.get("lists") or []:
        for entry in entry_list.get("entries") or []:
            media = entry.get("media") or {}
            updated = entry.get("updatedAt")
            occurred = (
                _iso(datetime.fromtimestamp(int(updated), tz=UTC)) if updated else _iso(observed)
            )
            payload = {
                "kind": "list_entry",
                "external_id": f"anilist:entry:{entry.get('id')}",
                "occurred_at": occurred, "observed_at": _iso(observed),
                "user_id": user.get("id"), "username": user.get("name") or username,
                "media_id": media.get("id"),
                "media_title": (media.get("title") or {}).get("userPreferred"),
                "media_type": media.get("type") or media_type,
                "status": entry.get("status"), "progress": entry.get("progress"),
                "progress_volumes": entry.get("progressVolumes"),
                "score": entry.get("score"), "repeat": entry.get("repeat"),
                "notes": entry.get("notes") or None,
                "started_at": _fuzzy_date(entry.get("startedAt")),
                "completed_at": _fuzzy_date(entry.get("completedAt")),
            }
            # Revision over content, not observed_at: unchanged list = no records.
            revision = stable_revision({k: v for k, v in payload.items() if k != "observed_at"})
            revisions[str(entry.get("id"))] = revision
            if previous.get(str(entry.get("id"))) != revision:
                records.append(SourceRecord.replace(
                    payload["external_id"], payload, revision=revision,
                ))
    # Entries that vanished from the list are tombstones, not silent gaps.
    for entry_id in sorted(set(previous) - set(revisions)):
        payload = {
            "kind": "list_entry", "external_id": f"anilist:entry:{entry_id}",
            "occurred_at": _iso(observed), "observed_at": _iso(observed),
            "user_id": user.get("id"), "username": user.get("name") or username,
            "media_type": media_type, "deleted": True,
        }
        records.append(SourceRecord.replace(
            payload["external_id"], payload, revision=stable_revision(payload),
        ))
    return PollPage(
        records=records,
        next_checkpoint={"revisions": revisions, "username": username, "media_type": media_type},
        has_more=False,
    ).model_dump(mode="json")


def steam_poll(
    context: dict[str, Any], *, client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Poll owned/recent games. Config: steamid; secret: steam_api_key.

    Library snapshots are changed-only; play sessions are derived from
    counter deltas against the checkpoint baseline (first poll: none).
    Achievements only for config.achievement_appids (one call per game).
    """
    config = context.get("config") or {}
    secrets = context.get("secrets") or {}
    checkpoint = context.get("checkpoint") or {}
    steamid = str(config.get("steamid") or "").strip()
    if not steamid:
        raise ConnectorConfigError("steam connector requires config.steamid")
    api_key = secrets.get("steam_api_key")
    if not api_key:
        raise ConnectorConfigError(
            "steam connector requires the user's own Web API key in secrets.steam_api_key"
        )
    observed = _now(config)
    own_client = client is None
    client = client or httpx.Client(timeout=20)

    def get(path: str, params: dict[str, Any]) -> dict[str, Any]:
        response = client.get(f"{STEAM_BASE}{path}", params={"key": api_key, **params})
        if response.status_code == 429:
            raise ConnectorRateLimited(_retry_after(response))
        if response.status_code in (401, 403):
            raise ConnectorAuthError("Steam API key rejected or profile private; reconnect required")
        if response.status_code != 200:
            raise ConnectorConfigError(f"Steam request failed with HTTP {response.status_code}")
        return response.json()

    try:
        owned = get("/IPlayerService/GetOwnedGames/v1/", {
            "steamid": steamid, "include_appinfo": 1, "include_played_free_games": 1,
        })
        games = (owned.get("response") or {}).get("games") or []
        library: list[dict[str, Any]] = []
        for game in games:
            last_played = game.get("rtime_last_played")
            library.append({
                "kind": "game_library",
                "external_id": f"steam:library:{game.get('appid')}",
                "occurred_at": _iso(observed), "observed_at": _iso(observed),
                "steamid": steamid, "appid": game.get("appid"),
                "game_name": game.get("name"),
                "playtime_forever_minutes": game.get("playtime_forever"),
                "playtime_2weeks_minutes": game.get("playtime_2weeks"),
                "last_played_at": (
                    _iso(datetime.fromtimestamp(int(last_played), tz=UTC)) if last_played else None
                ),
            })
        previous_revisions: dict[str, str] = dict(checkpoint.get("revisions") or {})
        revisions: dict[str, str] = {}
        records: list[SourceRecord] = []
        for payload in library:
            revision = stable_revision(
                {k: v for k, v in payload.items() if k not in ("observed_at", "occurred_at")}
            )
            revisions[str(payload["appid"])] = revision
            if previous_revisions.get(str(payload["appid"])) != revision:
                records.append(SourceRecord.replace(
                    payload["external_id"], payload, revision=revision,
                ))
        previous_counters: dict[str, int] = {
            str(k): int(v) for k, v in (checkpoint.get("counters") or {}).items()
        }
        last_poll_raw = checkpoint.get("last_poll_at")
        if previous_counters and last_poll_raw:
            window_start = datetime.fromisoformat(str(last_poll_raw).replace("Z", "+00:00"))
            for session in derive_steam_sessions(
                previous_counters, library, window_start=window_start,
                window_end=observed, observed_at=observed, steamid=steamid,
            ):
                records.append(SourceRecord(
                    payload=session, external_key=session["external_id"],
                    external_revision=stable_revision(session), update_policy="append",
                ))
        seen_achievements: set[str] = set(checkpoint.get("achievements_seen") or [])
        for appid in config.get("achievement_appids") or []:
            body = get("/ISteamUserStats/GetPlayerAchievements/v1/", {
                "steamid": steamid, "appid": appid,
            })
            stats = body.get("playerstats") or {}
            for achievement in stats.get("achievements") or []:
                unlock = achievement.get("unlocktime")
                if not achievement.get("achieved") or not unlock:
                    continue
                external_id = f"steam:achievement:{appid}:{achievement.get('apiname')}"
                if external_id in seen_achievements:
                    continue
                seen_achievements.add(external_id)
                payload = {
                    "kind": "achievement", "external_id": external_id,
                    "occurred_at": _iso(datetime.fromtimestamp(int(unlock), tz=UTC)),
                    "observed_at": _iso(observed), "steamid": steamid,
                    "appid": appid, "game_name": stats.get("gameName"),
                    "achievement_api_name": achievement.get("apiname"),
                    "achievement_name": achievement.get("name"),
                }
                records.append(SourceRecord(
                    payload=payload, external_key=external_id,
                    external_revision=stable_revision(payload), update_policy="append",
                ))
    finally:
        if own_client:
            client.close()
    return PollPage(
        records=records,
        next_checkpoint={
            "revisions": revisions,
            "counters": {str(g["appid"]): int(g["playtime_forever_minutes"] or 0) for g in library},
            "last_poll_at": _iso(observed),
            "achievements_seen": sorted(seen_achievements),
        },
        has_more=False,
    ).model_dump(mode="json")
