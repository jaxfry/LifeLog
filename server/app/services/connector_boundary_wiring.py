"""BU connector-poller wiring: BP ``ingest_raw`` with persisted state.

BP shipped the boundary API with caller-owned ``seen_keys`` and an
in-memory ``QuarantineRateMonitor``; pollers still fed kind-records
straight to ``normalize_connector``. This module is the persisted
caller, per source connection:

- dedup keys, quarantined records (redacted samples only, as BP
  produces them), monitor baseline and drift alarms persist in a
  dedicated ``SourceCheckpoint`` stream (``connector_boundary``) --
  no migration, and the acquisition cursor stream is untouched.
- A connection opts in explicitly: ``config.raw_boundary = true``
  plus ``config.boundary_ctx`` (self_ids / source_timezone /
  banking_date_format / currency -- facts adapters may not guess).
  Without the opt-in, poller payloads keep the legacy kind-record
  path byte-for-byte. With it, envelope payloads are raw provider
  records; fresh boundary events ride the ordinary RawLog pipeline
  as ``{"boundary_event": ...}`` payloads the extension processor
  passes through (provenance still validated in ``process_log``).
- Quarantined/duplicate records are accounted in persisted state,
  never silently dropped and never batch-killing; a drift alarm
  writes a content-free audit row. The checkpoint still advances:
  quarantine is a recorded disposition, not a retry loop.
- State persists only after fresh events durably land
  (``persist=False`` + ``persist_boundary_state`` in the poller), so
  a crash mid-page cannot dedup away events that never ingested.

CQ quarantine repair: quarantined records also persist in a local
vault (``raw``, scrubbed of PANs/secrets, size-capped) inside the
same checkpoint state, because the redacted sample alone cannot be
replayed into real values. The vault never leaves this module's
state: no API returns it, the checkpoints endpoint and the poller
sandbox exclude the boundary stream, disconnect-erase deletes the
checkpoint, and a resolved entry's vault copy is cleared. Ratified
mapping adapters (CQ) persist here too and run, fingerprint-gated,
on future batches.
"""

import copy
import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from sqlmodel import select

from app.core.logger import get_logger
from app.models.sources import SourceCheckpoint, SourceConnection
from app.services.audit import record_audit

logger = get_logger(__name__)

BOUNDARY_STREAM = "connector_boundary"
MAX_SEEN_KEYS = 5000
MAX_QUARANTINE = 200
MAX_ALARMS = 50
MAX_VAULT_BYTES = 16_384
MAX_PROPOSALS = 50
MAX_ADAPTERS = 50

_VAULT_SECRET_KEYS = frozenset({
    "password", "token", "access_token", "refresh_token", "secret",
    "api_key", "authorization", "client_secret"})
_VAULT_CARD_KEYS = frozenset({
    "pan", "card_number", "account_number", "cardnumber"})
_PAN_CANDIDATE_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _luhn_ok(digits: str) -> bool:
    total, double = 0, False
    for char in reversed(digits):
        value = int(char) * (2 if double else 1)
        total += value - 9 if value > 9 else value
        double = not double
    return total % 10 == 0


def _scrub_vault_value(key: str, value: Any) -> Any:
    lowered = key.casefold()
    if lowered in _VAULT_SECRET_KEYS:
        return "<redacted>"
    if isinstance(value, dict):
        return {str(k): _scrub_vault_value(str(k), v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_vault_value(key, v) for v in value]
    if lowered in _VAULT_CARD_KEYS and value is not None:
        digits = re.sub(r"\D", "", str(value))
        return f"****{digits[-4:]}" if len(digits) >= 4 else "<redacted>"
    if isinstance(value, str):
        def _mask(match: re.Match[str]) -> str:
            digits = re.sub(r"\D", "", match.group(0))
            if 13 <= len(digits) <= 19 and _luhn_ok(digits):
                return f"****{digits[-4:]}"
            return match.group(0)
        return _PAN_CANDIDATE_RE.sub(_mask, value)
    return value


def vault_record(raw: Any) -> tuple[dict | None, str | None]:
    """Local replay copy of a quarantined record, or (None, reason).

    Scrubbed before storage: full PANs become ****last4 (the last-4
    transform still works on replay), secret-named fields are
    redacted, oversized/non-JSON records are not vaulted at all and
    stay inspect-only.
    """
    if not isinstance(raw, dict):
        return None, "record is not an object"
    scrubbed = _scrub_vault_value("", raw)
    try:
        encoded = json.dumps(scrubbed, sort_keys=True)
    except (TypeError, ValueError):
        return None, "record is not JSON-serializable"
    if len(encoded.encode()) > MAX_VAULT_BYTES:
        return None, f"record exceeds {MAX_VAULT_BYTES}-byte vault cap"
    return scrubbed, None


def _entry_id(entry: dict) -> str:
    if entry.get("id"):
        return str(entry["id"])
    # Legacy (pre-CQ) entries have no id; derive a stable one so the
    # surface can address them before anything rewrites state.
    seed = json.dumps(
        {k: entry.get(k) for k in
         ("at", "index", "code", "shape_fingerprint", "sample")},
        sort_keys=True, default=str)
    return "legacy-" + hashlib.sha256(seed.encode()).hexdigest()[:16]


def normalize_state(state: dict) -> dict:
    """Fill CQ defaults into persisted/legacy boundary state in place."""
    state.setdefault("seen_keys", [])
    state.setdefault("quarantine", [])
    state.setdefault("alarms", [])
    state.setdefault("baseline_rate", None)
    state.setdefault("proposals", [])
    state.setdefault("adapters", [])
    state.setdefault("drift_acked_at", None)
    state.setdefault("drift_acked_alarm_at", None)
    totals = state.setdefault("totals", {})
    for key in ("received", "events", "duplicates", "quarantined",
                "replayed", "dismissed", "quarantine_dropped"):
        totals.setdefault(key, 0)
    for entry in state["quarantine"]:
        if isinstance(entry, dict):
            entry["id"] = _entry_id(entry)
            entry.setdefault("status", "pending")
            entry.setdefault("raw", None)
            entry.setdefault("attempts", 0)
    return state


def pending_quarantine(state: dict) -> list[dict]:
    return [e for e in state.get("quarantine", [])
            if isinstance(e, dict) and e.get("status", "pending") == "pending"]


def trim_quarantine(state: dict) -> None:
    """Cap quarantine, dropping resolved entries before pending ones."""
    entries = state["quarantine"]
    while len(entries) > MAX_QUARANTINE:
        resolved = next(
            (i for i, e in enumerate(entries)
             if e.get("status", "pending") != "pending"), None)
        if resolved is not None:
            entries.pop(resolved)
        else:
            entries.pop(0)
            state["totals"]["quarantine_dropped"] += 1


def ratified_adapters(state: dict) -> list:
    """Persisted CQ adapters as fingerprint-gated callables.

    Stored mappings are re-validated against the BP allowlists on
    every load: state that maps a non-allowlisted field (authorship,
    sensitivity) or names a non-allowlisted transform never runs,
    however it got into the checkpoint.
    """
    from lifelog_sdk.connector_boundary import (
        MAPPABLE_FIELDS,
        REQUIRED_MAPPED_FIELDS,
        TRANSFORMS,
        MappingProposal,
        QuarantineError,
        RatifiedAdapter,
        shape_fingerprint,
    )

    adapters = []
    for stored in state.get("adapters", []):
        if not isinstance(stored, dict) or not stored.get("active", True):
            continue
        source, kind = stored.get("source"), stored.get("kind")
        field_map = stored.get("field_map") or {}
        transforms = stored.get("transforms") or {}
        key = (source, kind)
        if key not in MAPPABLE_FIELDS:
            continue
        if not set(field_map) <= MAPPABLE_FIELDS[key]:
            continue
        if not REQUIRED_MAPPED_FIELDS[key] <= set(field_map):
            continue
        if not set(transforms.values()) <= set(TRANSFORMS):
            continue
        if not all(isinstance(v, str) and v for v in field_map.values()):
            continue
        adapter = RatifiedAdapter(
            proposal=MappingProposal(
                source=source, kind=kind, field_map=dict(field_map),
                transforms=dict(transforms),
                external_id_path=stored.get("external_id_path"),
                rationale=str(stored.get("rationale") or "")),
            validated_on=int(stored.get("validated_on") or 0))
        fingerprint = stored.get("shape_fingerprint")

        def _gated(raw, ctx, _adapter=adapter, _fingerprint=fingerprint):
            # A ratified adapter repairs exactly the shape it was
            # ratified on; a different drift shape quarantines again
            # instead of being force-mapped into the wrong kind.
            if _fingerprint and shape_fingerprint(raw) != _fingerprint:
                raise QuarantineError(
                    "unknown_shape",
                    ["shape does not match ratified adapter fingerprint"])
            return _adapter(raw, ctx)

        adapters.append(_gated)
    return adapters

# Extension id -> BP raw-adapter source name.
SOURCE_BY_EXTENSION = {
    "com.lifelog.spotify": "spotify",
    "com.lifelog.anilist": "anilist",
    "com.lifelog.teams": "teams",
    "com.lifelog.discord": "discord",
    "com.lifelog.banking": "banking",
    "com.lifelog.transit": "transit",
}


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def boundary_source_for(connection: SourceConnection) -> str | None:
    """BP source name when this connection opted into raw boundary.

    Integration-13 fail-closed: opting in on an extension with no raw
    adapter is a config error, never a silent fall-through to the
    legacy kind-record path (raw provider records must not enter
    normalize_connector unadapted). The poller surfaces the raise as
    a visible connection error.
    """
    config = connection.config or {}
    if not config.get("raw_boundary"):
        return None
    source = SOURCE_BY_EXTENSION.get(connection.extension_id)
    if source is None:
        raise ValueError(
            f"no raw-shape adapter for {connection.extension_id!r}; "
            "raw_boundary cannot be enabled for this source")
    return source


def boundary_context(connection: SourceConnection, *, now: datetime):
    from lifelog_sdk.connector_boundary import BoundaryContext

    raw = (connection.config or {}).get("boundary_ctx") or {}
    return BoundaryContext(
        observed_at=now.replace(tzinfo=UTC).isoformat().replace(
            "+00:00", "Z"),
        self_ids=dict(raw.get("self_ids") or {}),
        self_display_name=raw.get("self_display_name"),
        source_timezone=raw.get("source_timezone"),
        banking_date_format=raw.get("banking_date_format"),
        currency=raw.get("currency"),
    )


async def _load_state(
        session: AsyncSession,
        connection_id: uuid.UUID) -> tuple[SourceCheckpoint | None, dict]:
    row = (await session.execute(select(SourceCheckpoint).where(
        SourceCheckpoint.connection_id == connection_id,
        SourceCheckpoint.stream == BOUNDARY_STREAM))).scalars().first()
    # Deep copy: nested in-place mutation of a JSONB dict is invisible
    # to SQLAlchemy change tracking, so a shallow copy would silently
    # fail to persist totals/quarantine on later batches.
    state = copy.deepcopy(row.value or {}) if row is not None else {}
    return row, normalize_state(state)


# CQ repair service shares the persisted-state loader.
load_boundary_state = _load_state


async def boundary_state_summary(
        session: AsyncSession, connection_id: uuid.UUID) -> dict[str, Any]:
    """Persisted boundary state, counts only (safe to surface)."""
    _row, state = await _load_state(session, connection_id)
    return {
        "seen_keys": len(state["seen_keys"]),
        # Pending only: resolved entries stay as disposition history,
        # they are not still quarantined.
        "quarantined": len(pending_quarantine(state)),
        "quarantine_history": len(state["quarantine"]),
        "proposals_pending": sum(
            1 for p in state["proposals"]
            if isinstance(p, dict) and p.get("status") == "proposed"),
        "adapters_active": sum(
            1 for a in state["adapters"]
            if isinstance(a, dict) and a.get("active", True)),
        "alarms": len(state["alarms"]),
        "baseline_rate": state["baseline_rate"],
        "totals": state["totals"],
        "last_alarm": state["alarms"][-1] if state["alarms"] else None,
        "drift_acked_at": state["drift_acked_at"],
    }


async def persist_boundary_state(
        session: AsyncSession, connection: SourceConnection,
        state: dict[str, Any], alarm_payload: dict | None, *,
        now: datetime | None = None) -> None:
    """Write boundary state + drift-alarm audit. Caller commits."""
    moment = now or _now()
    row, _old = await _load_state(session, connection.id)
    if row is None:
        row = SourceCheckpoint(
            connection_id=connection.id, stream=BOUNDARY_STREAM)
    row.value = state
    flag_modified(row, "value")
    row.version += 1
    row.updated_at = moment
    session.add(row)
    await session.flush()
    if alarm_payload is not None:
        await record_audit(
            session, owner_user_id=connection.user_id, actor_type="system",
            action="connector_drift_alarm",
            target_type="source_connection", target_id=connection.id,
            detail={"source": alarm_payload["source"],
                    "total": alarm_payload["total"],
                    "quarantined": alarm_payload["quarantined"],
                    "quarantine_rate": alarm_payload["quarantine_rate"],
                    "baseline_rate": alarm_payload["baseline_rate"],
                    "reason_codes": alarm_payload["reason_codes"]})


async def ingest_raw_for_connection(
        session: AsyncSession, connection: SourceConnection,
        records: list[Any], *, now: datetime | None = None,
        persist: bool = True,
) -> dict[str, Any]:
    """One raw batch through BP. Caller commits.

    Returns fresh events plus accounting; raises only when the
    connection has no raw adapter (a config error, fail-closed --
    raw records must never fall through to the kind-record path).
    ``persist=False`` defers the state write (returned as ``_state``)
    until the caller has durably ingested the fresh events.
    """
    from lifelog_sdk.connector_boundary import (
        QuarantineRateMonitor,
        ingest_raw,
    )

    moment = now or _now()
    source = SOURCE_BY_EXTENSION.get(connection.extension_id)
    if source is None:
        raise ValueError(
            f"no raw-shape adapter for {connection.extension_id!r}; "
            "raw_boundary cannot be enabled for this source")
    _row, state = await _load_state(session, connection.id)
    seen = set(state["seen_keys"])
    monitor = QuarantineRateMonitor()
    if state["baseline_rate"] is not None:
        monitor._baseline[source] = float(state["baseline_rate"])
    result = ingest_raw(
        source, records, boundary_context(connection, now=moment),
        seen_keys=seen, baseline_rate=state["baseline_rate"],
        extra_adapters=ratified_adapters(state))
    alarm = monitor.observe(result) or result.alarm

    previous = set(state["seen_keys"])
    ordered_seen = [k for k in state["seen_keys"] if k in seen]
    ordered_seen += [k for k in seen if k not in previous]
    state["seen_keys"] = ordered_seen[-MAX_SEEN_KEYS:]
    for record in result.quarantined:
        raw = records[record.index] if record.index < len(records) else None
        vault, vault_reason = vault_record(raw)
        state["quarantine"].append({
            "id": uuid.uuid4().hex,
            "source": record.source, "index": record.index,
            "code": record.code, "reasons": record.reasons,
            "shape_fingerprint": record.shape_fingerprint,
            "sample": record.sample,
            "at": moment.isoformat(),
            "status": "pending", "attempts": 0,
            # Local replay vault; never surfaced by any API.
            "raw": vault, "raw_unavailable_reason": vault_reason,
        })
    trim_quarantine(state)
    state["baseline_rate"] = monitor.baseline(source)
    totals = state["totals"]
    totals["received"] += result.total
    totals["events"] += len(result.events)
    totals["duplicates"] += len(result.duplicate_keys)
    totals["quarantined"] += len(result.quarantined)
    alarm_payload = None
    if alarm is not None:
        alarm_payload = {
            "source": alarm.source, "total": alarm.total,
            "quarantined": alarm.quarantined,
            "quarantine_rate": alarm.quarantine_rate,
            "baseline_rate": alarm.baseline_rate,
            "reason_codes": alarm.reason_codes,
            "message": alarm.message, "at": moment.isoformat(),
        }
        state["alarms"] = [*state["alarms"], alarm_payload][-MAX_ALARMS:]
    if persist:
        await persist_boundary_state(
            session, connection, state, alarm_payload, now=moment)
    return {
        "source": source, "events": result.events,
        "total": result.total, "duplicates": len(result.duplicate_keys),
        "quarantined": len(result.quarantined),
        "alarm": alarm_payload,
        "baseline_rate": state["baseline_rate"],
        "_state": state, "_alarm_payload": alarm_payload,
    }
