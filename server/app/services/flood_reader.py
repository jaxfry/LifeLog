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
