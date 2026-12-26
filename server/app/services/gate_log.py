"""Gate-outcome logging for threshold calibration (audit G3 / §D).

Every magic threshold in the inbox (bulk-accept confidence, semantic
regex blockers, far-future, abstention hints) was uncalibrated because
nothing recorded what the gate decided versus what the owner then did.
This module is the prerequisite for LEARN verdicts: one structured log
line per gate decision, plus a durable stamp on the review item's
payload so outcomes survive log rotation and can be queried per user.

Privacy: gate names, outcomes, scores, flags/blockers only — never
titles, quotes, or other life content.
"""

import json
from datetime import UTC, datetime
from typing import Any

from app.core.logger import get_logger

logger = get_logger("lifelog.gate_outcomes")


def _now_iso() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat()


def log_gate_outcome(
    gate: str,
    outcome: str,
    *,
    score: float | None = None,
    threshold: float | None = None,
    blockers: list[str] | tuple[str, ...] = (),
    flags: list[str] | tuple[str, ...] = (),
    item_kind: str | None = None,
    via: str | None = None,
) -> dict[str, Any]:
    """Emit one structured calibration record; returns it for stamping."""
    record: dict[str, Any] = {
        "gate": gate,
        "outcome": outcome,
        "score": score,
        "threshold": threshold,
        "blockers": list(blockers),
        "flags": list(flags),
        "item_kind": item_kind,
        "via": via,
        "at": _now_iso(),
    }
    logger.info("gate_outcome %s", json.dumps(record, sort_keys=True))
    return record


def stamp_gate_outcome(item: Any, record: dict[str, Any]) -> None:
    """Persist the outcome on the review item payload (no migration).

    Appends to ``payload["gate_outcomes"]`` so a bulk-skip followed by a
    single accept keeps both records — the override is the calibration
    signal.
    """
    payload = dict(item.payload or {})
    history = list(payload.get("gate_outcomes") or [])
    history.append(record)
    payload["gate_outcomes"] = history[-20:]
    item.payload = payload
