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
"""

import copy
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
    state.setdefault("seen_keys", [])
    state.setdefault("quarantine", [])
    state.setdefault("alarms", [])
    state.setdefault("baseline_rate", None)
    state.setdefault("totals", {"received": 0, "events": 0,
                                 "duplicates": 0, "quarantined": 0})
    return row, state


async def boundary_state_summary(
        session: AsyncSession, connection_id: uuid.UUID) -> dict[str, Any]:
    """Persisted boundary state, counts only (safe to surface)."""
    _row, state = await _load_state(session, connection_id)
    return {
        "seen_keys": len(state["seen_keys"]),
        "quarantined": len(state["quarantine"]),
        "alarms": len(state["alarms"]),
        "baseline_rate": state["baseline_rate"],
        "totals": state["totals"],
        "last_alarm": state["alarms"][-1] if state["alarms"] else None,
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
        seen_keys=seen, baseline_rate=state["baseline_rate"])
    alarm = monitor.observe(result) or result.alarm

    previous = set(state["seen_keys"])
    ordered_seen = [k for k in state["seen_keys"] if k in seen]
    ordered_seen += [k for k in seen if k not in previous]
    state["seen_keys"] = ordered_seen[-MAX_SEEN_KEYS:]
    for record in result.quarantined:
        state["quarantine"].append({
            "source": record.source, "index": record.index,
            "code": record.code, "reasons": record.reasons,
            "shape_fingerprint": record.shape_fingerprint,
            "sample": record.sample,
            "at": moment.isoformat(),
        })
    state["quarantine"] = state["quarantine"][-MAX_QUARANTINE:]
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
