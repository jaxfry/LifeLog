"""CQ quarantine repair: inspect -> propose -> ratify -> replay.

BP built the boundary mechanics (redacted sample, mapping proposal,
ratification into a deterministic adapter) and BU/CC persisted
quarantine + the opt-in surface, but repair itself had no surface:
a drift alarm told the owner records were quarantined and nothing
could be done about it. This module is that surface's backend.

Rules carried from BP/BU/CC, unchanged:

- **No per-record LLM, no model call at all here.** The proposer is
  the deterministic local semantic matcher (BP ``FakeMappingModel``)
  over the *redacted* sample. A real mapping model would plug into
  the same protocol behind the egress gate; until a lane is enabled
  and ledgered, proposing spends zero egress and says so.
- **Banking local-only.** Banking samples are headers + types only;
  values never leave, and no payload from this module carries raw
  vault records or unredacted values for any source. Surfaced
  failure reasons are value-sanitized (adapter reasons can embed
  the offending value).
- **Ratification is explicit.** A proposal becomes a live adapter
  only on owner confirm + allowlists + every held-out quarantined
  record of that shape passing adapt -> normalize -> provenance
  hard gate (BP ``ratify_mapping``). Adapters are fingerprint-gated:
  they repair exactly the shape they were ratified on.
- **Replay is exactly-once.** Entries resolve pending ->
  replayed/duplicate only after their events durably land; the
  vault copy is then cleared. A crash between landing and state
  persist replays into the same stable external id, the same
  RawLog ingest key (stable ``external_revision``), and the same
  seen-key dedup, so the retry creates no second event.
"""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logger import get_logger
from app.models.sources import SourceConnection
from app.services.audit import record_audit
from app.services.connector_boundary_wiring import (
    MAX_ADAPTERS,
    MAX_PROPOSALS,
    MAX_SEEN_KEYS,
    SOURCE_BY_EXTENSION,
    boundary_context,
    load_boundary_state,
    pending_quarantine,
    persist_boundary_state,
    ratified_adapters,
    trim_quarantine,
)

logger = get_logger(__name__)

_QUOTED_RE = re.compile(r"'[^']*'|\"[^\"]*\"")


class RepairError(ValueError):
    """Repair-surface refusal with an HTTP status for the API layer."""

    def __init__(self, status: int, detail: str) -> None:
        self.status = status
        self.detail = detail
        super().__init__(detail)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def sanitize_reason(reason: Any) -> str:
    """Adapter reasons can embed raw values; surface shape, not values."""
    text = _QUOTED_RE.sub("<value>", str(reason))
    return text[:240]


def _source_for(connection: SourceConnection) -> str:
    source = SOURCE_BY_EXTENSION.get(connection.extension_id)
    if source is None:
        raise RepairError(
            400, f"no raw-shape adapter for {connection.extension_id!r}; "
                 "quarantine repair is not available for this source")
    return source


def _mappable_kinds(source: str) -> list[str]:
    from lifelog_sdk.connector_boundary import MAPPABLE_FIELDS

    return sorted(kind for (src, kind) in MAPPABLE_FIELDS if src == source)


def _groups(state: dict) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for entry in pending_quarantine(state):
        grouped.setdefault(str(entry.get("shape_fingerprint") or ""), []).append(entry)
    return grouped


def _redacted_group_sample(source: str, entries: list[dict]) -> dict | None:
    """Redacted sample for display/proposal; None if it cannot be shown safely."""
    from lifelog_sdk.connector_boundary import (
        EgressDeniedError,
        assert_sample_egress_allowed,
        redact_sample,
    )

    raws = [e["raw"] for e in entries if isinstance(e.get("raw"), dict)]
    if raws:
        sample = redact_sample(source, raws)
    else:
        # Legacy entries: only the stored (already redacted) sample
        # exists. Re-redact it rather than trusting stored state.
        stored = [e["sample"] for e in entries if isinstance(e.get("sample"), dict)]
        if not stored:
            return None
        sample = redact_sample(source, stored)
    try:
        # Consent=True here only means "owner may view their own
        # redacted sample locally"; nothing egresses. The PAN/email
        # scan inside the gate still applies, and banking must be
        # headers-only.
        assert_sample_egress_allowed(sample, consent=True)
    except EgressDeniedError:
        return None
    return sample


def _suggested_kind(source: str, sample: dict | None) -> str | None:
    """Deterministic local suggestion: kind whose required fields all map."""
    if not sample:
        return None
    from lifelog_sdk.connector_boundary import (
        REQUIRED_MAPPED_FIELDS,
        FakeMappingModel,
    )

    proposer = FakeMappingModel()
    best: tuple[tuple[int, int], str] | None = None
    for kind in _mappable_kinds(source):
        proposal = proposer.propose(sample, source, kind)
        required = REQUIRED_MAPPED_FIELDS[(source, kind)]
        mapped = len(required & set(proposal.field_map))
        if mapped != len(required):
            continue
        # Tie-break on total mapped fields: a play shape also maps
        # artist_name, an episode shape does not.
        score = (mapped, len(proposal.field_map))
        if best is None or score > best[0]:
            best = (score, kind)
    return best[1] if best else None


def _proposal_payload(stored: dict) -> dict:
    return {
        "id": stored.get("id"), "source": stored.get("source"),
        "kind": stored.get("kind"),
        "shape_fingerprint": stored.get("shape_fingerprint"),
        "field_map": stored.get("field_map") or {},
        "transforms": stored.get("transforms") or {},
        "external_id_path": stored.get("external_id_path"),
        "rationale": stored.get("rationale") or "",
        "status": stored.get("status"),
        "created_at": stored.get("created_at"),
        "holdout": stored.get("holdout") or {},
        "last_error": stored.get("last_error"),
        "proposer": "local_deterministic",
        "model_call": False, "egress": False,
    }


def _adapter_payload(stored: dict) -> dict:
    return {
        "id": stored.get("id"), "source": stored.get("source"),
        "kind": stored.get("kind"),
        "shape_fingerprint": stored.get("shape_fingerprint"),
        "field_map": stored.get("field_map") or {},
        "transforms": stored.get("transforms") or {},
        "external_id_path": stored.get("external_id_path"),
        "validated_on": stored.get("validated_on"),
        "ratified_at": stored.get("ratified_at"),
        "active": bool(stored.get("active", True)),
    }


def _drift_payload(state: dict) -> dict:
    totals = state["totals"]
    pending = len(pending_quarantine(state))
    alarms = state["alarms"]
    last = alarms[-1] if alarms else None
    acked_at = state.get("drift_acked_at")
    # Ack identity is the alarm itself, not a clock comparison:
    # alarm timestamps can be ahead of the acking clock (synthetic
    # batches, clock skew) and must still ack.
    unacked = bool(last) and not (
        state.get("drift_acked_alarm_at") == last.get("at")
        or (acked_at and str(acked_at) >= str(last.get("at") or "")))
    if pending and unacked:
        status = "drift_alarm_open"
        headline = (
            f"Shape drift suspected: {pending} record(s) quarantined "
            "and the latest drift alarm is unacknowledged. Inspect "
            "the redacted shape, propose a mapping, ratify it, then "
            "replay.")
    elif pending:
        status = "repair_pending"
        headline = (
            f"{pending} quarantined record(s) waiting for repair or "
            "dismissal; nothing was silently dropped or corrupted.")
    elif last:
        status = "repaired_or_dismissed"
        headline = (
            "No quarantined records pending. Past drift alarms are "
            "kept below as history.")
    else:
        status = "ok"
        headline = "No quarantine and no drift alarms for this source."
    received = totals.get("received") or 0
    return {
        "status": status, "headline": headline,
        "pending": pending,
        "baseline_rate": state.get("baseline_rate"),
        "overall_quarantine_rate": (
            (totals.get("quarantined") or 0) / received if received else 0.0),
        "totals": totals,
        "alarms": alarms[-10:],
        "alarm_count": len(alarms),
        "last_alarm": last,
        "unacknowledged_alarm": unacked,
        "drift_acked_at": acked_at,
    }


async def quarantine_inspect(
        session: AsyncSession, connection: SourceConnection) -> dict:
    """Redacted-shape inspection. Never returns vault records."""
    source = _source_for(connection)
    _row, state = await load_boundary_state(session, connection.id)
    groups = []
    for fingerprint, entries in sorted(_groups(state).items()):
        sample = _redacted_group_sample(source, entries)
        codes: dict[str, int] = {}
        reasons: list[str] = []
        for entry in entries:
            code = str(entry.get("code") or "unknown")
            codes[code] = codes.get(code, 0) + 1
            for reason in entry.get("reasons") or []:
                clean = sanitize_reason(reason)
                if clean not in reasons:
                    reasons.append(clean)
        replayable = sum(1 for e in entries if isinstance(e.get("raw"), dict))
        groups.append({
            "shape_fingerprint": fingerprint,
            "shape_paths": [p for p in fingerprint.split(",") if p],
            "count": len(entries),
            "replayable_count": replayable,
            "unreplayable_count": len(entries) - replayable,
            "codes": codes,
            "reasons": reasons[:5],
            "first_at": min((str(e.get("at") or "") for e in entries), default=None),
            "last_at": max((str(e.get("at") or "") for e in entries), default=None),
            "sample": sample,
            "sample_withheld": sample is None,
            "suggested_kind": _suggested_kind(source, sample),
            "entry_ids": [e["id"] for e in entries],
        })
    return {
        "connection_id": str(connection.id),
        "source": source,
        "enabled": bool((connection.config or {}).get("raw_boundary")),
        "mappable_kinds": _mappable_kinds(source),
        "groups": groups,
        "proposals": [_proposal_payload(p) for p in state["proposals"]
                      if isinstance(p, dict)],
        "adapters": [_adapter_payload(a) for a in state["adapters"]
                     if isinstance(a, dict)],
        "drift": _drift_payload(state),
        "egress": {
            "model_call": False, "values_leave_device": False,
            "banking_local_only": source == "banking",
            "note": (
                "Proposals are generated locally from the redacted "
                "sample by deterministic code; no model is called "
                "and nothing leaves this device. Banking samples "
                "are headers and types only."
                if source == "banking" else
                "Proposals are generated locally from the redacted "
                "sample by deterministic code; no model is called "
                "and nothing leaves this device."),
        },
    }


def _holdout_preview(source: str, kind: str, proposal, raws: list[dict],
                     connection: SourceConnection, *, now: datetime) -> dict:
    """Dry-run BP ratification gates locally; values stay on device."""
    from lifelog_sdk.connector_boundary import QuarantineError, ratify_mapping

    if not raws:
        return {"records": 0, "passed": 0, "pass": False,
                "failures": ["no replayable held-out records for this shape"]}
    try:
        adapter = ratify_mapping(
            proposal, raws, boundary_context(connection, now=now),
            user_ratified=True)
    except QuarantineError as exc:
        return {"records": len(raws), "passed": 0, "pass": False,
                "failures": [sanitize_reason(r) for r in exc.reasons[:5]]}
    return {"records": len(raws), "passed": adapter.validated_on,
            "pass": True, "failures": []}


async def propose_mapping(
        session: AsyncSession, connection: SourceConnection, *,
        fingerprint: str, kind: str,
        now: datetime | None = None) -> dict:
    """Local deterministic mapping proposal for one quarantined shape.

    Caller commits. Idempotent: re-proposing the same shape+kind
    returns the existing pending proposal instead of stacking copies.
    """
    from lifelog_sdk.connector_boundary import FakeMappingModel

    source = _source_for(connection)
    if kind not in _mappable_kinds(source):
        raise RepairError(
            400, f"kind {kind!r} has no mappable schema for {source}; "
                 f"choose one of {_mappable_kinds(source)}")
    moment = now or _now()
    _row, state = await load_boundary_state(session, connection.id)
    entries = _groups(state).get(fingerprint) or []
    if not entries:
        raise RepairError(404, "no pending quarantined records for that shape")
    raws = [e["raw"] for e in entries if isinstance(e.get("raw"), dict)]
    if not raws:
        raise RepairError(
            409, "these records were quarantined before the local "
                 "replay vault existed, so there is no held-out "
                 "record to validate a mapping against; re-poll or "
                 "re-import to recapture them, or dismiss the shape")
    sample = _redacted_group_sample(source, entries)
    if sample is None:
        raise RepairError(
            409, "redacted sample failed the egress safety scan; "
                 "refusing to propose from it")
    # The proposer sees only the redacted sample, exactly like a
    # model would; it runs locally, so no egress gate is spent.
    proposal = FakeMappingModel().propose(sample, source, kind)
    for stored in state["proposals"]:
        if (isinstance(stored, dict) and stored.get("status") == "proposed"
                and stored.get("shape_fingerprint") == fingerprint
                and stored.get("kind") == kind
                and stored.get("field_map") == proposal.field_map):
            return _proposal_payload(stored)
    stored = {
        "id": uuid.uuid4().hex, "source": source, "kind": kind,
        "shape_fingerprint": fingerprint,
        "field_map": proposal.field_map,
        "transforms": proposal.transforms,
        "external_id_path": proposal.external_id_path,
        "rationale": proposal.rationale,
        "status": "proposed", "created_at": moment.isoformat(),
        "holdout": _holdout_preview(
            source, kind, proposal, raws, connection, now=moment),
        "last_error": None,
    }
    state["proposals"] = [*state["proposals"], stored][-MAX_PROPOSALS:]
    await persist_boundary_state(session, connection, state, None, now=moment)
    await record_audit(
        session, owner_user_id=connection.user_id, actor_type="owner",
        action="connector_mapping_proposed",
        target_type="source_connection", target_id=connection.id,
        detail={"source": source, "kind": kind,
                "shape_fingerprint": fingerprint,
                "holdout_records": len(raws),
                "holdout_pass": stored["holdout"]["pass"],
                "model_call": False, "egress": False})
    return _proposal_payload(stored)


async def ratify_proposal(
        session: AsyncSession, connection: SourceConnection, *,
        proposal_id: str, confirm: bool,
        now: datetime | None = None) -> dict:
    """Owner-confirmed ratification into a deterministic adapter.

    Caller commits. Does not replay: replay is its own explicit,
    exactly-once step.
    """
    from lifelog_sdk.connector_boundary import (
        MappingProposal,
        QuarantineError,
        ratify_mapping,
    )

    if not confirm:
        raise RepairError(
            400, "ratifying a mapping adapter requires explicit "
                 "confirmation of its scope")
    source = _source_for(connection)
    moment = now or _now()
    _row, state = await load_boundary_state(session, connection.id)
    stored = next((p for p in state["proposals"]
                   if isinstance(p, dict) and p.get("id") == proposal_id), None)
    if stored is None:
        raise RepairError(404, "mapping proposal not found")
    if stored.get("status") != "proposed":
        raise RepairError(
            409, f"proposal is already {stored.get('status')}; "
                 "propose again for a new mapping")
    entries = _groups(state).get(str(stored.get("shape_fingerprint"))) or []
    raws = [e["raw"] for e in entries if isinstance(e.get("raw"), dict)]
    if not raws:
        raise RepairError(
            409, "no held-out quarantined records remain for this "
                 "shape; cannot ratify against nothing")
    proposal = MappingProposal(
        source=source, kind=str(stored.get("kind")),
        field_map=dict(stored.get("field_map") or {}),
        transforms=dict(stored.get("transforms") or {}),
        external_id_path=stored.get("external_id_path"),
        rationale=str(stored.get("rationale") or ""))
    try:
        adapter = ratify_mapping(
            proposal, raws, boundary_context(connection, now=moment),
            user_ratified=True)
    except QuarantineError as exc:
        stored["last_error"] = [sanitize_reason(r) for r in exc.reasons[:5]]
        await persist_boundary_state(
            session, connection, state, None, now=moment)
        raise RepairError(
            422, "mapping failed ratification: "
                 + "; ".join(stored["last_error"])) from exc
    adapter_record = {
        "id": uuid.uuid4().hex, "source": source, "kind": proposal.kind,
        "shape_fingerprint": stored.get("shape_fingerprint"),
        "field_map": proposal.field_map,
        "transforms": proposal.transforms,
        "external_id_path": proposal.external_id_path,
        "rationale": proposal.rationale,
        "validated_on": adapter.validated_on,
        "ratified_at": moment.isoformat(), "active": True,
        "proposal_id": proposal_id,
    }
    state["adapters"] = [*state["adapters"], adapter_record][-MAX_ADAPTERS:]
    stored["status"] = "ratified"
    stored["last_error"] = None
    await persist_boundary_state(session, connection, state, None, now=moment)
    await record_audit(
        session, owner_user_id=connection.user_id, actor_type="owner",
        action="connector_mapping_ratified",
        target_type="source_connection", target_id=connection.id,
        detail={"source": source, "kind": proposal.kind,
                "shape_fingerprint": stored.get("shape_fingerprint"),
                "validated_on": adapter.validated_on,
                "model_call": False, "egress": False})
    return {"adapter": _adapter_payload(adapter_record),
            "proposal": _proposal_payload(stored),
            "next_step": "Replay the quarantined records to land them "
                         "through this adapter exactly once."}


async def reject_proposal(
        session: AsyncSession, connection: SourceConnection, *,
        proposal_id: str, now: datetime | None = None) -> dict:
    """Caller commits."""
    _source_for(connection)
    moment = now or _now()
    _row, state = await load_boundary_state(session, connection.id)
    stored = next((p for p in state["proposals"]
                   if isinstance(p, dict) and p.get("id") == proposal_id), None)
    if stored is None:
        raise RepairError(404, "mapping proposal not found")
    if stored.get("status") == "proposed":
        stored["status"] = "rejected"
        await persist_boundary_state(
            session, connection, state, None, now=moment)
    return _proposal_payload(stored)


async def dismiss_quarantine(
        session: AsyncSession, connection: SourceConnection, *,
        fingerprint: str, now: datetime | None = None) -> dict:
    """Owner dismisses a pending shape; vault copies are cleared.

    Caller commits. Dismissal is a recorded disposition, never a
    silent drop: totals and entry history keep the count.
    """
    _source_for(connection)
    moment = now or _now()
    _row, state = await load_boundary_state(session, connection.id)
    dismissed = 0
    for entry in pending_quarantine(state):
        if str(entry.get("shape_fingerprint") or "") == fingerprint:
            entry["status"] = "dismissed"
            entry["raw"] = None
            entry["resolved_at"] = moment.isoformat()
            dismissed += 1
    if not dismissed:
        raise RepairError(404, "no pending quarantined records for that shape")
    state["totals"]["dismissed"] += dismissed
    trim_quarantine(state)
    await persist_boundary_state(session, connection, state, None, now=moment)
    await record_audit(
        session, owner_user_id=connection.user_id, actor_type="owner",
        action="connector_quarantine_dismissed",
        target_type="source_connection", target_id=connection.id,
        detail={"shape_fingerprint": fingerprint, "dismissed": dismissed})
    return {"dismissed": dismissed, "drift": _drift_payload(state)}


async def acknowledge_drift(
        session: AsyncSession, connection: SourceConnection, *,
        now: datetime | None = None) -> dict:
    """Caller commits."""
    _source_for(connection)
    moment = now or _now()
    _row, state = await load_boundary_state(session, connection.id)
    state["drift_acked_at"] = moment.isoformat()
    if state["alarms"]:
        state["drift_acked_alarm_at"] = state["alarms"][-1].get("at")
    await persist_boundary_state(session, connection, state, None, now=moment)
    return {"drift": _drift_payload(state)}


async def replay_quarantine(
        session: AsyncSession, connection: SourceConnection, *,
        fingerprint: str | None = None,
        now: datetime | None = None) -> dict:
    """Replay pending quarantined records through built-in + ratified
    adapters, landing fresh events in the ordinary RawLog pipeline.

    Exactly-once, in layers: stable external ids + persisted
    seen-keys dedup at the boundary; stable ``external_revision``
    makes the RawLog ingest key identical on a crash-retry even
    though ``observed_at`` would differ; entries are marked
    replayed/duplicate (vault cleared) only after their events
    land, and that state write is the final commit. A retry after
    any crash therefore creates no second event. Commits itself
    (``ingest_log`` commits per event, as in the poller path).
    """
    from app.services.context import copy_context
    from app.services.ingestion import ingest_log
    from app.workers.process import process_log
    from lifelog_sdk.connector_boundary import ingest_raw

    source = _source_for(connection)
    moment = now or _now()
    _row, state = await load_boundary_state(session, connection.id)
    seen = set(state["seen_keys"])
    adapters = ratified_adapters(state)
    counts = {"replayed": 0, "duplicates": 0, "still_quarantined": 0,
              "skipped_unreplayable": 0, "events_landed": 0}
    for entry in pending_quarantine(state):
        if fingerprint and str(entry.get("shape_fingerprint") or "") != fingerprint:
            continue
        raw = entry.get("raw")
        if not isinstance(raw, dict):
            counts["skipped_unreplayable"] += 1
            continue
        # Original observation time keeps the replayed event payload
        # deterministic across retries.
        try:
            observed = datetime.fromisoformat(str(entry.get("at")))
        except (TypeError, ValueError):
            observed = moment
        result = ingest_raw(
            source, [raw], boundary_context(connection, now=observed),
            seen_keys=seen, extra_adapters=adapters)
        entry["attempts"] = int(entry.get("attempts") or 0) + 1
        if result.quarantined:
            record = result.quarantined[0]
            entry["code"] = record.code
            entry["reasons"] = record.reasons
            entry["sample"] = record.sample
            entry["last_attempt_at"] = moment.isoformat()
            counts["still_quarantined"] += 1
            continue
        if not result.events:
            entry["status"] = "duplicate"
            entry["raw"] = None
            entry["resolved_at"] = moment.isoformat()
            entry["event_keys"] = result.duplicate_keys
            counts["duplicates"] += 1
            continue
        event_keys = []
        for event in result.events:
            external_id = str((event.get("data") or {}).get("external_id") or "")
            raw_log, was_created = await ingest_log(
                session, device_id=f"source:{connection.id}",
                extension_id=connection.extension_id,
                source_connection_id=connection.id,
                payload={"boundary_event": event},
                external_key=external_id or None,
                # Stable revision: same ingest key on crash-retry.
                external_revision=external_id or None)
            await copy_context(
                session, from_type="source_connection",
                from_id=connection.id, to_type="raw_log", to_id=raw_log.id)
            if was_created or raw_log.processing_status != "done":
                await process_log(session, raw_log.id)
            event_keys.append(f"{source}:{external_id}")
            counts["events_landed"] += 1 if was_created else 0
        entry["status"] = "replayed"
        entry["raw"] = None
        entry["resolved_at"] = moment.isoformat()
        entry["event_keys"] = event_keys
        counts["replayed"] += 1
    previous = set(state["seen_keys"])
    ordered = [k for k in state["seen_keys"] if k in seen]
    ordered += [k for k in seen if k not in previous]
    state["seen_keys"] = ordered[-MAX_SEEN_KEYS:]
    state["totals"]["replayed"] += counts["replayed"]
    state["totals"]["events"] += counts["events_landed"]
    trim_quarantine(state)
    await persist_boundary_state(session, connection, state, None, now=moment)
    await record_audit(
        session, owner_user_id=connection.user_id, actor_type="owner",
        action="connector_quarantine_replayed",
        target_type="source_connection", target_id=connection.id,
        detail={"source": source, "shape_fingerprint": fingerprint,
                **counts, "model_call": False, "egress": False})
    await session.commit()
    return {**counts, "drift": _drift_payload(state)}
