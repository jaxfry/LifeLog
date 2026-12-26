"""Connector boundary: raw provider shapes in, provenance-gated events out (BP / C12-4).

Audit BL's structural finding: the normalizers in
:mod:`lifelog_sdk.connectors` expect pre-minimized ``kind``-discriminated
records, so raw provider payloads failed 48/48 and the first bad record
killed the whole source batch. Worse, a hand adapter without a provenance
gate silently corrupted 20/24 shape-drifted records (plausible events with
null date/label/value). This module is the missing boundary layer:

- **Raw-shape adapters** per source (Spotify / AniList / Teams / Discord /
  banking / transit) translate provider payloads into the existing
  kind-records. Parsing known shapes stays deterministic, local, $0.
- **Per-record quarantine, never batch-kill.** Every record is adapted,
  normalized, and provenance-validated in isolation; a failure quarantines
  that one record with named reasons and the batch continues.
- **Provenance hard gate.** Adapter output must pass
  :func:`lifelog_sdk.provenance.validate_connector_event` *and* carry the
  essential fields for its kind (date + label/value). Drift therefore
  converts to loud quarantine, never to a silent-corrupt emit.
- **Stable-id dedup.** Dedup keys on the source's stable id (or a
  synthesized ``played_at+track`` / ``date+time+origin+card`` key), never
  on whole-payload equality -- a re-export that drops a ``context`` field
  is still the same play.
- **Quarantine-rate drift alarm.** A quarantine-rate spike per source is
  the shape-drift alarm; it is what triggers the repair flow below.
- **LLM at the boundary only.** Onboarding / drift repair: a *redacted*
  sample goes to a mapping model, which *proposes* a field mapping; the
  proposal is ratified (user consent + allowlisted transforms + held-out
  records through the provenance gate) into a deterministic adapter that
  then runs locally forever. The model never parses the live stream.
- **Banking is local-only.** Banking values never egress: a banking sample
  is headers + types + synthetic placeholders only, and a mapping for it
  is proposed from that schema and validated against local holdout rows
  that never leave the device.

Local/synthetic only: no real provider is touched here.
"""

import hashlib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from lifelog_sdk.connectors import _html_to_text, normalize_connector
from lifelog_sdk.provenance import ProvenanceError, validate_connector_event

RAW_SOURCES = ("spotify", "anilist", "teams", "discord", "banking", "transit")

# Sensitivity of the raw stream per source; drives sample redaction/egress.
SOURCE_SENSITIVITY = {
    "spotify": "S1", "anilist": "S1", "teams": "S3",
    "discord": "S3", "banking": "S3", "transit": "S2",
}
# Sources whose *values* may never leave the device, consent or not.
LOCAL_ONLY_SOURCES = frozenset({"banking"})


class QuarantineError(ValueError):
    """One record cannot be adapted honestly; quarantine it, keep the batch."""

    def __init__(self, code: str, reasons: list[str]) -> None:
        self.code = code
        self.reasons = reasons
        super().__init__(f"{code}: {'; '.join(reasons)}")


class EgressDeniedError(PermissionError):
    """A sample would carry values the egress rules forbid sending."""


@dataclass
class BoundaryContext:
    """Per-connection facts adapters may not guess: who is self, local tz."""

    observed_at: str
    self_ids: dict[str, Any] = field(default_factory=dict)
    self_display_name: str | None = None
    source_timezone: str | None = None  # for naive local sources (banking/transit)
    banking_date_format: str | None = None  # e.g. "%m/%d/%Y"; slash dates are ambiguous without it
    currency: str | None = None


def _is_self(value: Any, ctx: BoundaryContext, source: str) -> bool | None:
    """True/False only when both ids are stated; None = unknown.

    Integration-12 (BP x BO): ``str(None) == str(None)`` made a missing
    author id equal a missing self id, minting authorship=self for
    unknown senders -- which then egressed in BO's self packet.
    Unknown identity must stay unknown, never self.
    """
    self_id = ctx.self_ids.get(source)
    if value is None or str(value) == "" or self_id is None or str(self_id) == "":
        return None
    return str(value) == str(self_id)


@dataclass
class QuarantinedRecord:
    source: str
    index: int
    code: str
    reasons: list[str]
    shape_fingerprint: str  # key paths only -- safe to log/surface
    sample: dict[str, Any]  # redacted sample of the one record, for repair flow


@dataclass
class DriftAlarm:
    source: str
    total: int
    quarantined: int
    quarantine_rate: float
    baseline_rate: float | None
    reason_codes: dict[str, int]
    message: str


@dataclass
class BoundaryResult:
    source: str
    events: list[dict[str, Any]] = field(default_factory=list)
    quarantined: list[QuarantinedRecord] = field(default_factory=list)
    duplicate_keys: list[str] = field(default_factory=list)
    total: int = 0
    alarm: DriftAlarm | None = None

    @property
    def quarantine_rate(self) -> float:
        return len(self.quarantined) / self.total if self.total else 0.0


# --------------------------------------------------------------------------
# small parsing helpers (deterministic; ambiguity quarantines, never guesses)
# --------------------------------------------------------------------------

def _require(value: Any, code: str, reason: str) -> Any:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise QuarantineError(code, [reason])
    return value


def _iso_from_epoch(value: Any, *, millis: bool = False) -> str:
    try:
        seconds = float(value) / (1000.0 if millis else 1.0)
        return datetime.fromtimestamp(seconds, tz=UTC).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise QuarantineError("bad_timestamp", [f"unparseable epoch timestamp: {value!r}"]) from exc


def _iso(value: Any, code: str = "bad_timestamp") -> str:
    """Validate/normalize an ISO timestamp; naive values stay naive (tz stated separately)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Epoch seconds vs millis by magnitude; both are unambiguous here.
        return _iso_from_epoch(value, millis=abs(value) > 10_000_000_000)
    text = str(_require(value, code, "missing timestamp")).strip()
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise QuarantineError(code, [f"unparseable timestamp: {text!r}"]) from exc
    if moment.tzinfo is not None:
        return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return moment.isoformat()


def _money_minor(value: Any) -> int:
    """Decimal string/number -> minor units. Accounting parens are negative."""
    if isinstance(value, bool) or value is None:
        raise QuarantineError("bad_amount", [f"missing amount: {value!r}"])
    if isinstance(value, int):
        return value * 100
    text = str(value).strip().replace(",", "").replace("$", "")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    try:
        minor = int((Decimal(text) * 100).to_integral_value())
    except (InvalidOperation, ValueError) as exc:
        raise QuarantineError("bad_amount", [f"unparseable amount: {value!r}"]) from exc
    return -abs(minor) if negative else minor


def _stable_key(*parts: Any) -> str:
    joined = "|".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(joined.encode()).hexdigest()[:24]


def shape_fingerprint(raw: Any) -> str:
    """Sorted key-path signature of a raw record (no values; safe to log)."""
    paths: list[str] = []

    def walk(node: Any, prefix: str) -> None:
        if isinstance(node, dict):
            for key in sorted(node, key=str):
                walk(node[key], f"{prefix}.{key}" if prefix else str(key))
        elif isinstance(node, list):
            paths.append(f"{prefix}[]")
            if node:
                walk(node[0], f"{prefix}[]")
        else:
            paths.append(prefix)

    walk(raw, "")
    return ",".join(sorted(set(paths)))


# --------------------------------------------------------------------------
# raw-shape adapters: provider payload -> kind record for the normalizers
# --------------------------------------------------------------------------

def _adapt_spotify(raw: dict[str, Any], ctx: BoundaryContext) -> dict[str, Any]:
    if "track" in raw or "episode" in raw or "played_at" in raw or "played_at_ms" in raw:
        played = raw.get("played_at")
        played_at = _iso(played) if played else _iso_from_epoch(
            _require(raw.get("played_at_ms"), "missing_essential", "play has no played_at"),
            millis=True)
        episode = raw.get("episode")
        if isinstance(episode, dict):
            name = _require(episode.get("name"), "missing_essential", "episode has no name")
            return {"kind": "episode", "observed_at": ctx.observed_at, "played_at": played_at,
                    "external_id": f"spotify:episode:{episode.get('id') or _stable_key(played_at, name)}:{played_at}",
                    "episode_id": episode.get("id"), "episode_name": name,
                    "show_name": (episode.get("show") or {}).get("name")}
        track = raw.get("track")
        if not isinstance(track, dict):
            raise QuarantineError("missing_essential", ["play has null/missing track; nothing to observe"])
        name = _require(track.get("name"), "missing_essential", "track has no name")
        artists = track.get("artists")
        if isinstance(artists, list):
            artist = ", ".join(str(a.get("name")) for a in artists if isinstance(a, dict) and a.get("name")) or None
        else:
            artist = str(artists) if artists else None
        context = raw.get("context") or {}
        return {"kind": "play", "observed_at": ctx.observed_at, "played_at": played_at,
                # Stable dedup id: played_at + track identity, NOT payload hash.
                "external_id": f"spotify:play:{played_at}:{track.get('id') or _stable_key(name, artist)}",
                "track_id": track.get("id"), "track_name": name, "artist_name": artist,
                "album_name": (track.get("album") or {}).get("name"),
                "context_name": context.get("name"), "context_kind": context.get("type")}
    if "owner" in raw and "name" in raw:  # playlist object
        owner = raw.get("owner") or {}
        playlist_id = _require(raw.get("id"), "missing_essential", "playlist has no id")
        return {"kind": "playlist", "observed_at": ctx.observed_at,
                # Snapshot observation: occurred == observed, said plainly.
                "occurred_at": ctx.observed_at,
                "external_id": f"spotify:playlist:{playlist_id}:{raw.get('snapshot_id') or ''}",
                "owner_is_self": _is_self(owner.get("id"), ctx, "spotify"),
                "owner_id": owner.get("id"), "owner_name": owner.get("display_name"),
                "name": raw["name"], "track_count": (raw.get("tracks") or {}).get("total"),
                "snapshot_id": raw.get("snapshot_id")}
    raise QuarantineError("unknown_shape", ["unrecognized spotify raw shape"])


def _fuzzy_date(value: Any) -> str | None:
    if isinstance(value, dict) and value.get("year"):
        parts = [f"{int(value['year']):04d}"]
        if value.get("month"):
            parts.append(f"{int(value['month']):02d}")
            if value.get("day"):
                parts.append(f"{int(value['day']):02d}")
        return "-".join(parts)  # partial stays partial; never invent a day
    return str(value) if value else None


def _adapt_anilist(raw: dict[str, Any], ctx: BoundaryContext) -> dict[str, Any]:
    user = raw.get("user") or {}
    if "media" in raw or "status" in raw:  # MediaList entry (GraphQL)
        media = raw.get("media") or {}
        title = media.get("title") or {}
        name = title.get("english") or title.get("romaji") or title.get("native")
        _require(name, "missing_essential", "list entry media has no title")
        entry_id = _require(raw.get("id"), "missing_essential", "list entry has no id")
        return {"kind": "list_entry", "observed_at": ctx.observed_at,
                "occurred_at": _iso(_require(raw.get("updatedAt"), "missing_essential",
                                             "list entry has no updatedAt")),
                "external_id": f"anilist:entry:{entry_id}",
                "user_id": user.get("id"), "username": user.get("name"),
                "author_is_self": _is_self(user.get("id"), ctx, "anilist"),
                "media_id": media.get("id"), "media_title": name, "media_type": media.get("type"),
                "status": raw.get("status"), "progress": raw.get("progress"),
                "progress_volumes": raw.get("progressVolumes"), "score": raw.get("score"),
                "score_format": raw.get("scoreFormat"), "private": bool(raw.get("private")),
                "notes": raw.get("notes"), "started_at": _fuzzy_date(raw.get("startedAt")),
                "completed_at": _fuzzy_date(raw.get("completedAt"))}
    if raw.get("type") in ("TEXT", "ANIME_LIST", "MANGA_LIST") or "text" in raw:  # activity
        activity_id = _require(raw.get("id"), "missing_essential", "activity has no id")
        return {"kind": "activity", "observed_at": ctx.observed_at,
                "occurred_at": _iso(_require(raw.get("createdAt"), "missing_essential",
                                             "activity has no createdAt")),
                "external_id": f"anilist:activity:{activity_id}",
                "author_is_self": _is_self(user.get("id"), ctx, "anilist"),
                "author_id": user.get("id"), "author_name": user.get("name"),
                "text": raw.get("text")}
    raise QuarantineError("unknown_shape", ["unrecognized anilist raw shape"])


def _adapt_teams(raw: dict[str, Any], ctx: BoundaryContext) -> dict[str, Any]:
    if raw.get("kind") == "meetingTranscript" or "transcript" in raw:
        organizer = (raw.get("organizer") or {}).get("displayName")
        return {"kind": "transcript", "observed_at": ctx.observed_at,
                "occurred_at": _iso(raw.get("createdDateTime")),
                "external_id": "teams:transcript:"
                               f"{_require(raw.get('id'), 'missing_essential', 'transcript has no id')}",
                "authorship": ("self" if organizer and ctx.self_display_name
                               and organizer == ctx.self_display_name
                               else "other" if organizer else "unknown"),
                "organizer_name": organizer, "text": raw.get("transcript")}
    if raw.get("messageType") == "systemEventMessage" or "eventDetail" in raw:
        detail = raw.get("eventDetail") or {}
        return {"kind": "conversation", "observed_at": ctx.observed_at,
                "occurred_at": _iso(raw.get("createdDateTime")),
                "external_id": f"teams:system:{_require(raw.get('id'), 'missing_essential', 'system event has no id')}",
                "name": detail.get("type"), "container_kind": "channel"}
    if "body" in raw or "from" in raw:  # Graph chatMessage
        sender = raw.get("from") or {}
        user, app = sender.get("user") or {}, sender.get("application") or {}
        if app:
            authorship, author = "bot", {"teams_id": app.get("id"), "display_name": app.get("displayName")}
        elif user:
            _self = _is_self(user.get("id"), ctx, "teams")
            authorship = ("self" if _self else "other" if _self is False
                          else "unknown")
            author = {"teams_id": user.get("id"), "upn": user.get("userPrincipalName"),
                      "display_name": user.get("displayName")}
        else:
            authorship, author = "unknown", {}
        body = raw.get("body") or {}
        content = body.get("content")
        text = _html_to_text(content) if content and body.get("contentType") == "html" else content
        channel = raw.get("channelIdentity") or {}
        mentions = raw.get("mentions") or []
        mentions_user = any(
            _is_self((m.get("mentioned") or {}).get("user", {}).get("id"),
                     ctx, "teams") is True
            or (ctx.self_display_name and m.get("mentionText") == ctx.self_display_name)
            for m in mentions if isinstance(m, dict))
        return {"kind": "message", "observed_at": ctx.observed_at,
                "occurred_at": _iso(raw.get("createdDateTime")),
                "external_id": f"teams:msg:{_require(raw.get('id'), 'missing_essential', 'message has no id')}",
                "authorship": authorship, "author": author, "text": text,
                "deleted": bool(raw.get("deletedDateTime")),
                "edited": bool(raw.get("lastEditedDateTime")),
                "mentions_user": mentions_user, "reply_to": raw.get("replyToId"),
                "container_kind": "channel", "container_id": channel.get("channelId"),
                "parent_id": channel.get("teamId")}
    raise QuarantineError("unknown_shape", ["unrecognized teams raw shape"])


def _adapt_discord(raw: dict[str, Any], ctx: BoundaryContext) -> dict[str, Any]:
    if raw.get("kind") == "voice_state" or ("joined_at" in raw and "left_at" in raw):
        joined = _iso(raw.get("joined_at"))
        return {"kind": "voice_session", "observed_at": ctx.observed_at, "occurred_at": joined,
                "ended_at": _iso(raw.get("left_at")) if raw.get("left_at") else None,
                "external_id": f"discord:voice:{raw.get('channel_id')}:{raw.get('user_id')}:{joined}",
                "container_id": raw.get("channel_id"), "parent_id": raw.get("guild_id"),
                "participant_ids": raw.get("participant_ids") or [],
                "participant_count": len(raw.get("participant_ids") or []) or None}
    if raw.get("kind") == "reaction_add" or ("emoji" in raw and "message_id" in raw):
        at = _iso(raw.get("timestamp"))
        return {"kind": "reaction", "observed_at": ctx.observed_at, "occurred_at": at,
                "external_id": f"discord:reaction:{raw.get('message_id')}:{raw.get('user_id')}:{raw.get('emoji')}",
                "authorship": ("self" if _is_self(raw.get("user_id"), ctx, "discord")
                               else "other" if _is_self(raw.get("user_id"), ctx, "discord") is False
                               else "unknown"),
                "author_id": raw.get("user_id"), "emoji": raw.get("emoji"),
                "target_external_id": f"discord:msg:{raw.get('message_id')}"}
    if "author" in raw or "content" in raw:  # API message object
        author = raw.get("author") or {}
        if author.get("bot"):
            authorship = "bot"
        elif _is_self(author.get("id"), ctx, "discord"):
            authorship = "self"
        elif author.get("id"):
            authorship = "other"
        else:
            authorship = "unknown"
        text = raw.get("content")
        if not text and raw.get("embeds"):  # embed-only bot post: title is the label
            text = (raw["embeds"][0] or {}).get("title")
        mentions = raw.get("mentions") or []
        return {"kind": "message", "observed_at": ctx.observed_at,
                "occurred_at": _iso(raw.get("timestamp")),
                "external_id": f"discord:msg:{_require(raw.get('id'), 'missing_essential', 'message has no id')}",
                "authorship": authorship,
                "author": {"discord_id": author.get("id"), "handle": author.get("username"),
                           "display_name": author.get("global_name")},
                "text": text, "deleted": bool(raw.get("deleted")),
                "edited": bool(raw.get("edited_timestamp")),
                "mentions_user": any(_is_self(m.get("id"), ctx, "discord") is True
                                     for m in mentions if isinstance(m, dict)),
                "container_kind": "channel" if raw.get("guild_id") else "dm",
                "container_id": raw.get("channel_id"), "parent_id": raw.get("guild_id")}
    raise QuarantineError("unknown_shape", ["unrecognized discord raw shape"])


def _banking_date(value: Any, ctx: BoundaryContext) -> str:
    text = str(_require(value, "missing_essential", "banking row has no date")).strip()
    try:
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError:
        pass
    if ctx.banking_date_format:
        try:
            return datetime.strptime(text, ctx.banking_date_format).date().isoformat()
        except ValueError as exc:
            raise QuarantineError("bad_timestamp", [f"banking date {text!r} does not match declared format"]) from exc
    raise QuarantineError(
        "ambiguous_date",
        [f"banking date {text!r} is locale-ambiguous; declare banking_date_format for this import"])


def _last4(value: Any) -> str | None:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits[-4:] if len(digits) >= 4 else None


def _adapt_banking(raw: dict[str, Any], ctx: BoundaryContext) -> dict[str, Any]:
    # Minimize at the boundary: a full PAN/account number is stripped to
    # last-4 here and never reaches a kind record, event, or sample.
    lowered = {str(k).casefold(): v for k, v in raw.items()}
    last4 = _last4(lowered.get("account_last4") or lowered.get("account")
                   or lowered.get("card_number") or lowered.get("pan"))
    if not ctx.source_timezone:
        raise QuarantineError(
            "missing_timezone",
            ["banking posting dates are local-naive; source_timezone must be stated, not assumed"])
    common = {"observed_at": ctx.observed_at, "source_timezone": ctx.source_timezone,
              "account_last4": last4, "currency": lowered.get("currency") or ctx.currency,
              "institution": lowered.get("institution")}
    if lowered.get("kind") == "balance" or ("balance" in lowered and "amount" not in lowered):
        date = _banking_date(lowered.get("date"), ctx)
        return {"kind": "balance", **common, "occurred_at": date,
                "external_id": f"banking:balance:{lowered.get('id') or _stable_key(date, last4)}",
                "balance_minor": _money_minor(lowered.get("balance"))}
    if "amount" in lowered or "description" in lowered:
        date = _banking_date(lowered.get("date"), ctx)
        amount = _money_minor(_require(lowered.get("amount"), "missing_essential", "txn has no amount"))
        description = _require(lowered.get("description"), "missing_essential", "txn has no description")
        txn_id = lowered.get("fitid") or lowered.get("id") or _stable_key(date, amount, description, last4)
        return {"kind": "txn", **common, "occurred_at": date,
                "external_id": f"banking:txn:{txn_id}",
                "amount_minor": amount, "merchant_raw": description,
                "status": lowered.get("status") or "posted", "memo": lowered.get("memo"),
                "transfer_pair_key": lowered.get("transfer_pair_key"),
                "joint_account": bool(lowered.get("joint_account")) or None}
    raise QuarantineError("unknown_shape", ["unrecognized banking raw shape"])


def _dst_ambiguous(naive: datetime, tz_name: str | None) -> bool:
    """True when a local wall time occurs twice (fall-back fold)."""
    if not tz_name:
        return False
    try:
        zone = ZoneInfo(tz_name)
    except (KeyError, ValueError):
        return False
    first = naive.replace(tzinfo=zone, fold=0).utcoffset()
    second = naive.replace(tzinfo=zone, fold=1).utcoffset()
    return first != second


def _adapt_transit(raw: dict[str, Any], ctx: BoundaryContext) -> dict[str, Any]:
    lowered = {str(k).casefold(): v for k, v in raw.items()}
    tz_name = lowered.get("timezone") or ctx.source_timezone
    if not tz_name:
        raise QuarantineError(
            "missing_timezone",
            ["transit tap times are local-naive; source_timezone must be stated, not assumed"])
    card = lowered.get("card") or lowered.get("card_id")
    common = {"observed_at": ctx.observed_at, "source_timezone": tz_name, "card_id": card,
              "currency": lowered.get("currency") or ctx.currency}
    if lowered.get("product") or lowered.get("kind") == "pass":
        date = str(_require(lowered.get("date"), "missing_essential", "pass has no date"))
        return {"kind": "pass", **common, "occurred_at": date,
                "external_id": f"transit:pass:{_stable_key(date, lowered.get('product'), card)}",
                "product": lowered["product"], "expires_at": lowered.get("expires"),
                "balance_minor": _money_minor(lowered["amount"]) if lowered.get("amount") is not None else None}
    origin = lowered.get("tapin") or lowered.get("origin")
    if origin:
        date = str(_require(lowered.get("date"), "missing_essential", "trip has no date"))
        time_text = str(lowered.get("time") or "00:00")
        occurred = f"{date}T{time_text}:00" if len(time_text) == 5 else f"{date}T{time_text}"
        try:
            naive = datetime.fromisoformat(occurred)
        except ValueError as exc:
            raise QuarantineError("bad_timestamp", [f"unparseable tap time: {occurred!r}"]) from exc
        fare = _money_minor(lowered["fare"]) if lowered.get("fare") is not None else None
        if str(origin).casefold() == "fare adjustment" or lowered.get("kind") == "fare_adjustment":
            return {"kind": "fare_adjustment", **common, "occurred_at": occurred,
                    "external_id": f"transit:adjustment:{_stable_key(occurred, fare, card)}",
                    "amount_minor": fare, "reason": origin}
        destination = lowered.get("tapout") or lowered.get("destination")
        return {"kind": "trip", **common, "occurred_at": occurred,
                "external_id": f"transit:trip:{_stable_key(occurred, origin, card)}",
                "origin_stop": origin, "destination_stop": destination,
                "route": lowered.get("route"), "mode": lowered.get("mode"),
                "fare_minor": fare,
                # DST fold: keep naive + stated tz, flag the ambiguity.
                "time_ambiguous": _dst_ambiguous(naive, tz_name) or None}
    raise QuarantineError("unknown_shape", ["unrecognized transit raw shape"])


RAW_ADAPTERS: dict[str, Callable[[dict[str, Any], BoundaryContext], dict[str, Any]]] = {
    "spotify": _adapt_spotify, "anilist": _adapt_anilist, "teams": _adapt_teams,
    "discord": _adapt_discord, "banking": _adapt_banking, "transit": _adapt_transit,
}

# Essential label/value fields per emitted type. An event missing these is
# the BL silent-corruption shape (plausible type, null everything): the
# hard gate quarantines it even if provenance alone would pass.
ESSENTIAL_FIELDS: dict[str, tuple[str, ...]] = {
    "media.play.observed.v1": ("track_name",),
    "media.episode.observed.v1": ("episode_name",),
    "media.playlist.observed.v1": ("name",),
    "media.list_entry.observed.v1": ("media_title",),
    "media.activity.observed.v1": ("text",),
    "comms.message.observed.v1": (),  # tombstones/embed-only may lack text honestly
    "comms.transcript.observed.v1": ("text",),
    "comms.reaction.observed.v1": ("emoji", "target_external_id"),
    "finance.txn.observed.v1": ("amount_minor", "merchant_raw"),
    "finance.balance.observed.v1": ("balance_minor",),
    "mobility.trip.observed.v1": ("origin_stop",),
    "mobility.pass.observed.v1": ("product",),
    "mobility.fare_adjustment.observed.v1": ("amount_minor",),
}


def _hard_gate(event: dict[str, Any]) -> None:
    """Provenance validation + essential fields; any fault quarantines."""
    try:
        validate_connector_event(event)
    except ProvenanceError as exc:
        raise QuarantineError("provenance_gate", exc.reasons) from exc
    data = event["data"]
    missing = [f for f in ESSENTIAL_FIELDS.get(event["type"], ()) if data.get(f) is None]
    if missing:
        raise QuarantineError(
            "missing_essential",
            [f"{event['type']} emitted without essential field(s) {missing}; "
             "refusing silent-corrupt emit (probable shape drift)"])


# --------------------------------------------------------------------------
# redacted samples + egress rules (the only thing a model may ever see)
# --------------------------------------------------------------------------

_PAN_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_LONG_DIGITS_RE = re.compile(r"\b\d{7,}\b")
_BODY_KEYS = frozenset({"text", "content", "body", "transcript", "memo", "notes", "private_notes"})


def _luhn_ok(digits: str) -> bool:
    total, double = 0, False
    for char in reversed(digits):
        value = int(char) * (2 if double else 1)
        total += value - 9 if value > 9 else value
        double = not double
    return total % 10 == 0


def _redact_pans(text: str) -> str:
    """Redact Luhn-valid card numbers; epoch-ms timestamps are not PANs."""
    def replace(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return "<pan>" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else match.group(0)
    return _PAN_RE.sub(replace, text)


def _contains_pan(text: str) -> bool:
    return any(13 <= len(d := re.sub(r"\D", "", m.group(0))) <= 19 and _luhn_ok(d)
               for m in _PAN_RE.finditer(text))


def _redact_value(key: str, value: Any, *, headers_only: bool) -> Any:
    if isinstance(value, dict):
        return {k: _redact_value(k, v, headers_only=headers_only) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(key, v, headers_only=headers_only) for v in value[:2]]
    if headers_only:
        return f"<{type(value).__name__}>" if value is not None else None
    if isinstance(value, str):
        if key.casefold() in _BODY_KEYS:
            return f"<text len={len(value)}>"
        text = _redact_pans(value)
        text = _EMAIL_RE.sub("<email>", text)
        text = _LONG_DIGITS_RE.sub("<digits>", text)
        return text[:40] + ("…" if len(text) > 40 else "")
    return value


def redact_sample(source: str, records: Iterable[dict[str, Any]], *, limit: int = 5) -> dict[str, Any]:
    """Small redacted sample for onboarding/drift mapping proposals.

    Deterministic pre-redaction runs before anything could leave: PANs,
    account-length digit runs, emails, and message bodies never appear.
    Banking (local-only) samples are headers + types + synthetic
    placeholders -- no values at all.
    """
    headers_only = source in LOCAL_ONLY_SOURCES
    sample_records = [
        {str(k): _redact_value(str(k), v, headers_only=headers_only) for k, v in rec.items()}
        for rec in list(records)[:limit] if isinstance(rec, dict)
    ]
    return {"source": source, "sensitivity": SOURCE_SENSITIVITY.get(source, "S3"),
            "headers_only": headers_only, "records": sample_records}


def assert_sample_egress_allowed(sample: dict[str, Any], *, consent: bool) -> None:
    """Egress gate for mapping samples. Banking values never egress."""
    source = sample.get("source")
    if source in LOCAL_ONLY_SOURCES and not sample.get("headers_only"):
        raise EgressDeniedError(
            f"{source} is local-only: values never egress; propose from headers + synthetic rows")
    if sample.get("sensitivity") == "S3" and not consent and not sample.get("headers_only"):
        raise EgressDeniedError(
            f"{source} sample is S3; explicit consent required before it leaves the device")
    blob = repr(sample)
    if _contains_pan(blob) or _EMAIL_RE.search(blob):
        raise EgressDeniedError("sample still contains a PAN/email after redaction; refusing egress")


# --------------------------------------------------------------------------
# batch ingest: per-record isolation, dedup, drift alarm
# --------------------------------------------------------------------------

def _alarm(source: str, result: BoundaryResult, *, baseline_rate: float | None,
           threshold: float, min_sample: int) -> DriftAlarm | None:
    rate = result.quarantine_rate
    spiked = baseline_rate is not None and rate > baseline_rate + 0.15 and rate > 2 * baseline_rate
    if result.total < min_sample or not (rate > threshold or spiked):
        return None
    codes: dict[str, int] = {}
    for record in result.quarantined:
        codes[record.code] = codes.get(record.code, 0) + 1
    return DriftAlarm(
        source=source, total=result.total, quarantined=len(result.quarantined),
        quarantine_rate=rate, baseline_rate=baseline_rate, reason_codes=codes,
        message=(f"{source} quarantine rate {rate:.0%} "
                 f"({len(result.quarantined)}/{result.total})"
                 + (f" vs baseline {baseline_rate:.0%}" if baseline_rate is not None else "")
                 + "; probable provider shape drift -- trigger redacted-sample mapping repair"))


def ingest_raw(
    source: str,
    records: Iterable[Any],
    ctx: BoundaryContext,
    *,
    seen_keys: set[str] | None = None,
    extra_adapters: Iterable[Callable[[dict[str, Any], BoundaryContext], dict[str, Any]]] = (),
    baseline_rate: float | None = None,
    alarm_threshold: float = 0.2,
    alarm_min_sample: int = 5,
) -> BoundaryResult:
    """Adapt + normalize + gate a raw batch. One bad record never kills it.

    ``seen_keys`` is the caller's durable dedup set (stable external ids);
    it is updated in place so re-polls/re-exports dedup across batches.
    ``extra_adapters`` are ratified mapping adapters tried after the
    built-in adapter quarantines a record as an unknown shape.
    """
    if source not in RAW_ADAPTERS:
        raise ValueError(f"no raw-shape adapter for source: {source!r}")
    seen = seen_keys if seen_keys is not None else set()
    result = BoundaryResult(source=source)
    for index, raw in enumerate(records):
        result.total += 1
        try:
            if not isinstance(raw, dict):
                raise QuarantineError("unknown_shape", [f"record is not an object: {type(raw).__name__}"])
            try:
                kind_record = RAW_ADAPTERS[source](raw, ctx)
            except QuarantineError as primary:
                kind_record = None
                for adapter in extra_adapters:
                    try:
                        kind_record = adapter(raw, ctx)
                        break
                    except QuarantineError:
                        continue
                if kind_record is None:
                    raise primary
            events = normalize_connector(source, [kind_record])
            if not events:
                raise QuarantineError("missing_essential", ["adapter produced no event"])
            for event in events:
                _hard_gate(event)
            fresh = []
            for event in events:
                key = f"{source}:{event['data']['external_id']}"
                if key in seen:
                    result.duplicate_keys.append(key)
                else:
                    seen.add(key)
                    fresh.append(event)
            result.events.extend(fresh)
        except QuarantineError as exc:
            result.quarantined.append(QuarantinedRecord(
                source=source, index=index, code=exc.code, reasons=exc.reasons,
                shape_fingerprint=shape_fingerprint(raw),
                sample=redact_sample(source, [raw])["records"][0] if isinstance(raw, dict) else {}))
        except Exception as exc:
            result.quarantined.append(QuarantinedRecord(
                source=source, index=index, code="adapter_error",
                reasons=[f"{type(exc).__name__}: {exc}"],
                shape_fingerprint=shape_fingerprint(raw),
                sample=redact_sample(source, [raw])["records"][0] if isinstance(raw, dict) else {}))
    result.alarm = _alarm(source, result, baseline_rate=baseline_rate,
                          threshold=alarm_threshold, min_sample=alarm_min_sample)
    return result


class QuarantineRateMonitor:
    """Rolling per-source quarantine baseline; a spike is the drift alarm."""

    def __init__(self, *, threshold: float = 0.2, min_sample: int = 5) -> None:
        self.threshold = threshold
        self.min_sample = min_sample
        self._baseline: dict[str, float] = {}

    def observe(self, result: BoundaryResult) -> DriftAlarm | None:
        baseline = self._baseline.get(result.source)
        alarm = _alarm(result.source, result, baseline_rate=baseline,
                       threshold=self.threshold, min_sample=self.min_sample)
        if result.total >= self.min_sample and alarm is None:
            # Only clean batches move the baseline; drift must not normalize itself.
            self._baseline[result.source] = (
                result.quarantine_rate if baseline is None
                else 0.7 * baseline + 0.3 * result.quarantine_rate)
        return alarm

    def baseline(self, source: str) -> float | None:
        return self._baseline.get(source)


# --------------------------------------------------------------------------
# LLM mapping proposal -> ratified deterministic adapter (boundary only)
# --------------------------------------------------------------------------

# Allowlisted transforms a proposal may name. Anything else is rejected at
# ratification: the model proposes field semantics, code owns arithmetic.
TRANSFORMS: dict[str, Callable[[Any], Any]] = {
    "identity": lambda v: v,
    "str": lambda v: None if v is None else str(v),
    "int": lambda v: None if v is None else int(v),
    "epoch_s_to_iso": lambda v: _iso_from_epoch(v),
    "epoch_ms_to_iso": lambda v: _iso_from_epoch(v, millis=True),
    "epoch_auto_to_iso": lambda v: _iso(v),  # magnitude decides s vs ms
    "iso": lambda v: _iso(v),
    "money_to_minor": _money_minor,
    "cents_identity": lambda v: None if v is None else int(v),  # already minor units
    "debit_to_signed_minor": lambda v: -abs(_money_minor(v)),  # debit column = money out
    "credit_to_signed_minor": lambda v: abs(_money_minor(v)),
    "last4": _last4,
    "html_to_text": lambda v: _html_to_text(str(v)) if v else v,
    "date_only": lambda v: str(v)[:10] if v else v,
}

# Target kind-record fields a proposal may fill, per (source, kind). A
# proposal cannot invent fields, authorship, or sensitivity: those stay
# stamped by the normalizer, never by the model.
MAPPABLE_FIELDS: dict[tuple[str, str], frozenset[str]] = {
    ("spotify", "play"): frozenset({"played_at", "track_id", "track_name", "artist_name", "album_name"}),
    ("spotify", "episode"): frozenset({"played_at", "episode_id", "episode_name", "show_name"}),
    ("spotify", "playlist"): frozenset({"name", "owner_id", "owner_name", "track_count", "snapshot_id"}),
    ("anilist", "list_entry"): frozenset({"occurred_at", "media_title", "media_type", "status",
                                          "progress", "progress_volumes", "score", "notes"}),
    ("anilist", "activity"): frozenset({"occurred_at", "text", "author_id", "author_name"}),
    ("teams", "message"): frozenset({"occurred_at", "text", "reply_to"}),
    ("discord", "message"): frozenset({"occurred_at", "text"}),
    ("discord", "reaction"): frozenset({"occurred_at", "emoji", "target_external_id"}),
    ("banking", "txn"): frozenset({"occurred_at", "amount_minor", "merchant_raw", "memo",
                                   "account_last4", "currency", "status"}),
    ("banking", "balance"): frozenset({"occurred_at", "balance_minor", "account_last4", "currency"}),
    ("transit", "trip"): frozenset({"occurred_at", "origin_stop", "destination_stop", "route",
                                    "fare_minor", "card_id"}),
    ("transit", "pass"): frozenset({"occurred_at", "product", "expires_at", "balance_minor", "card_id"}),
    ("transit", "fare_adjustment"): frozenset({"occurred_at", "amount_minor", "card_id"}),
}
# Fields without which a mapped record would be silent corruption.
REQUIRED_MAPPED_FIELDS: dict[tuple[str, str], frozenset[str]] = {
    ("spotify", "play"): frozenset({"played_at", "track_name"}),
    ("spotify", "episode"): frozenset({"played_at", "episode_name"}),
    ("spotify", "playlist"): frozenset({"name"}),
    ("anilist", "list_entry"): frozenset({"occurred_at", "media_title"}),
    ("anilist", "activity"): frozenset({"occurred_at", "text"}),
    ("teams", "message"): frozenset({"occurred_at"}),
    ("discord", "message"): frozenset({"occurred_at"}),
    ("discord", "reaction"): frozenset({"occurred_at", "emoji"}),
    ("banking", "txn"): frozenset({"occurred_at", "amount_minor", "merchant_raw"}),
    ("banking", "balance"): frozenset({"occurred_at", "balance_minor"}),
    ("transit", "trip"): frozenset({"occurred_at", "origin_stop"}),
    ("transit", "pass"): frozenset({"occurred_at", "product"}),
    ("transit", "fare_adjustment"): frozenset({"occurred_at", "amount_minor"}),
}


@dataclass
class MappingProposal:
    """What the model returns: a proposal, never a live parser."""

    source: str
    kind: str
    field_map: dict[str, str]  # target field -> dotted source path
    transforms: dict[str, str] = field(default_factory=dict)  # target field -> transform name
    external_id_path: str | None = None  # dotted path to the stable id, if the shape has one
    rationale: str = ""


class MappingModel(Protocol):
    def propose(self, sample: dict[str, Any], source: str, kind: str) -> MappingProposal: ...


class FakeMappingModel:
    """Deterministic stand-in for the mapping LLM (tests/simulation only).

    Simulates semantic field matching over the redacted sample's key names
    -- the job BL measured the LLM doing at onboarding/drift time. It sees
    only the redacted sample, exactly like a real model would.
    """

    _SYNONYMS: dict[str, tuple[str, ...]] = {
        "played_at": ("playedat", "played_at", "ts", "timestamp", "at"),
        "occurred_at": ("sent_at", "posted", "as_of", "purchased", "tap_in_at", "updated_at",
                        "createdat", "timestamp", "ts", "at", "date"),
        "track_name": ("song", "track_name", "title", "name"),
        "episode_name": ("episode_name", "title", "name"),
        "show_name": ("show_name", "show"),
        "artist_name": ("artist", "artists", "artist_name"),
        "name": ("title", "name", "pass_name"),
        "product": ("pass_name", "product", "name"),
        "media_title": ("title", "media_title", "name"),
        "text": ("text", "body", "content"),
        "emoji": ("emoji",),
        "merchant_raw": ("payee", "description", "merchant", "merchant_raw"),
        "amount_minor": ("amount_cents", "debit", "credit", "amount", "fare_cents", "price_cents"),
        "balance_minor": ("balance_cents", "price_cents", "balance"),
        "fare_minor": ("fare_cents", "fare"),
        "origin_stop": ("from_stop", "tapin", "origin"),
        "destination_stop": ("to_stop", "tapout", "destination"),
        "route": ("line", "route"),
        "card_id": ("card", "card_id"),
        "account_last4": ("account", "account_last4", "pan", "card_number"),
        "progress": ("episodes_watched", "chapters_read", "progress"),
        "progress_volumes": ("volumes_read", "progress_volumes"),
        "score": ("score_100", "score_5", "score"),
        "notes": ("private_notes", "notes"),
        "status": ("list_status", "status"),
        "media_type": ("media_type", "type"),
        "track_count": ("track_total", "track_count"),
        "owner_id": ("owner_id",),
        "owner_name": ("owner_name",),
        "expires_at": ("valid_until", "expires", "expires_at"),
        "currency": ("currency",),
        "memo": ("memo",),
    }
    _ID_KEYS = ("txn_id", "message_id", "entry_id", "activity_id", "event_id", "snapshot_id", "id")

    def propose(self, sample: dict[str, Any], source: str, kind: str) -> MappingProposal:
        records = sample.get("records") or [{}]
        paths: dict[str, str] = {}  # leaf key (casefolded) -> dotted path

        def walk(node: Any, prefix: str) -> None:
            if isinstance(node, dict):
                for key, value in node.items():
                    path = f"{prefix}.{key}" if prefix else str(key)
                    paths.setdefault(str(key).casefold(), path)
                    walk(value, path)

        for record in records:
            walk(record, "")
        allowed = MAPPABLE_FIELDS.get((source, kind), frozenset())
        field_map: dict[str, str] = {}
        transforms: dict[str, str] = {}
        for target in sorted(allowed):
            for synonym in self._SYNONYMS.get(target, (target,)):
                if synonym in paths:
                    field_map[target] = paths[synonym]
                    transforms[target] = self._transform_for(target, synonym)
                    break
        external_id_path = next((paths[k] for k in self._ID_KEYS if k in paths), None)
        return MappingProposal(source=source, kind=kind, field_map=field_map,
                               transforms=transforms, external_id_path=external_id_path,
                               rationale="fake model: semantic key matching over redacted sample")

    @staticmethod
    def _transform_for(target: str, source_key: str) -> str:
        if target in ("played_at", "occurred_at"):
            return "epoch_auto_to_iso" if source_key == "ts" else "iso"
        if source_key.endswith("_cents"):
            return "cents_identity"
        if source_key == "debit":
            return "debit_to_signed_minor"
        if source_key == "credit":
            return "credit_to_signed_minor"
        if target in ("amount_minor", "balance_minor", "fare_minor"):
            return "money_to_minor"
        if target == "account_last4":
            return "last4"
        if target in ("progress", "progress_volumes", "track_count"):
            return "int"
        return "identity"


def _dig(raw: dict[str, Any], path: str) -> Any:
    node: Any = raw
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


@dataclass
class RatifiedAdapter:
    """A mapping proposal that survived ratification; runs deterministically."""

    proposal: MappingProposal
    validated_on: int

    def __call__(self, raw: dict[str, Any], ctx: BoundaryContext) -> dict[str, Any]:
        proposal = self.proposal
        record: dict[str, Any] = {"kind": proposal.kind, "observed_at": ctx.observed_at}
        if proposal.source in ("banking", "transit"):
            if not ctx.source_timezone:
                raise QuarantineError("missing_timezone",
                                      [f"{proposal.source} mapped records need a stated source_timezone"])
            record["source_timezone"] = ctx.source_timezone
        for target, path in proposal.field_map.items():
            value = _dig(raw, path)
            if value is None:
                continue
            transform = TRANSFORMS[proposal.transforms.get(target, "identity")]
            record[target] = transform(value)
        if isinstance(record.get("artist_name"), list):
            record["artist_name"] = ", ".join(
                str(a.get("name") if isinstance(a, dict) else a) for a in record["artist_name"]) or None
        if not record.get("text") and raw.get("embed_title"):
            record["text"] = raw["embed_title"]
        if raw.get("is_deleted") or raw.get("deleted"):
            record["deleted"] = True
        missing = [f for f in REQUIRED_MAPPED_FIELDS[(proposal.source, proposal.kind)]
                   if record.get(f) is None]
        if missing:
            raise QuarantineError("missing_essential",
                                  [f"mapped {proposal.kind} record missing {missing}"])
        key = (proposal.source, proposal.kind)
        stable = _dig(raw, proposal.external_id_path) if proposal.external_id_path else None
        record["external_id"] = (
            f"{proposal.source}:{proposal.kind}:{stable}" if stable is not None
            else f"{proposal.source}:{proposal.kind}:"
                 f"{_stable_key(*[record.get(f) for f in sorted(REQUIRED_MAPPED_FIELDS[key])])}")
        # Authorship for mapped message/activity shapes: stated from ids the
        # shape carries, never inferred from wording.
        if proposal.kind in ("message", "activity", "reaction"):
            author_id = _dig(raw, "sender_id") or _dig(raw, "author_id") or _dig(raw, "by")
            is_bot = _dig(raw, "is_bot") or _dig(raw, "sender.app_id")
            _self = _is_self(author_id, ctx, proposal.source)
            record.setdefault("authorship",
                              "bot" if is_bot else
                              "self" if _self else
                              "other" if _self is False else "unknown")
            if proposal.kind == "activity":
                record["author_is_self"] = record["authorship"] == "self"
                record["author_id"] = author_id
            if proposal.kind == "message":
                record["author"] = {"discord_id": author_id, "teams_id": author_id,
                                    "display_name": _dig(raw, "sender_name") or _dig(raw, "author_name")}
            if proposal.kind == "reaction":
                record["author_id"] = author_id
                target = _dig(raw, "target_message") or _dig(raw, "message_id")
                record.setdefault("target_external_id",
                                  f"{proposal.source}:msg:{target}" if target else None)
        if proposal.kind == "playlist":
            record["occurred_at"] = ctx.observed_at
            record["owner_is_self"] = _is_self(record.get("owner_id"), ctx, "spotify")
        if proposal.kind == "list_entry":
            record.setdefault("private", False)
        return record


def ratify_mapping(
    proposal: MappingProposal,
    holdout_records: list[dict[str, Any]],
    ctx: BoundaryContext,
    *,
    user_ratified: bool,
    min_pass_rate: float = 1.0,
) -> RatifiedAdapter:
    """Ratify a proposal into a deterministic adapter, or reject it loudly.

    Gates, in order: user ratification of scope; allowlisted target fields
    and transforms; required fields mapped; then every held-out record
    (local, unredacted -- values never left) must adapt, normalize, and
    pass the provenance hard gate. A proposal that would mint silent
    corruption (missing date/label/value, wrong sign convention is the
    caller's fixture to catch) never becomes a live adapter.
    """
    if not user_ratified:
        raise QuarantineError("not_ratified",
                              ["mapping proposal requires explicit user ratification of scope/sensitivity"])
    key = (proposal.source, proposal.kind)
    if key not in MAPPABLE_FIELDS:
        raise QuarantineError("not_ratified", [f"no mappable schema for {key}"])
    illegal = set(proposal.field_map) - MAPPABLE_FIELDS[key]
    if illegal:
        raise QuarantineError("not_ratified",
                              [f"proposal maps non-allowlisted field(s) {sorted(illegal)}; "
                               "authorship/sensitivity are stamped by code, never proposed"])
    bad_transforms = {t for t in proposal.transforms.values() if t not in TRANSFORMS}
    if bad_transforms:
        raise QuarantineError("not_ratified", [f"non-allowlisted transform(s) {sorted(bad_transforms)}"])
    unmapped = REQUIRED_MAPPED_FIELDS[key] - set(proposal.field_map)
    if unmapped:
        raise QuarantineError("not_ratified",
                              [f"proposal does not map required field(s) {sorted(unmapped)}"])
    if not holdout_records:
        raise QuarantineError("not_ratified", ["ratification needs held-out records to validate against"])
    adapter = RatifiedAdapter(proposal=proposal, validated_on=0)
    failures: list[str] = []
    for index, raw in enumerate(holdout_records):
        try:
            events = normalize_connector(proposal.source, [adapter(raw, ctx)])
            for event in events:
                _hard_gate(event)
        except Exception as exc:
            failures.append(f"holdout[{index}]: {exc}")
    pass_rate = 1 - len(failures) / len(holdout_records)
    if pass_rate < min_pass_rate:
        raise QuarantineError(
            "ratification_failed",
            [f"proposal passed {pass_rate:.0%} of holdout (need {min_pass_rate:.0%})", *failures[:5]])
    adapter.validated_on = len(holdout_records)
    return adapter


def propose_and_ratify(
    source: str,
    kind: str,
    records: list[dict[str, Any]],
    ctx: BoundaryContext,
    *,
    model: MappingModel,
    user_ratified: bool,
    consent: bool = False,
) -> RatifiedAdapter:
    """The onboarding/drift-repair flow end to end.

    Redacted sample -> egress gate -> model proposes -> ratification
    against the full local records -> deterministic adapter. Banking
    records are validated locally; only headers/types reach the model.
    """
    sample = redact_sample(source, records)
    assert_sample_egress_allowed(sample, consent=consent)
    proposal = model.propose(sample, source, kind)
    return ratify_mapping(proposal, records, ctx, user_ratified=user_ratified)
