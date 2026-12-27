"""Integration-36 cross-walls: FU+FV+FW+FX+FY+FZ+GA+GB.

Semantic intersections the lane merges could not see alone:
FU judge verdicts x FV decay withdrawal (no double-withdraw,
resurrection guards compose, judge-keep lifts decay cooldown),
FW claim alias x GB export records, FX held source-split x FY
overflow attribution, FZ recall gate x held wall, GA held-out
arms + FW claim arms + FV/FX scorer gates co-present.
Synthetic only, no model, no network.
"""

import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.services.ask_suppression import sweep_ask_decay
from app.services.brief_quality import render_compact
from app.services.model_layer import apply_standing_judge_verdicts
from app.services.recall_gate import assess_evidence
from app.services.shared_device import (
    _alias_records,
    forget_owner_label,
    load_owner_alias_records,
    remember_owner_label,
)

NOW = datetime(2027, 1, 10, 3, 0)


def _structure(owner_id, label="Anime Lounge routine"):
    return InferredStructure(
        owner_user_id=owner_id, kind="routine", label=label,
        derivation_key=f"int36:{label.casefold()}", detector="routine",
        state="proposed", label_source="mechanical",
        existence_confidence=0.65, label_confidence=0.65,
        evidence_day_count=6, pattern={})


def _card(owner_id, structure, *, age_days=0):
    card = ReviewItem(
        user_id=owner_id, kind="inferred_structure",
        source_type="inferred_structure", source_id=structure.id,
        title=f"Looks like a routine: {structure.label}",
        status="pending", confidence=0.35,
        payload={"kind": "routine", "label": structure.label})
    card.created_at = NOW - timedelta(days=age_days)
    card.updated_at = card.created_at
    return card


def _standing(structure):
    return [{"candidate_id": str(structure.id), "kind": "routine",
             "label": structure.label}]


@pytest.mark.asyncio
async def test_fu_drop_then_fv_sweep_no_double_withdraw(
        session, mock_user):
    structure = _structure(mock_user.id)
    session.add(structure)
    await session.flush()
    card = _card(mock_user.id, structure, age_days=100)
    session.add(card)
    await session.commit()
    counts = await apply_standing_judge_verdicts(
        session, mock_user.id, _standing(structure),
        {"verdicts": [{"kind": "routine", "label": structure.label,
                       "verdict": "drop", "reason": "texture"}]},
        kept_labels=set(), now=NOW)
    await session.commit()
    assert counts["cards_retired"] == 1
    # FV sweep sees only pending rows: retired card is not
    # re-withdrawn, decay stamp never overwrites judge accounting.
    sweep = await sweep_ask_decay(session, mock_user.id, now=NOW)
    await session.commit()
    assert sweep["withdrawn"] == 0
    await session.refresh(card)
    assert card.payload["retired_reason"] == "judge_drop"
    assert "decay" not in card.payload
    await session.refresh(structure)
    assert structure.state == "withdrawn"
    assert structure.pattern["judge"]["verdict"] == "drop"


@pytest.mark.asyncio
async def test_fv_decay_then_fu_drop_preserves_decay_stamp(
        session, mock_user):
    structure = _structure(mock_user.id, "Tuesday climbing gym")
    session.add(structure)
    await session.flush()
    card = _card(mock_user.id, structure, age_days=100)
    session.add(card)
    await session.commit()
    sweep = await sweep_ask_decay(session, mock_user.id, now=NOW)
    await session.commit()
    assert sweep["withdrawn"] == 1
    # Structure undecided by decay; judge may still drop it, but
    # the already-dismissed card is not retired a second time and
    # its decay audit stamp survives.
    counts = await apply_standing_judge_verdicts(
        session, mock_user.id, _standing(structure),
        {"verdicts": [{"kind": "routine", "label": structure.label,
                       "verdict": "drop", "reason": "texture"}]},
        kept_labels=set(), now=NOW + timedelta(days=1))
    await session.commit()
    assert counts["drop"] == 1 and counts["cards_retired"] == 0
    await session.refresh(card)
    assert card.payload["decay"]["by"] == "system_not_user"
    assert "retired_reason" not in card.payload
    await session.refresh(structure)
    assert structure.state == "withdrawn"
    assert structure.pattern["withdrawn_reason"] == "judge_drop"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_judge_keep_after_decay_lifts_cooldown(
        session, mock_user):
    from app.services.inference import surface_proposals

    real_now = datetime.now(UTC).replace(tzinfo=None)
    structure = _structure(mock_user.id, "Wednesday pottery class")
    structure.last_evidence_at = real_now - timedelta(days=100)
    session.add(structure)
    await session.flush()
    card = _card(mock_user.id, structure, age_days=100)
    card.created_at = real_now - timedelta(days=100)
    card.updated_at = card.created_at
    session.add(card)
    await session.commit()
    await sweep_ask_decay(session, mock_user.id, now=real_now)
    await session.commit()
    await session.refresh(card)
    assert card.status == "dismissed"
    # No new evidence, no judge verdict: cooldown holds.
    await surface_proposals(session, mock_user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    assert card.status == "dismissed"
    # Judge-keep stamped after the decay withdrawal is a fresh
    # adjudication: FU gate lifted, FV cooldown must not re-hold.
    counts = await apply_standing_judge_verdicts(
        session, mock_user.id, _standing(structure),
        {"verdicts": [{"kind": "routine", "label": structure.label,
                       "verdict": "keep", "reason": "recurring"}]},
        kept_labels=set(), now=real_now + timedelta(hours=1))
    await session.commit()
    assert counts["keep"] == 1
    await surface_proposals(session, mock_user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    assert card.status == "pending"


@pytest.mark.asyncio
async def test_fw_claim_alias_exports_and_restores_removable(
        session, mock_user):
    # FW: alias learned by a claim decision, scoped to it.
    assert await remember_owner_label(
        session, mock_user.id, "Robin Ashford",
        scope="claim", decision_id="dec-1")
    await session.commit()
    records = await load_owner_alias_records(session, mock_user.id)
    assert records[0]["scope"] == "claim"
    # GB: export carries the label (scope provenance does not ride
    # the archive -- named residual); restored alias lands legacy.
    exported = [r["label"] for r in records]
    assert exported == ["Robin Ashford"]
    restored = _alias_records(json.dumps(exported))
    assert restored == [{"label": "Robin Ashford", "scope": "legacy",
                         "decision_id": None, "learned_at": None}]
    # Undo-scoped removal still works pre-restore; unscoped
    # removal (owner act) works either way -- never stuck.
    assert await forget_owner_label(
        session, mock_user.id, "Robin Ashford",
        only_decision_id="dec-1")
    await session.commit()
    assert await load_owner_alias_records(session, mock_user.id) == []


@pytest.mark.unit
def test_fx_held_split_and_fy_attribution_compose():
    brief = render_compact(
        moment="wake", due=[], needs_review=[],
        unreadable_captures=0, pending_inbox_count=7, max_chars=900,
        overflow={"overdue": 1, "unaccepted_due": 2},
        overflow_items=[{"bucket": "overdue", "ref": "commitment-1",
                         "due": "2027-01-09"}],
        today=NOW.date(), adaptive=True,
        held_due={"count": 2, "window": "due_soon",
                  "message": "2 held items due soon"},
        unaccepted_due=[], unaccepted_due_count=0)
    # FX: held subset labelled for counted-gate source split.
    assert brief["overflow"]["held_due_count"] == 2
    # FY: same fold attributed count-only, no ref/title leaks.
    held = [i for i in brief["overflow_items"] if i.get("count_only")]
    assert held == [{"bucket": "unaccepted_due", "count_only": 2,
                     "reason": "held_wall"}]
    assert "Robin" not in str(brief["overflow_items"])


@pytest.mark.unit
def test_fz_gate_abstains_on_held_near_miss():
    # Held-wall shape: own evidence must not satisfy a question
    # about the held person's fact (anchor co-occurrence, FZ).
    decision = assess_evidence(
        "What is Robin's budget?",
        ["I set my budget for groceries this month.",
         "Robin mentioned the workshop schedule on Tuesday."])
    assert not decision.passed


@pytest.mark.unit
def test_ga_fw_fv_fx_harness_gates_co_present():
    sim = Path(__file__).resolve().parents[2] / "megaloop" / "sim"
    sys.path.insert(0, str(sim))
    try:
        from harness2 import score
        from harness2.arms import ARMS, PREREGISTERED_GATES
    finally:
        sys.path.remove(str(sim))
    # GA held-out + FW claim arms all in the shared harness.
    assert {"typical_fresh", "ignorer_fresh",
            "ignorer_never_ratified", "caps_x1",
            "shared_cueless_zero_provenance",
            "claim_owner", "claim_mistaken",
            "claim_rubberstamp", "claim_undo"} <= set(ARMS)
    assert PREREGISTERED_GATES
    # FV ask-load + FX counted gate + GA caps + FW claim metrics
    # all wired in the scorer (old evidence = UNMEASURED, not PASS).
    assert score._ask_load({}, start=NOW.date(),
                           days=90)["status"] == "UNMEASURED"
    src = Path(score.__file__).read_text()
    for token in ("counted_gate", "ask_load", "confirmed_claim_",
                  "zero_provenance_absorption", "_caps_block"):
        assert token in src, token
