"""Deterministic flood pre-aggregation / sessionization (§1.4.4, gap 4).

Discord lurk (2-8k msgs/day), messages, smart home, and ActivityWatch
cannot each become LLM-read claims. This stage runs *before* any model:
bot/system authors, lurk channels, and reaction-scale noise collapse into
activity digests (counts, participants, mention counts -- no bodies), and
only self-authored events, mentions of the user, and threads the user
participated in pass through as text. That is also injection-surface
reduction: 5k stranger messages become "active in #general, 3 mentions".

Raw events are not deleted or mutated; they stay queryable evidence. The
reader/intake layer consumes ``passthrough + digests`` instead of the raw
stream (wired in ``app.services.flood_reader`` + the incremental reader's
bundle selection). The stage itself stays pure and deterministic.
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from lifelog_sdk.provenance import max_sensitivity, validate_connector_event


@dataclass
class FloodConfig:
    gap_minutes: float = 30.0
    # A session at or below this size passes through whole; above it, the
    # non-passthrough remainder collapses into one digest per session.
    digest_threshold: int = 5
    max_participants_in_digest: int = 20
    max_sample_ids: int = 10


@dataclass
class FloodResult:
    passthrough: list[dict[str, Any]] = field(default_factory=list)
    digests: list[dict[str, Any]] = field(default_factory=list)
    # Full member external_ids per digest, parallel to ``digests``. The
    # digest payload itself only carries capped sample ids (reader text
    # must stay small); this is the accounting/erase linkage that proves
    # every digested raw event is still reachable evidence.
    digest_members: list[list[str]] = field(default_factory=list)
    # Indexes into the input list, parallel to passthrough/digests.
    # External ids repeat across revisions; indexes never do, so callers
    # mapping back to stored rows must use these, not external_id.
    passthrough_indexes: list[int] = field(default_factory=list)
    digest_member_indexes: list[list[int]] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def reader_events(self) -> list[dict[str, Any]]:
        """What a model should read, in chronological order."""
        return sorted(
            [*self.passthrough, *self.digests],
            key=lambda e: (e["data"].get("start_time") or "", e["data"].get("external_id") or ""),
        )


def _moment(event: dict[str, Any]) -> datetime:
    raw = str(event["data"].get("start_time") or event["data"].get("occurred_at"))
    return datetime.fromisoformat(raw.replace("Z", "+00:00"))


def _container_key(event: dict[str, Any]) -> tuple[str, str, str]:
    data = event["data"]
    container = data.get("container") or {}
    return (
        str(data.get("source") or ""),
        str(event.get("type") or ""),
        str(container.get("id") or container.get("name") or "default"),
    )


def sessionize(
    events: list[dict[str, Any]], *, gap_minutes: float = 30.0,
) -> list[list[dict[str, Any]]]:
    """Group events into sessions per (source, type, container) by time gap.

    Reusable beyond comms: Spotify plays into listening sessions, health
    measurements into episodes. Input order does not matter; output is
    deterministic (sessions sorted by first event time, then container).
    """
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for event in events:
        groups.setdefault(_container_key(event), []).append(event)
    sessions: list[list[dict[str, Any]]] = []
    gap = timedelta(minutes=gap_minutes)
    for key in sorted(groups):
        ordered = sorted(groups[key], key=lambda e: (_moment(e), e["data"].get("external_id") or ""))
        current: list[dict[str, Any]] = []
        last: datetime | None = None
        for event in ordered:
            moment = _moment(event)
            end_raw = event["data"].get("end_time")
            end = datetime.fromisoformat(str(end_raw).replace("Z", "+00:00")) if end_raw else moment
            if current and last is not None and moment - last > gap:
                sessions.append(current)
                current = []
            current.append(event)
            last = max(last, end) if last is not None else end
        if current:
            sessions.append(current)
    return sorted(sessions, key=lambda s: (_moment(s[0]), _container_key(s[0])))



def _label_counts(session: list[dict[str, Any]], cap: int = 10) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for field_name in ("track_name", "artist_name", "context_name", "merchant_clean", "activity", "metric"):
        counts: dict[str, int] = {}
        for event in session:
            value = event["data"].get(field_name)
            if isinstance(value, str) and value:
                counts[value[:80]] = counts.get(value[:80], 0) + 1
        if counts:
            out[field_name] = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:cap])
    return out


def _digest(session: list[dict[str, Any]], config: FloodConfig) -> dict[str, Any]:
    first, last = session[0], session[-1]
    data0 = first["data"]
    container = data0.get("container") or {}
    authorships = [str(e["data"].get("authorship") or "unknown") for e in session]
    # Mixed authorship is stated as unknown, never as the majority author.
    authorship = authorships[0] if len(set(authorships)) == 1 else "unknown"
    identity: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for event in session:
        for key in event["data"].get("identity_keys") or []:
            pair = (str(key.get("kind")), str(key.get("value")))
            if pair not in seen and len(identity) < config.max_participants_in_digest:
                seen.add(pair)
                identity.append({"kind": pair[0], "value": pair[1]})
    ids = [str(e["data"].get("external_id")) for e in session]
    digest_id = "digest:" + hashlib.sha256(
        json.dumps([data0.get("source"), container.get("id"), ids], sort_keys=True).encode()
    ).hexdigest()[:24]
    domain = str(first.get("type") or "").split(".")[0]
    event_type = (
        "comms.activity_digest.observed.v1" if domain == "comms"
        else "connector.activity_digest.observed.v1"
    )
    counts: dict[str, int] = {}
    for value in authorships:
        counts[value] = counts.get(value, 0) + 1
    digest = {
        "type": event_type,
        "data": {
            "external_id": digest_id,
            "occurred_at": data0["occurred_at"],
            "start_time": data0["start_time"],
            "end_time": last["data"].get("end_time") or last["data"]["start_time"],
            "observed_at": max(str(e["data"]["observed_at"]) for e in session),
            "source": data0["source"],
            "authorship": authorship,
            # A digest of other people's activity is a report about it,
            # never user-authored, whatever it contains.
            "observation_kind": "reported" if authorship != "system" else "direct",
            "sensitivity": max_sensitivity([str(e["data"].get("sensitivity")) for e in session]),
            "identity_keys": identity,
            "deleted": False,
            "raw_ref": None,
            "actor_kind": "unknown",
            "subject_kind": "unknown",
            "container": container,
            "aggregated_type": first.get("type"),
            "event_count": len(session),
            "authorship_counts": counts,
            "mention_count": sum(1 for e in session if e["data"].get("mentions_user")),
            "participant_key_count": len(identity),
            "sample_external_ids": ids[: config.max_sample_ids],
            "text_included": False,
            # Non-comms digests keep counted labels (tracks, merchants,
            # activities) -- that is the signal; comms bodies never ride along.
            **({"label_counts": _label_counts(session)} if domain != "comms" else {}),
        },
    }
    validate_connector_event(digest)
    return digest


def preaggregate(
    events: list[dict[str, Any]], config: FloodConfig | None = None,
) -> FloodResult:
    """Collapse flood sessions into digests; keep signal events as text.

    Every input event is accounted for: passthrough, or counted in exactly
    one digest (``stats`` proves it). Invalid provenance raises -- flood
    handling must not launder unvalidated events into digests.
    """
    cfg = config or FloodConfig()
    for event in events:
        validate_connector_event(event)
    index_of = {id(event): i for i, event in enumerate(events)}
    passthrough: list[dict[str, Any]] = []
    digests: list[dict[str, Any]] = []
    digest_members: list[list[str]] = []
    digest_member_indexes: list[list[int]] = []
    digested = 0
    for session in sessionize(events, gap_minutes=cfg.gap_minutes):
        # In a large session, participated-thread text passes only as
        # context around the user's own posts / mentions (a busy friends
        # channel is still a flood); small sessions pass whole below.
        anchors = {
            i for i, e in enumerate(session)
            if e["data"].get("authorship") == "self" or e["data"].get("mentions_user")
            or e["data"].get("deleted")
        }
        keep_idx = {
            i for i, e in enumerate(session)
            if i in anchors
            or (e["data"].get("user_participated")
                and any(abs(i - a) <= 2 for a in anchors))
        }
        keep = [e for i, e in enumerate(session) if i in keep_idx]
        rest = [e for i, e in enumerate(session) if i not in keep_idx]
        if len(session) <= cfg.digest_threshold:
            passthrough.extend(session)
        elif rest:
            passthrough.extend(keep)
            digests.append(_digest(rest, cfg))
            digest_members.append([str(e["data"].get("external_id")) for e in rest])
            digest_member_indexes.append([index_of[id(e)] for e in rest])
            digested += len(rest)
        else:
            passthrough.extend(keep)
    passthrough.sort(key=lambda e: (_moment(e), e["data"].get("external_id") or ""))
    paired = sorted(
        zip(digests, digest_members, digest_member_indexes, strict=True),
        key=lambda trio: (_moment(trio[0]), trio[0]["data"].get("external_id") or ""),
    )
    digests = [trio[0] for trio in paired]
    digest_members = [trio[1] for trio in paired]
    digest_member_indexes = [trio[2] for trio in paired]
    reader_count = len(passthrough) + len(digests)
    return FloodResult(
        passthrough=passthrough,
        digests=digests,
        digest_members=digest_members,
        passthrough_indexes=[index_of[id(e)] for e in passthrough],
        digest_member_indexes=digest_member_indexes,
        stats={
            "input_events": len(events),
            "passthrough_events": len(passthrough),
            "digest_events": len(digests),
            "digested_events": digested,
            "reader_events": reader_count,
            "reduction_ratio": round(1 - reader_count / len(events), 4) if events else 0.0,
            "text_suppressed_events": digested,
        },
    )
