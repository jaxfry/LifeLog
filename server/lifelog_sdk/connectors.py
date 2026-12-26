"""Normalized-event contracts + normalizers for the phase-0 connectors.

One normalizer per source, shared by the sim fake, the file-import
processor, and (where it exists) the real poller, so ground truth written
against these contract names survives swapping implementations
(connectors-design §1.5, §3). Payloads are *source-shaped* dicts with a
``kind`` discriminator; pollers minimize at acquisition (§1.3) and the
normalizer stamps provenance honestly and validates it before returning --
a record that cannot state authorship/sensitivity is dropped by raising
:class:`~lifelog_sdk.provenance.ProvenanceError`, never defaulted.

Connectors emit observations only: no obligations, commitments,
preferences, or facet labels (enforced in provenance validation).
"""

import html
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from lifelog_sdk.provenance import validate_connector_event


class ConnectorConfigError(ValueError):
    """Visible misconfiguration (missing username/key/sim flag). Never silent-empty."""


class ConnectorAuthError(RuntimeError):
    """Token expired/revoked: connection must surface a reconnect prompt (§1.2)."""


class ConnectorRateLimited(RuntimeError):
    """429 is a hard stop for this poll cycle; honor Retry-After (§1.2)."""

    def __init__(self, retry_after_seconds: float | None = None) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"rate limited; retry after {retry_after_seconds}s")

# source key -> (extension id, event types, fake-only?)
CONNECTOR_SPECS: dict[str, dict[str, Any]] = {
    "spotify": {
        "extension_id": "com.lifelog.spotify",
        "event_types": [
            "media.play.observed.v1",
            "media.playlist.observed.v1",
            "media.top_snapshot.observed.v1",
            "media.episode.observed.v1",
        ],
        "real_poller": True,  # broker token -> oauth_pollers.spotify_poll (mock-verified)
    },
    "teams": {
        "extension_id": "com.lifelog.teams",
        "event_types": ["comms.message.observed.v1", "comms.conversation.observed.v1",
                        "comms.transcript.observed.v1"],
        "real_poller": False,  # admin-consent blocked for most tenants (§4.3)
    },
    "discord": {
        "extension_id": "com.lifelog.discord",
        "event_types": ["comms.message.observed.v1", "comms.voice_session.observed.v1",
                        "comms.reaction.observed.v1"],
        "real_poller": False,  # bot-in-own-guilds only; never a user token (§4.5)
    },
    "banking": {
        "extension_id": "com.lifelog.banking",
        "event_types": [
            "finance.txn.observed.v1",
            "finance.balance.observed.v1",
            "finance.account.observed.v1",
        ],
        "real_poller": False,  # file import first; no CA consumer API yet (§4.7)
    },
    "transit": {
        "extension_id": "com.lifelog.transit",
        "event_types": ["mobility.trip.observed.v1", "mobility.pass.observed.v1",
                        "mobility.fare_adjustment.observed.v1"],
        "real_poller": False,  # Compass CSV import is the API (§4.8)
    },
    "health": {
        "extension_id": "com.lifelog.health",
        "event_types": [
            "health.sleep.observed.v1",
            "health.workout.observed.v1",
            "health.measurement.observed.v1",
            "health.medication.observed.v1",
        ],
        "real_poller": False,  # HealthKit/Health Connect are on-device (§4.9)
    },
    "anilist": {
        "extension_id": "com.lifelog.anilist",
        "event_types": ["media.list_entry.observed.v1", "media.activity.observed.v1"],
        "real_poller": True,  # public lists need no auth (§4/§5 item 9)
    },
    "steam": {
        "extension_id": "com.lifelog.steam",
        "event_types": [
            "media.game_library.observed.v1",
            "media.game_session.observed.v1",
            "media.achievement.observed.v1",
        ],
        "real_poller": True,  # user-generated Web API key (§4.6)
    },
    "gmail": {
        "extension_id": "com.lifelog.gmail",
        "event_types": ["comms.email.observed.v1", "comms.email_thread.observed.v1"],
        "real_poller": True,  # broker token -> oauth_pollers.gmail_poll (mock-verified)
    },
    "calendar": {
        "extension_id": "com.lifelog.calendar",
        "event_types": ["time.event.observed.v1"],
        "real_poller": True,  # broker token -> oauth_pollers.calendar_poll (mock-verified)
    },
}

CONNECTOR_EVENT_TYPES = frozenset(
    event_type for spec in CONNECTOR_SPECS.values() for event_type in spec["event_types"]
) | {"comms.activity_digest.observed.v1", "connector.activity_digest.observed.v1"}


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def _event(
    event_type: str,
    *,
    source: str,
    external_id: str,
    occurred_at: Any,
    observed_at: Any,
    authorship: str,
    observation_kind: str,
    sensitivity: str,
    identity_keys: list[dict[str, str]] | None = None,
    end_time: Any = None,
    deleted: bool = False,
    raw_ref: str | None = None,
    source_timezone: str | None = None,
    derived: bool = False,
    confidence: float | None = None,
    subject_kind: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    # Integration-12 (BP x BO): subject_kind is not authorship. A system
    # observation of the owner's own account (play, txn, trip) is about
    # self; a bot/other message is about other; unstated stays unknown
    # so BO's packet quarantines it instead of egressing as self.
    # Callers state subject_kind explicitly for system observations.
    if subject_kind is None:
        subject_kind = {"self": "self", "other": "other",
                        "bot": "other"}.get(authorship, "unknown")
    if subject_kind not in {"self", "other", "unknown"}:
        subject_kind = "unknown"
    # Provenance/attribution fields can never ride in via **fields.
    for reserved in ("authorship", "observation_kind", "sensitivity",
                     "actor_kind", "subject_kind", "identity_keys"):
        fields.pop(reserved, None)
    data: dict[str, Any] = {
        "external_id": str(external_id),
        "occurred_at": _iso(occurred_at),
        # process_log derives Event.start_time from start_time; keep both.
        "start_time": _iso(occurred_at),
        "observed_at": _iso(observed_at),
        "source": source,
        "authorship": authorship,
        "observation_kind": observation_kind,
        "sensitivity": sensitivity,
        "identity_keys": identity_keys or [],
        "deleted": bool(deleted),
        "raw_ref": raw_ref,
        # Downstream attribution (app.workers.process._attribution): stated,
        # never assumed owner.
        "actor_kind": {"self": "owner", "other": "other", "bot": "other"}.get(authorship, "unknown"),
        "subject_kind": subject_kind,
    }
    if end_time is not None:
        data["end_time"] = _iso(end_time)
    if source_timezone:
        data["source_timezone"] = source_timezone
    if derived:
        data["derived"] = True
        data["confidence"] = confidence
    data.update({k: v for k, v in fields.items() if v is not None})
    event = {"type": event_type, "data": data}
    validate_connector_event(event)
    return event


def _keys(*pairs: tuple[str, Any]) -> list[dict[str, str]]:
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for kind, value in pairs:
        if value is None or str(value) == "" or (kind, str(value)) in seen:
            continue
        seen.add((kind, str(value)))
        out.append({"kind": kind, "value": str(value)})
    return out


def _records(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("records"), list):
        return [r for r in payload["records"] if isinstance(r, dict)]
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    return [payload] if isinstance(payload, dict) else []


def _message_event(source: str, rec: dict[str, Any], *, container_kind: str) -> dict[str, Any]:
    authorship = str(rec.get("authorship") or "unknown")
    kind = "user_authored" if authorship == "self" else "reported"
    author = rec.get("author") or {}
    keys = _keys(
        ("upn", author.get("upn")),
        ("teams_id", author.get("teams_id")),
        ("discord_id", author.get("discord_id")),
        ("handle", author.get("handle")),
        ("display_name", author.get("display_name")),
        ("email", author.get("email")),
    )
    return _event(
        "comms.message.observed.v1",
        source=source,
        external_id=rec["external_id"],
        occurred_at=rec["occurred_at"],
        observed_at=rec["observed_at"],
        authorship=authorship,
        observation_kind=kind,
        sensitivity="S3",
        identity_keys=keys,
        deleted=bool(rec.get("deleted")),
        raw_ref=rec.get("raw_ref"),
        text=rec.get("text"),
        edited=bool(rec.get("edited")) or None,
        mentions_user=bool(rec.get("mentions_user")) or None,
        user_participated=rec.get("user_participated"),
        counterpart_visible=rec.get("counterpart_visible"),
        container={
            "kind": container_kind,
            "id": rec.get("container_id"),
            "name": rec.get("container_name"),
            "parent_id": rec.get("parent_id"),
            "parent_name": rec.get("parent_name"),
        },
        reply_to=rec.get("reply_to"),
    )


def normalize_spotify(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    source = "com.lifelog.spotify"
    events = []
    for rec in _records(payload):
        kind = rec.get("kind")
        if kind == "play":
            events.append(_event(
                "media.play.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["played_at"], observed_at=rec["observed_at"],
                authorship="system", observation_kind="direct", sensitivity="S1",
                subject_kind=("unknown" if rec.get("shared_account_possible")
                              else "self"),
                end_time=rec.get("ended_at"), track_id=rec.get("track_id"),
                track_name=rec.get("track_name"), artist_name=rec.get("artist_name"),
                album_name=rec.get("album_name"), context_name=rec.get("context_name"),
                context_kind=rec.get("context_kind"), autoplay=rec.get("autoplay"),
                shared_account_possible=rec.get("shared_account_possible"),
            ))
        elif kind == "playlist":
            own = rec.get("owner_is_self")
            events.append(_event(
                "media.playlist.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
                authorship="self" if own else "other" if own is False else "unknown",
                observation_kind="user_authored" if own else "reported", sensitivity="S1",
                identity_keys=_keys(("spotify_id", rec.get("owner_id")),
                                    ("display_name", rec.get("owner_name"))),
                deleted=bool(rec.get("deleted")), name=rec.get("name"),
                track_count=rec.get("track_count"), snapshot_id=rec.get("snapshot_id"),
            ))
        elif kind == "top_snapshot":
            events.append(_event(
                "media.top_snapshot.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
                authorship="system", observation_kind="direct", sensitivity="S1", subject_kind="self",
                time_range=rec.get("time_range"), top_artists=rec.get("top_artists"),
                top_tracks=rec.get("top_tracks"),
            ))
        elif kind == "episode":
            events.append(_event(
                "media.episode.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["played_at"], observed_at=rec["observed_at"],
                authorship="system", observation_kind="direct", sensitivity="S1", subject_kind="self",
                episode_id=rec.get("episode_id"), episode_name=rec.get("episode_name"),
                show_name=rec.get("show_name"),
            ))
        else:
            raise ValueError(f"unknown spotify record kind: {kind!r}")
    return events


def normalize_teams(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    source = "com.lifelog.teams"
    events = []
    for rec in _records(payload):
        if rec.get("kind") == "message":
            events.append(_message_event(source, rec, container_kind=rec.get("container_kind") or "channel"))
        elif rec.get("kind") == "conversation":
            events.append(_event(
                "comms.conversation.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
                authorship="system", observation_kind="direct", sensitivity="S2",
                identity_keys=_keys(*[("upn", u) for u in rec.get("participant_upns") or []]),
                deleted=bool(rec.get("deleted")), name=rec.get("name"),
                container_kind=rec.get("container_kind"), parent_name=rec.get("parent_name"),
                participant_count=rec.get("participant_count"),
            ))
        elif rec.get("kind") == "transcript":
            authorship = str(rec.get("authorship") or "unknown")
            events.append(_event(
                "comms.transcript.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
                authorship=authorship,
                observation_kind="user_authored" if authorship == "self" else "reported",
                sensitivity="S3",
                identity_keys=_keys(("display_name", rec.get("organizer_name"))),
                deleted=bool(rec.get("deleted")), text=rec.get("text"),
                container={"kind": "meeting", "id": rec.get("container_id"),
                           "name": rec.get("container_name")},
            ))
        else:
            raise ValueError(f"unknown teams record kind: {rec.get('kind')!r}")
    return events


def normalize_discord(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    source = "com.lifelog.discord"
    events = []
    for rec in _records(payload):
        if rec.get("kind") == "message":
            events.append(_message_event(source, rec, container_kind=rec.get("container_kind") or "channel"))
        elif rec.get("kind") == "voice_session":
            events.append(_event(
                "comms.voice_session.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
                authorship="system", observation_kind="direct", sensitivity="S2",
                identity_keys=_keys(*[("discord_id", u) for u in rec.get("participant_ids") or []]),
                end_time=rec.get("ended_at"),
                container={"kind": "voice_channel", "id": rec.get("container_id"),
                           "name": rec.get("container_name"), "parent_name": rec.get("parent_name")},
                participant_count=rec.get("participant_count"),
            ))
        elif rec.get("kind") == "reaction":
            authorship = str(rec.get("authorship") or "unknown")
            events.append(_event(
                "comms.reaction.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
                authorship=authorship,
                observation_kind="user_authored" if authorship == "self" else "reported",
                sensitivity="S2",
                identity_keys=_keys(("discord_id", rec.get("author_id")),
                                    ("handle", rec.get("author_name"))),
                deleted=bool(rec.get("deleted")), emoji=rec.get("emoji"),
                target_external_id=rec.get("target_external_id"),
                container={"kind": rec.get("container_kind") or "channel",
                           "id": rec.get("container_id")},
            ))
        else:
            raise ValueError(f"unknown discord record kind: {rec.get('kind')!r}")
    return events


def normalize_banking(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    source = "com.lifelog.banking"
    events = []
    for rec in _records(payload):
        # Minimize at the boundary (§1.3/§4.7): full account/card numbers
        # must never reach a SourceRecord, let alone an event.
        for forbidden in ("account_number", "card_number", "iban", "routing_number"):
            if rec.get(forbidden):
                raise ValueError(f"banking record carries forbidden field {forbidden}; keep last-4 only")
        last4 = rec.get("account_last4")
        if last4 is not None and (not str(last4).isdigit() or len(str(last4)) > 4):
            raise ValueError("account_last4 must be at most 4 digits")
        common = {
            "source": source, "external_id": rec["external_id"],
            "occurred_at": rec["occurred_at"], "observed_at": rec["observed_at"],
            "authorship": "system", "observation_kind": "authoritative", "sensitivity": "S3",
            "source_timezone": rec.get("source_timezone"),
            "institution": rec.get("institution"), "account_last4": last4,
            "account_type": rec.get("account_type"),
        }
        if rec.get("kind") == "txn":
            events.append(_event(
                "finance.txn.observed.v1", **common, deleted=bool(rec.get("deleted")),
                subject_kind="unknown" if rec.get("joint_account") else "self",
                amount_minor=rec.get("amount_minor"), currency=rec.get("currency"),
                status=rec.get("status"), merchant_raw=rec.get("merchant_raw"),
                merchant_clean=rec.get("merchant_clean"), memo=rec.get("memo"),
                category_hint=rec.get("category_hint"), authorized_at=rec.get("authorized_at"),
                transfer_pair_key=rec.get("transfer_pair_key"),
                joint_account=rec.get("joint_account"),
            ))
        elif rec.get("kind") == "balance":
            events.append(_event(
                "finance.balance.observed.v1", **common, subject_kind="self",
                balance_minor=rec.get("balance_minor"), currency=rec.get("currency"),
            ))
        elif rec.get("kind") == "account":
            events.append(_event("finance.account.observed.v1", **common,
                                 subject_kind="self",
                                 deleted=bool(rec.get("deleted"))))
        else:
            raise ValueError(f"unknown banking record kind: {rec.get('kind')!r}")
    return events


def normalize_transit(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    source = "com.lifelog.transit"
    events = []
    for rec in _records(payload):
        common = {
            "source": source, "external_id": rec["external_id"],
            "occurred_at": rec["occurred_at"], "observed_at": rec["observed_at"],
            "authorship": "system", "observation_kind": "authoritative", "sensitivity": "S2",
            "subject_kind": "self",
            "source_timezone": rec.get("source_timezone"), "card_id": rec.get("card_id"),
        }
        if rec.get("kind") == "trip":
            events.append(_event(
                "mobility.trip.observed.v1", **common, end_time=rec.get("ended_at"),
                origin_stop=rec.get("origin_stop"), destination_stop=rec.get("destination_stop"),
                # Missing tap-out: destination unknown, said plainly (§4.8).
                destination_known=bool(rec.get("destination_stop")),
                route=rec.get("route"), mode=rec.get("mode"), fare_minor=rec.get("fare_minor"),
                currency=rec.get("currency"), time_ambiguous=rec.get("time_ambiguous"),
            ))
        elif rec.get("kind") == "pass":
            events.append(_event(
                "mobility.pass.observed.v1", **common, product=rec.get("product"),
                expires_at=rec.get("expires_at"), balance_minor=rec.get("balance_minor"),
                currency=rec.get("currency"),
            ))
        elif rec.get("kind") == "fare_adjustment":
            events.append(_event(
                "mobility.fare_adjustment.observed.v1", **common,
                amount_minor=rec.get("amount_minor"), currency=rec.get("currency"),
                reason=rec.get("reason"),
            ))
        else:
            raise ValueError(f"unknown transit record kind: {rec.get('kind')!r}")
    return events


def normalize_health(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    source = "com.lifelog.health"
    events = []
    for rec in _records(payload):
        # A partner's scale syncing into the account is a real trap (§4.9):
        # subject is stated per record, never assumed self.
        subject = str(rec.get("subject") or "unknown")
        authorship = "system" if subject in ("self", "unknown") else "other"
        common = {
            "source": source, "external_id": rec["external_id"],
            "occurred_at": rec["occurred_at"], "observed_at": rec["observed_at"],
            "authorship": authorship, "observation_kind": "direct", "sensitivity": "S3",
            "subject_kind": subject if subject in ("self", "other") else "unknown",
            "end_time": rec.get("ended_at"), "source_app": rec.get("source_app"),
            "device_kind": rec.get("device_kind"),  # kind only, never a serial
        }
        kind = rec.get("kind")
        if kind == "sleep":
            events.append(_event("health.sleep.observed.v1", **common, stages=rec.get("stages")))
        elif kind == "workout":
            events.append(_event("health.workout.observed.v1", **common,
                                 activity=rec.get("activity"), name=rec.get("name")))
        elif kind == "measurement":
            events.append(_event(
                "health.measurement.observed.v1", **common, metric=rec.get("metric"),
                value=rec.get("value"), unit=rec.get("unit"),
                aggregate=rec.get("aggregate"),
            ))
        elif kind == "medication":
            events.append(_event("health.medication.observed.v1", **common,
                                 name=rec.get("name"), dose=rec.get("dose")))
        else:
            raise ValueError(f"unknown health record kind: {kind!r}")
    return events


def normalize_anilist(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    source = "com.lifelog.anilist"
    events = []
    for rec in _records(payload):
        if rec.get("kind") == "list_entry":
            notes = rec.get("notes")
            events.append(_event(
                "media.list_entry.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
                authorship=("self" if rec.get("author_is_self")
                            else "other" if rec.get("author_is_self") is False
                            else "unknown"),
                observation_kind="direct",
                # Public list is S0; free-text notes or a private entry are S1.
                sensitivity="S1" if notes or rec.get("private") else "S0",
                identity_keys=_keys(("anilist_id", rec.get("user_id")),
                                    ("handle", rec.get("username"))),
                deleted=bool(rec.get("deleted")), media_id=rec.get("media_id"),
                media_title=rec.get("media_title"), media_type=rec.get("media_type"),
                status=rec.get("status"), progress=rec.get("progress"),
                progress_volumes=rec.get("progress_volumes"), score=rec.get("score"),
                score_format=rec.get("score_format"), private=bool(rec.get("private")) or None,
                repeat=rec.get("repeat"), notes=notes,
                started_at=rec.get("started_at"), completed_at=rec.get("completed_at"),
            ))
        elif rec.get("kind") == "activity":
            own = rec.get("author_is_self")
            events.append(_event(
                "media.activity.observed.v1", source=source, external_id=rec["external_id"],
                occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
                authorship="self" if own else "other" if own is False else "unknown",
                observation_kind="user_authored" if own else "reported", sensitivity="S0",
                identity_keys=_keys(("anilist_id", rec.get("author_id")),
                                    ("handle", rec.get("author_name"))),
                deleted=bool(rec.get("deleted")), text=rec.get("text"),
                media_title=rec.get("media_title"),
            ))
        else:
            raise ValueError(f"unknown anilist record kind: {rec.get('kind')!r}")
    return events


def normalize_steam(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    source = "com.lifelog.steam"
    events = []
    for rec in _records(payload):
        common = {
            "source": source, "external_id": rec["external_id"],
            "occurred_at": rec["occurred_at"], "observed_at": rec["observed_at"],
            "sensitivity": "S1",
            "identity_keys": _keys(("steamid", rec.get("steamid"))),
        }
        kind = rec.get("kind")
        if kind == "game_library":
            events.append(_event(
                "media.game_library.observed.v1", **common,
                authorship="system", observation_kind="direct", subject_kind="self",
                appid=rec.get("appid"), game_name=rec.get("game_name"),
                playtime_forever_minutes=rec.get("playtime_forever_minutes"),
                playtime_2weeks_minutes=rec.get("playtime_2weeks_minutes"),
                last_played_at=rec.get("last_played_at"),
            ))
        elif kind == "game_session":
            # Derived from counter deltas: bounded by the poll window,
            # confidence < 1, never presented as an exact session (§4.6).
            events.append(_event(
                "media.game_session.observed.v1", **common,
                authorship="system", observation_kind="direct",
                derived=True, confidence=float(rec.get("confidence") or 0.7),
                end_time=rec.get("ended_at"), appid=rec.get("appid"),
                game_name=rec.get("game_name"),
                delta_minutes=rec.get("delta_minutes"),
                window_start=rec.get("window_start"), window_end=rec.get("window_end"),
                idle_possible=rec.get("idle_possible"),
            ))
        elif kind == "achievement":
            events.append(_event(
                "media.achievement.observed.v1", **common,
                authorship="system", observation_kind="authoritative", subject_kind="self",
                appid=rec.get("appid"), game_name=rec.get("game_name"),
                achievement_api_name=rec.get("achievement_api_name"),
                achievement_name=rec.get("achievement_name"),
            ))
        else:
            raise ValueError(f"unknown steam record kind: {kind!r}")
    return events


_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_DROP_RE = re.compile(
    r"<(script|style|head)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)


def _html_to_text(raw: str) -> str:
    """HTML -> inert text at ingestion (§1.4.2): no remote fetch, ever."""
    without_blocks = _HTML_DROP_RE.sub(" ", raw)
    text = html.unescape(_HTML_TAG_RE.sub(" ", without_blocks))
    return re.sub(r"\s+", " ", text).strip()


def _person_keys(people: Any) -> list[dict[str, str]]:
    pairs: list[tuple[str, Any]] = []
    for person in people or []:
        if isinstance(person, dict):
            pairs.append(("email", str(person.get("email") or "").strip().casefold() or None))
            pairs.append(("display_name", person.get("display_name") or person.get("name")))
        elif isinstance(person, str) and person.strip():
            pairs.append(("email", person.strip().casefold()))
    return _keys(*pairs)


def normalize_gmail(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Gmail records -> comms.email(.thread).observed.v1 (§4.1).

    Authorship is derived from the sender against the user's own addresses
    (payload ``self_addresses``), never from first-person wording: a
    forwarded chain quoting the user stays ``other``/``reported``. Bulk/list
    mail is ``bot`` so the flood stage can digest it. Body is S3;
    metadata-only records (no body) are S2. Attachments are metadata only --
    a record carrying attachment content is rejected at the boundary.
    """
    source = "com.lifelog.gmail"
    events = []
    for rec in _records(payload):
        kind = rec.get("kind")
        if kind == "thread":
            events.append(_event(
                "comms.email_thread.observed.v1", source=source,
                external_id=rec["external_id"], occurred_at=rec["occurred_at"],
                observed_at=rec["observed_at"], authorship="system",
                observation_kind="direct", sensitivity="S2",
                identity_keys=_person_keys(rec.get("participants")),
                deleted=bool(rec.get("deleted")), thread_id=rec.get("thread_id"),
                subject=rec.get("subject"), message_count=rec.get("message_count"),
                user_replied=rec.get("user_replied"),
                container={"kind": "thread", "id": rec.get("thread_id"),
                           "name": rec.get("subject")},
            ))
            continue
        if kind != "email":
            raise ValueError(f"unknown gmail record kind: {kind!r}")
        attachments = rec.get("attachments") or []
        for attachment in attachments:
            if isinstance(attachment, dict) and any(
                    attachment.get(k) for k in ("content", "data", "body", "base64")):
                raise ValueError(
                    "gmail attachment content must not enter a record; metadata only")
        sender = rec.get("from") or {}
        sender_email = str(sender.get("email") or "").strip().casefold()
        self_addresses = {
            str(a).strip().casefold() for a in rec.get("self_addresses") or []}
        labels = [str(label) for label in rec.get("labels") or []]
        bulk = bool(rec.get("list_id") or rec.get("bulk")
                    or "CATEGORY_PROMOTIONS" in labels or "CATEGORY_SOCIAL" in labels)
        if sender_email and sender_email in self_addresses:
            authorship, observation = "self", "user_authored"
        elif bulk:
            authorship, observation = "bot", "reported"
        elif sender_email:
            authorship, observation = "other", "reported"
        else:
            authorship, observation = "unknown", "reported"
        body = rec.get("body_text")
        if body is None and rec.get("body_html"):
            body = _html_to_text(str(rec["body_html"]))
        metadata_only = bool(rec.get("metadata_only")) or body is None
        if metadata_only:
            body = None
        recipients = rec.get("to") or []
        cc = rec.get("cc") or []
        # Flood anchor: a direct personal mail to the user (sole recipient,
        # no cc, not bulk) is a mention; newsletters/cc noise digest (§1.4.4).
        direct_to_user = (
            authorship == "other" and not cc and len(recipients) == 1
            and str((recipients[0] or {}).get("email") or "").strip().casefold()
            in self_addresses
        )
        events.append(_event(
            "comms.email.observed.v1", source=source, external_id=rec["external_id"],
            occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
            authorship=authorship, observation_kind=observation,
            sensitivity="S2" if metadata_only else "S3",
            identity_keys=_person_keys([sender, *recipients, *cc]),
            deleted=bool(rec.get("deleted")), raw_ref=rec.get("raw_ref"),
            thread_id=rec.get("thread_id"), subject=rec.get("subject"),
            snippet=rec.get("snippet"), text=body,
            metadata_only=True if metadata_only else None,
            labels=labels or None, list_id=rec.get("list_id"),
            bulk=True if bulk else None,
            quoted_depth=rec.get("quoted_depth"),
            history_id=rec.get("history_id"),
            mentions_user=True if direct_to_user else None,
            user_participated=authorship == "self" or bool(rec.get("user_replied")),
            attachments=[{
                "filename": a.get("filename"), "mime_type": a.get("mime_type"),
                "size_bytes": a.get("size_bytes"),
            } for a in attachments if isinstance(a, dict)] or None,
            # Flood container: bulk mail sessionizes by list (a newsletter
            # flood digests as one activity), personal mail by thread
            # (anchors keep their context). thread_id stays a field either way.
            container=(
                {"kind": "list", "id": rec.get("list_id") or "bulk", "name": rec.get("list_id")}
                if bulk else
                {"kind": "thread", "id": rec.get("thread_id"),
                 "name": rec.get("subject")}),
        ))
    return events


def normalize_calendar(payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Calendar records -> time.event.observed.v1 (§4.11).

    Organizer is the author: someone else's invite is ``reported`` however
    imperative its title, and a cancellation is a tombstone revision so
    derived obligations can die with it. Title/attendees S2; a description
    body makes the record S3. Free/busy-only records carry no title at all.
    """
    source = "com.lifelog.calendar"
    events = []
    for rec in _records(payload):
        if rec.get("kind") != "calendar_event":
            raise ValueError(f"unknown calendar record kind: {rec.get('kind')!r}")
        organizer = rec.get("organizer") or {}
        organizer_is_self = bool(rec.get("organizer_is_self"))
        status = str(rec.get("status") or "confirmed")
        free_busy_only = bool(rec.get("free_busy_only"))
        description = None if free_busy_only else rec.get("description")
        rsvp = rec.get("rsvp_status")
        events.append(_event(
            "time.event.observed.v1", source=source, external_id=rec["external_id"],
            occurred_at=rec["occurred_at"], observed_at=rec["observed_at"],
            authorship="self" if organizer_is_self else "other",
            observation_kind="user_authored" if organizer_is_self else "reported",
            sensitivity="S3" if description else "S2",
            identity_keys=_person_keys([organizer, *(rec.get("attendees") or [])]),
            end_time=rec.get("ended_at"),
            deleted=bool(rec.get("deleted")) or status == "cancelled",
            source_timezone=rec.get("source_timezone"),
            calendar_id=rec.get("calendar_id"), series_key=rec.get("series_key"),
            title=None if free_busy_only else rec.get("title"),
            text=description,
            location=None if free_busy_only else rec.get("location"),
            status=status, rsvp_status=rsvp, all_day=rec.get("all_day"),
            free_busy_only=True if free_busy_only else None,
            user_participated=organizer_is_self or rsvp in ("accepted", "tentative"),
            container={"kind": "calendar", "id": rec.get("calendar_id"),
                       "name": rec.get("calendar_name")},
        ))
    return events


NORMALIZERS = {
    "spotify": normalize_spotify,
    "teams": normalize_teams,
    "discord": normalize_discord,
    "banking": normalize_banking,
    "transit": normalize_transit,
    "health": normalize_health,
    "anilist": normalize_anilist,
    "steam": normalize_steam,
    "gmail": normalize_gmail,
    "calendar": normalize_calendar,
}


def normalize_connector(source: str, payload: dict[str, Any] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    if source not in NORMALIZERS:
        raise ValueError(f"unknown connector source: {source!r}")
    return NORMALIZERS[source](payload)


def derive_steam_sessions(
    previous: dict[str, int],
    current: list[dict[str, Any]],
    *,
    window_start: datetime,
    window_end: datetime,
    observed_at: datetime,
    steamid: str | None = None,
) -> list[dict[str, Any]]:
    """Counter-delta sessions between two library polls (§4.6 honesty rules).

    No baseline (first poll) -> no sessions. A delta larger than the poll
    window is impossible play (idle/offline sync) and is flagged, with the
    delta kept as reported rather than silently clipped.
    """
    if not previous:
        return []
    window_minutes = max(1.0, (window_end - window_start).total_seconds() / 60)
    sessions = []
    for game in current:
        appid = str(game.get("appid"))
        before = previous.get(appid)
        after = game.get("playtime_forever_minutes")
        if before is None or after is None or int(after) <= int(before):
            continue
        delta = int(after) - int(before)
        idle = delta > window_minutes
        sessions.append({
            "kind": "game_session",
            "external_id": f"steam:session:{appid}:{int(window_end.timestamp())}",
            "occurred_at": (window_end - timedelta(minutes=min(delta, window_minutes))).isoformat(),
            "ended_at": window_end.isoformat(),
            "observed_at": observed_at.isoformat(),
            "steamid": steamid, "appid": game.get("appid"),
            "game_name": game.get("game_name"), "delta_minutes": delta,
            "window_start": window_start.isoformat(), "window_end": window_end.isoformat(),
            "confidence": 0.4 if idle else 0.7, "idle_possible": idle or None,
        })
    return sessions
