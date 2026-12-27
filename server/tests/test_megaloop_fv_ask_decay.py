"""FV ignorer pile decay/forgiveness (panel c35 top objection).

c35: ignorer pending 42/31 waiting 21/10, cold 26/20, aged decay
bucket never fired c33-c35 (waiting_by_reason={} every checkpoint).
Root cause pinned here: decay floors (0.35/0.8) sat below the
value scale (confidence x unlock 1.5-3), suppression partitioned
before decay, and a 14d window cannot cross a >14d age gate.
Synthetic only; silence ratifies/merges nothing.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.services.ask_quality import (
    ASK_LOAD_GATE,
    ask_load_gate,
    forgiveness_reason,
    plan_asks,
)
from app.services.ask_suppression import sweep_ask_decay

NOW = datetime(2027, 4, 2, 12, 0)


def _item(kind, title, *, age_days=0, confidence=None, priority="normal",
          consequential=False, payload=None, source_type="test",
          expires_at=None):
    return SimpleNamespace(
        id=uuid.uuid4(), kind=kind, title=title, payload=payload or {},
        confidence=confidence, priority=priority,
        consequential=consequential, source_type=source_type,
        source_id=uuid.uuid4(), expires_at=expires_at,
        created_at=NOW - timedelta(days=age_days), status="pending")


def _buckets(plan):
    return {c.representative.title: c.bucket_reason
            for c in plan.cards + plan.waiting}


def test_decay_fires_on_aged_c35_shapes():
    # Aged p2 shape: person/place det cards, consequential, 76d old,
    # value 1.3-2.1 -- old floors 0.35/0.8 could never decay these.
    greta = _item("inferred_structure", "looks like a person: Greta Lind",
                  age_days=76, confidence=0.65, consequential=True,
                  payload={"kind": "person", "label": "Greta Lind"},
                  expires_at=NOW - timedelta(days=62))
    kiln = _item("inferred_structure", "Kiln House", age_days=76,
                 confidence=0.7, consequential=True,
                 payload={"kind": "place", "label": "Kiln House"},
                 expires_at=NOW - timedelta(days=62))
    # Weakest model card: possible routine, value 0.945 -- also above
    # both old floors at any age.
    possible = _item("inferred_structure", "Maybe a routine",
                     age_days=20, payload={
                         "structure_kind": "routine", "label": "Maybe",
                         "confidence_word": "possible",
                         "evidence_refs": [1]})
    plan = plan_asks([greta, kiln, possible], now=NOW)
    assert plan.accounting()["waiting_by_reason"] == {"decayed": 2}
    buckets = _buckets(plan)
    assert buckets["looks like a person: Greta Lind"] == "decayed"
    assert buckets["Maybe a routine"] == "decayed"
    # Conf 0.70 at 76d: high-value persists front until the 90d tier.
    assert buckets["Kiln House"] == "front"
    acct = plan.accounting()
    assert acct["pending_age_buckets"]["46_90d"] == 2
    assert acct["oldest_pending_days"] == 76
    assert acct["accounted_rows"] == acct["pending_rows"] == 3


def test_high_value_persists_bounded_and_exemptions_hold():
    certain60 = _item("inferred_structure", "Certain job", age_days=60,
                      confidence=0.85, consequential=True,
                      payload={"kind": "employment", "label": "Job"})
    certain100 = _item("inferred_structure", "Certain old job",
                       age_days=100, confidence=0.85, consequential=True,
                       payload={"kind": "employment", "label": "Old job"})
    fresh_weak = _item("entity_merge", "Fresh weak merge?", age_days=13,
                       confidence=0.15, priority="low")
    attribution = _item("attribution_correction", "Are these yours?",
                        age_days=200, confidence=0.2,
                        payload={"held_count": 2})
    high = _item("entity_merge", "Important merge?", age_days=200,
                 confidence=0.2, priority="high")
    due = _item("source_obligation", "Pay licence", age_days=200,
                confidence=0.2, consequential=True,
                payload={"due_date": "2027-04-05"})
    plan = plan_asks(
        [certain60, certain100, fresh_weak, attribution, high, due],
        now=NOW)
    buckets = _buckets(plan)
    assert buckets["Certain job"] == "front"        # persists
    assert buckets["Certain old job"] == "decayed"  # but bounded
    assert buckets["Fresh weak merge?"] == "front"  # 14d ratify window
    assert buckets["Are these yours?"] == "front"
    assert buckets["Important merge?"] == "front"
    assert buckets["Pay licence"] == "front"
    assert plan.accounting()["accounted_rows"] == 6


def test_forgiveness_tiers_and_never_withdraw_exemptions():
    weak46 = _item("entity_merge", "weak46", age_days=46, confidence=0.4)
    mid91 = _item("inferred_structure", "mid91", age_days=91,
                  confidence=0.65, consequential=True,
                  payload={"kind": "person", "label": "Mid"})
    certain181 = _item("inferred_structure", "certain181", age_days=181,
                       confidence=0.85, consequential=True,
                       payload={"kind": "employment", "label": "Job"})
    certain100 = _item("inferred_structure", "certain100", age_days=100,
                       confidence=0.85,
                       payload={"kind": "employment", "label": "Job2"})
    sensitive = _item("claim_confirmation", "private", age_days=300,
                      confidence=0.2,
                      payload={"sensitive_category": "health"})
    attribution = _item("attribution_correction", "yours?", age_days=300,
                        confidence=0.2, payload={"held_count": 1})
    assert forgiveness_reason(weak46, now=NOW) == "decayed_low_value_45d"
    assert forgiveness_reason(mid91, now=NOW) == "decayed_stale_90d"
    assert forgiveness_reason(certain181, now=NOW) == \
        "decayed_ancient_180d"
    assert forgiveness_reason(certain100, now=NOW) is None
    assert forgiveness_reason(sensitive, now=NOW) is None
    assert forgiveness_reason(attribution, now=NOW) is None


def test_ask_load_gate_preregistered():
    assert ASK_LOAD_GATE["pending_bound_14d"] == 45
    assert ASK_LOAD_GATE["pending_bound_90d"] == 15
    # c35 ignorer 14d shape passes the bound; decay unmeasured in-window.
    ok = ask_load_gate(pending_rows=42, days_span=14, decayed_cards=0,
                       withdrawn_decay_rows=0, stale_weak_pending=0)
    assert ok["status"] == "PASS" and ok["decay_measured"] is False
    over = ask_load_gate(pending_rows=46, days_span=14, decayed_cards=0,
                         withdrawn_decay_rows=0, stale_weak_pending=0)
    assert over["status"] == "FAIL"
    # Aged c35 shape: bound passes, decay never fired -> FAIL (the bug).
    aged_dead = ask_load_gate(pending_rows=5, days_span=90,
                              decayed_cards=0, withdrawn_decay_rows=0,
                              stale_weak_pending=0)
    assert aged_dead["status"] == "FAIL"
    aged_live = ask_load_gate(pending_rows=3, days_span=90,
                              decayed_cards=1, withdrawn_decay_rows=4,
                              stale_weak_pending=0)
    assert aged_live["status"] == "PASS"
    assert aged_live["decay_rate"] == 1.0
    stale = ask_load_gate(pending_rows=3, days_span=90, decayed_cards=1,
                          withdrawn_decay_rows=4, stale_weak_pending=1)
    assert stale["status"] == "FAIL"


def _row(owner_id, kind, title, *, age_days, confidence=0.65,
         source_type="test", source_id=None, payload=None,
         consequential=False, expires_at=None, priority="normal"):
    return ReviewItem(
        user_id=owner_id, kind=kind, source_type=source_type,
        source_id=source_id or uuid.uuid4(), title=title,
        status="pending", payload=payload or {},
        consequential=consequential, confidence=confidence,
        priority=priority, expires_at=expires_at,
        created_at=NOW - timedelta(days=age_days),
        updated_at=NOW - timedelta(days=age_days))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_decay_sweep_withdraws_accounted_silence_decides_nothing(
        session, mock_user):
    structure = InferredStructure(
        owner_user_id=mock_user.id, kind="person", label="Greta Lind",
        state="proposed", existence_confidence=0.65,
        label_confidence=0.65, pattern={}, evidence_day_count=3,
        source_kinds=["mail"], derivation_key=f"fv:{uuid.uuid4().hex[:8]}",
        detector="test",
        last_evidence_at=NOW - timedelta(days=76))
    session.add(structure)
    await session.flush()
    rows = [
        # aged p1 shape: answered long ago, warehoused pending
        _row(mock_user.id, "inferred_structure", "Alder Hall",
             age_days=76, consequential=True,
             source_type="inferred_structure",
             payload={"kind": "place", "label": "Alder Hall",
                      "answered_check": {
                          "verdict": True,
                          "checked_at": (NOW - timedelta(days=60)
                                         ).isoformat()}}),
        # aged p2 shape: mid-confidence person, 91d -> withdrawn
        _row(mock_user.id, "inferred_structure",
             "looks like a person: Greta Lind", age_days=91,
             consequential=True, source_type="inferred_structure",
             source_id=structure.id,
             payload={"kind": "person", "label": "Greta Lind"}),
        # weak 46d -> withdrawn; certain 100d persists; fresh persists
        _row(mock_user.id, "entity_merge", "Weak old merge?",
             age_days=46, confidence=0.4),
        _row(mock_user.id, "inferred_structure", "Certain job",
             age_days=100, confidence=0.85, consequential=True,
             payload={"kind": "employment", "label": "Job"}),
        _row(mock_user.id, "entity_merge", "Fresh merge?", age_days=2,
             confidence=0.4),
        # exemptions never withdrawn
        _row(mock_user.id, "attribution_correction", "Are these yours?",
             age_days=300, confidence=0.2, payload={"held_count": 1}),
        _row(mock_user.id, "claim_confirmation", "Private claim",
             age_days=300, confidence=0.2,
             payload={"sensitive_category": "health"}),
        # answered yesterday: grace window, still pending/suppressed
        _row(mock_user.id, "claim_confirmation", "Just answered",
             age_days=20, payload={"answered_check": {
                 "verdict": True,
                 "checked_at": (NOW - timedelta(days=1)).isoformat()}}),
    ]
    session.add_all(rows)
    await session.commit()

    result = await sweep_ask_decay(session, mock_user.id, now=NOW)
    await session.commit()
    assert result["pending_before"] == 8
    assert result["withdrawn"] == 3
    assert result["pending_after"] == 5
    assert result["withdrawn_by_reason"] == {
        "moot_answered_by_data": 1, "decayed_stale_90d": 1,
        "decayed_low_value_45d": 1}
    for row in rows:
        await session.refresh(row)
    by_title = {r.title: r for r in rows}
    greta = by_title["looks like a person: Greta Lind"]
    assert greta.status == "dismissed"
    assert greta.payload["decay"]["by"] == "system_not_user"
    assert greta.payload["decay"]["reason"] == "decayed_stale_90d"
    assert greta.payload["decay"]["reask_after"] > NOW.isoformat()
    assert by_title["Certain job"].status == "pending"
    assert by_title["Are these yours?"].status == "pending"
    assert by_title["Private claim"].status == "pending"
    assert by_title["Just answered"].status == "pending"
    # Silence decided nothing: structure still merely proposed.
    await session.refresh(structure)
    assert structure.state == "proposed"
    # Idempotent: second sweep withdraws nothing new.
    again = await sweep_ask_decay(session, mock_user.id, now=NOW)
    assert again["withdrawn"] == 0 and again["pending_after"] == 5


@pytest.mark.asyncio
@pytest.mark.integration
async def test_det_reask_cooldown_until_new_evidence(session, mock_user):
    from app.services.inference import surface_proposals

    real_now = datetime.now(UTC).replace(tzinfo=None)
    structure = InferredStructure(
        owner_user_id=mock_user.id, kind="routine",
        label="Tuesday climbing gym", state="proposed",
        existence_confidence=0.65, label_confidence=0.65, pattern={},
        evidence_day_count=5, source_kinds=["calendar"],
        derivation_key=f"fv:{uuid.uuid4().hex[:8]}", detector="test",
        last_evidence_at=real_now - timedelta(days=91))
    session.add(structure)
    await session.flush()
    card = _row(
        mock_user.id, "inferred_structure",
        "Looks like a routine: Tuesday climbing gym", age_days=91,
        source_type="inferred_structure", source_id=structure.id,
        payload={"kind": "routine", "label": "Tuesday climbing gym"})
    card.created_at = real_now - timedelta(days=91)
    card.updated_at = card.created_at
    session.add(card)
    await session.commit()
    await sweep_ask_decay(session, mock_user.id, now=real_now)
    await session.commit()
    await session.refresh(card)
    assert card.status == "dismissed"

    # No new evidence: nightly surface must not re-mint/reopen it.
    await surface_proposals(session, mock_user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    assert card.status == "dismissed"

    # New evidence after the decay stamp: the question may return.
    structure.last_evidence_at = real_now + timedelta(days=1)
    session.add(structure)
    await session.commit()
    await surface_proposals(session, mock_user.id, labeller=False)
    await session.commit()
    await session.refresh(card)
    assert card.status == "pending"
