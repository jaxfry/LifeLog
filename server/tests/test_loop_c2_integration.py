"""Cycle-2 integration: overlapping lane semantics stay coherent.

Sync lane: a full brief degraded to compact under budget flags
``shape_switched`` (never yields) and carries ``reminder_sync``.
Adversarial lane: compact brief carries the grant ``scope`` label
(yields at tiny budgets before due-today names). Integration keeps
both, with the scope label yielding before shape-switch metadata.
"""

import json
import uuid
from datetime import date

from app.services.brief_quality import render_compact

SYNC = {
    "last_phone_sync_at": "2026-12-25T07:00:00",
    "awaiting_phone_sync_count": 1,
    "missed_count": 0,
}


def _brief(max_chars: int) -> dict:
    return render_compact(
        moment="wake",
        due=[{"title": "Physics lab report", "due_date": "2026-12-25",
              "id": str(uuid.uuid4()), "protected": True}],
        needs_review=[], unreadable_captures=0, pending_inbox_count=0,
        today=date(2026, 12, 25), max_chars=max_chars,
        shape_switched=True, reminder_sync=SYNC, scope="whole_life",
    )


def test_compact_carries_scope_and_shape_switch_together() -> None:
    brief = _brief(1600)
    assert brief["scope"] == "whole_life"
    assert brief["shape_switched"] is True
    assert brief["requested_mode"] == "full"
    assert brief["reminder_sync"]["last_phone_sync_at"] == SYNC["last_phone_sync_at"]


def test_tiny_budget_scope_yields_shape_flag_never_does() -> None:
    brief = _brief(400)
    assert len(json.dumps(brief)) <= 400
    assert brief["shape_switched"] is True
    assert "scope" not in brief
    assert brief["open_commitments"], "due-today name outranks scope label"
