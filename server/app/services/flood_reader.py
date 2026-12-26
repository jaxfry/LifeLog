"""Reader-side flood selection: sessionize/preaggregate wired into intake.

Raw connector Events are evidence and are never deleted, mutated, or
hidden from search/recall by this stage. What changes is only what the
background reader (incremental interpretation) is asked to *read*: a
Discord lurk channel / newsletter flood collapses into activity digests
(counts, participants, mention counts -- no bodies), while self-authored
events, mentions/direct mail, tombstones, and participated-thread context
pass through as text. That is the connectors-design §1.4.4 deterministic
pre-filter, and it is also injection-surface reduction: stranger text in a
digested session never reaches a model prompt at all.

Selection is deliberately conservative:

- Only registered connector contracts (``CONNECTOR_EVENT_TYPES``) are
  eligible. Legacy/school/capture evidence is untouched.
- Digest events themselves are never re-digested.
- An event whose provenance fails validation passes through individually
  and is counted in ``stats["invalid_provenance_events"]`` -- never
  silently dropped, never laundered into a digest. (Ingestion already
  gates these in ``process_log``; this is defence in depth for rows that
  predate the gate.)
- Every eligible input event is accounted for exactly once:
  passthrough, or a named member of exactly one digest.
"""

import uuid
from dataclasses import dataclass, field
from typing import Any

from lifelog_sdk.connectors import CONNECTOR_EVENT_TYPES
from lifelog_sdk.flood import FloodConfig, preaggregate
from lifelog_sdk.provenance import ProvenanceError, validate_connector_event

DIGEST_EVENT_TYPES = frozenset({
    "comms.activity_digest.observed.v1",
    "connector.activity_digest.observed.v1",
})


@dataclass
class ReaderDigest:
    """One activity digest plus the raw Events it stands in for."""

    digest: dict[str, Any]
    member_event_ids: list[uuid.UUID]
    member_external_ids: list[str]


@dataclass
class ReaderSelection:
    passthrough_event_ids: list[uuid.UUID] = field(default_factory=list)
    digests: list[ReaderDigest] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def digested_event_ids(self) -> set[uuid.UUID]:
        return {event_id for digest in self.digests for event_id in digest.member_event_ids}


def select_reader_events(
    events: list[Any], config: FloodConfig | None = None,
) -> ReaderSelection:
    """Partition Events into reader passthrough + digests.

    ``events`` are ``app.models.ingest.Event`` rows (duck-typed: ``id``,
    ``event_type``, ``data``) the caller has already visibility-checked.
    Input rows are not mutated.
    """
    passthrough: list[uuid.UUID] = []
    eligible: list[tuple[uuid.UUID, dict[str, Any]]] = []
    invalid = 0
    ineligible = 0
    for event in events:
        if event.event_type not in CONNECTOR_EVENT_TYPES \
                or event.event_type in DIGEST_EVENT_TYPES:
            ineligible += 1
            passthrough.append(event.id)
            continue
        envelope = {"type": event.event_type, "data": dict(event.data or {})}
        try:
            validate_connector_event(envelope)
        except ProvenanceError:
            invalid += 1
            passthrough.append(event.id)
            continue
        eligible.append((event.id, envelope))

    digests: list[ReaderDigest] = []
    flood_stats: dict[str, Any] = {}
    if eligible:
        result = preaggregate([envelope for _, envelope in eligible], config)
        flood_stats = result.stats
        # Map back by input index: external ids repeat across revisions.
        passthrough.extend(eligible[i][0] for i in result.passthrough_indexes)
        for digest, members, indexes in zip(
                result.digests, result.digest_members,
                result.digest_member_indexes, strict=True):
            digests.append(ReaderDigest(
                digest=digest,
                member_event_ids=[eligible[i][0] for i in indexes],
                member_external_ids=list(members),
            ))

    digested = sum(len(digest.member_event_ids) for digest in digests)
    return ReaderSelection(
        passthrough_event_ids=passthrough,
        digests=digests,
        stats={
            "input_events": len(events),
            "eligible_events": len(eligible),
            "ineligible_events": ineligible,
            "invalid_provenance_events": invalid,
            "passthrough_events": len(passthrough),
            "digest_events": len(digests),
            "digested_events": digested,
            "reader_events": len(passthrough) + len(digests),
            "flood": flood_stats,
        },
    )


_HEADLINE_FIELDS = ("subject", "title", "track_name", "name", "media_title",
                    "game_name", "merchant_clean")


def event_headline(event: Any) -> str | None:
    """One-line label for a connector event: subject/title/track only.

    Bodies, snippets, and descriptions never become headlines -- a brief
    or timeline line is a pointer to evidence, not a copy of it, and
    stranger text must not ride into ambient surfaces by that route.
    """
    data = event.data or {}
    for field_name in _HEADLINE_FIELDS:
        value = data.get(field_name)
        if isinstance(value, str) and value.strip():
            headline = value.strip()[:160]
            if field_name == "track_name" and data.get("artist_name"):
                headline = f"{headline} — {str(data['artist_name'])[:80]}"
            return headline
    return None


def connector_activity(
    events: list[Any], *, headline_cap: int = 8,
    config: FloodConfig | None = None,
) -> dict[str, Any] | None:
    """Flood-selected connector activity for ambient surfaces (brief).

    Reuses :func:`select_reader_events`: flood sessions collapse to
    digest counts (no bodies, no subjects), passthrough signal events
    (self-authored, direct mail/mentions, tombstones) surface as
    headlines with event ids so exact originals stay one search away.
    Returns ``None`` when the window holds no connector events, so
    briefs for lives without connectors are unchanged. Caller owns
    owner/visibility/suppression filtering of ``events``.
    """
    connector_events = [
        event for event in events
        if event.event_type in CONNECTOR_EVENT_TYPES
        and event.event_type not in DIGEST_EVENT_TYPES
    ]
    if not connector_events:
        return None
    selection = select_reader_events(connector_events, config)
    by_id = {event.id: event for event in connector_events}
    headlines: list[dict[str, Any]] = []
    for event_id in selection.passthrough_event_ids:
        event = by_id[event_id]
        data = event.data or {}
        headlines.append({
            "event_id": str(event.id),
            "event_type": event.event_type,
            "source": data.get("source"),
            "headline": event_headline(event),
            "authorship": data.get("authorship"),
            "deleted": bool(data.get("deleted")),
            "occurred_at": data.get("occurred_at") or data.get("start_time"),
        })
    headlines.sort(key=lambda item: str(item["occurred_at"] or ""), reverse=True)
    digests: list[dict[str, Any]] = []
    for reader_digest in selection.digests:
        data = reader_digest.digest["data"]
        container = data.get("container") or {}
        digests.append({
            "source": data.get("source"),
            "aggregated_type": data.get("aggregated_type"),
            "event_count": data.get("event_count"),
            "mention_count": data.get("mention_count"),
            "authorship_counts": data.get("authorship_counts"),
            "container": container.get("name") or container.get("id"),
            "label_counts": data.get("label_counts"),
            "text_included": False,
            "member_event_ids": [str(i) for i in reader_digest.member_event_ids],
        })
    return {
        "window_events": len(connector_events),
        "reader_events": selection.stats["reader_events"],
        "digested_events": selection.stats["digested_events"],
        "invalid_provenance_events": selection.stats["invalid_provenance_events"],
        "headlines": headlines[:headline_cap],
        "headlines_total": len(headlines),
        "digests": digests,
    }
