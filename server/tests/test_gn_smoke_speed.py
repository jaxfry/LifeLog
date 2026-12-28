"""GN smoke speed: call-count/cadence fixes, mock-only.

c37 profile (81e350b): cells 360-845s segment-elapsed, cheap
latency 55-80% of wall, brief phrasing 14/14 nights on p2,
ask_pipeline up to 25/cell, escalation 12-13/14 ignorer nights.
These tests pin the reductions; GN.md carries the arithmetic.
Nothing here egresses.
"""

import hashlib
import json
from datetime import datetime

import pytest

from app.core.config import settings
from app.models.files import Commitment
from app.services.ask_suppression import SWEEP_CHUNK
from app.services.model_layer import (
    EvidenceItem,
    build_evidence_packet,
    candidates_from_deterministic,
    purpose_max_tokens,
    standing_judge_items,
)
from app.services.model_wiring import run_brief_phrasing_for_owner
from app.services.stakes_gate import PHRASE_PROMPT_VERSION, FakeStakesClient

NOW = datetime(2027, 1, 4, 12, 0)


def _packet(rows):
    items = [EvidenceItem("src-1", "Coding Club session",
                          source_kind="calendar", subject_kind="self")]
    candidates = candidates_from_deterministic([{
        "id": r["id"], "kind": "project", "label": r["label"],
        "evidence_refs": ["src-1"], "count": r["days"],
        "source_kinds": ["calendar"], "state": "candidate",
        "judge_verdict": r.get("verdict"),
        "judge_evidence_days": r.get("stamp"),
    } for r in rows])
    return build_evidence_packet(items, candidates=candidates)


@pytest.mark.unit
def test_uncertain_rejudge_needs_material_growth():
    rows = [
        {"id": "1", "label": "Plus One", "days": 5,
         "verdict": "uncertain", "stamp": 4},
        {"id": "2", "label": "Plus Two", "days": 6,
         "verdict": "uncertain", "stamp": 4},
        {"id": "3", "label": "Merge Plus One", "days": 5,
         "verdict": "merge_into", "stamp": 4},
        {"id": "4", "label": "Fresh", "days": 3},
    ]
    labels = [i["label"] for i in standing_judge_items(_packet(rows))]
    # +1 evidence day no longer re-judges/re-escalates nightly;
    # +2 does; fresh rows judge immediately as before.
    assert labels == ["Plus Two", "Fresh"]


@pytest.mark.unit
def test_gn_budgets_and_timeouts():
    assert purpose_max_tokens("nightly_judge") == 3584
    assert purpose_max_tokens("nightly_judge_escalation") == 2560
    assert purpose_max_tokens("ask_pipeline") == 768
    assert SWEEP_CHUNK == 40
    assert settings.FIREWORKS_TIMEOUT_SECONDS == 75.0


@pytest.mark.asyncio
async def test_brief_phrasing_per_entry_cache(session, mock_user):
    cached = Commitment(
        owner_user_id=mock_user.id, title="Pay lab fee",
        status="planned", data={"due_date": "2027-01-05"})
    fresh = Commitment(
        owner_user_id=mock_user.id, title="Submit form",
        status="planned", data={"due_date": "2027-01-05"})
    session.add_all([cached, fresh])
    await session.commit()
    digest = hashlib.sha256(b"Pay lab fee|2027-01-05").hexdigest()
    cached.data = {**cached.data, "brief_line": {
        "text": "Pay the lab fee soon.", "source": "model",
        "prompt_version": PHRASE_PROMPT_VERSION, "hash": digest,
        "for_date": "2027-01-03"}}
    session.add(cached)
    await session.commit()
    client = FakeStakesClient(json.dumps({"lines": [
        {"id": str(fresh.id), "text": "Submit the form soon."}]}))
    result = await run_brief_phrasing_for_owner(
        session, mock_user.id, client=client, now=NOW)
    await session.commit()
    assert result["status"] == "complete"
    assert result["cached"] == 1 and result["lines"] == 2
    assert len(client.calls) == 1
    # Only the fresh entry egressed; the cached title did not.
    assert "Submit form" in client.calls[0]
    assert "Pay lab fee" not in client.calls[0]
    await session.refresh(cached)
    assert cached.data["brief_line"]["for_date"] == "2027-01-04"
