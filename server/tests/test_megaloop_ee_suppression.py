"""EE suppression producers: BR verdicts + live already-decided.

c28 suppressed 0/0/0/0 with ignorer piles 59/46: answered
markers stamped by nobody, payload.state absent on real cards,
stale ceiling below the value scale and age outside the 14d
window. Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import InferredStructure
from app.models.kernel import Entity
from app.services.ask_quality import plan_asks
from app.services.ask_suppression import (
    live_decided_reasons,
    sweep_answered_suppression,
)

NOW = datetime(2027, 1, 20, 12, 0)


def _item(kind, title, *, age_days=0, confidence=0.9, priority="normal",
          consequential=False, payload=None, source_type="test",
          expires_at=None):
    return SimpleNamespace(
        id=uuid.uuid4(), kind=kind, title=title, payload=payload or {},
        confidence=confidence, priority=priority,
        consequential=consequential, source_type=source_type,
        source_id=uuid.uuid4(), expires_at=expires_at,
        created_at=NOW - timedelta(days=age_days), status="pending")


def _s1(payload=None):
    return _item(
        "source_obligation", "Licence renewal payment",
        consequential=True,
        payload={"due_date": "2027-01-21",
                 "ask_ledger": {"s1_named": True},
                 "s1_metadata": {"eligible_named_s1": True},
                 **(payload or {})})


def test_planner_verdicts_and_decided_inputs_with_accounting():
    answered = _item("inferred_structure", "Tuesday climbing gym",
                     payload={"kind": "routine",
                              "label": "Tuesday climbing gym"})
    decided = _item("inferred_structure", "Old job cluster",
                    payload={"kind": "employment", "label": "Old job"})
    checked_live = _item("entity_merge", "Merge fresh person?")
    fresh = _item("entity_merge", "Merge other fresh person?")
    plan = plan_asks(
        [answered, decided, checked_live, fresh], now=NOW,
        answered_verdicts={str(answered.id): True,
                           str(checked_live.id): False},
        decided_reasons={str(decided.id): "already_ratified"})
    assert plan.suppressed_reasons == {
        str(answered.id): "answered_by_data",
        str(decided.id): "already_ratified",
    }
    acct = plan.accounting()
    assert acct["suppressed_by_reason"] == {
        "answered_by_data": 1, "already_ratified": 1}
    # Checked-vs-never-checked: 2 verdicts on record, fresh unchecked.
    assert acct["answered_checked_rows"] == 2
    assert acct["accounted_rows"] == acct["pending_rows"] == 4


def test_attribution_and_s1_never_suppressed_any_reason():
    attribution = _item(
        "attribution_correction", "Are these yours?",
        payload={"held_count": 3, "answered_by_data": True,
                 "state": "ratified"},
        expires_at=NOW - timedelta(days=1))
    s1 = _s1({"answered_check": {"verdict": True,
                                 "checked_at": NOW.isoformat()}})
    plan = plan_asks(
        [attribution, s1], now=NOW,
        answered_verdicts={str(attribution.id): True,
                           str(s1.id): True},
        decided_reasons={str(attribution.id): "already_ratified",
                         str(s1.id): "already_completed"})
    assert plan.suppressed == []
    assert {c.representative.id for c in plan.cards} == {
        attribution.id, s1.id}


def test_consequential_answered_or_decided_suppresses_expired_stays():
    answered_merge = _item(
        "structure_merge", "Are the two areas the same?",
        consequential=True,
        payload={"answered_check": {"verdict": True,
                                    "checked_at": NOW.isoformat()}})
    expired_merge = _item(
        "structure_merge", "Are the other two areas the same?",
        consequential=True, expires_at=NOW - timedelta(days=1))
    plan = plan_asks([answered_merge, expired_merge], now=NOW)
    assert plan.suppressed_reasons == {
        str(answered_merge.id): "answered_by_data"}
    assert [c.representative.id for c in plan.cards] == [
        expired_merge.id]


def test_stale_ceiling_reachable_but_honestly_outside_14d():
    # Value 0.5 (conf 0.5 x unlock 1): old 0.2 ceiling unreachable.
    stale = _item("claim_confirmation", "Confirm old weak memory",
                  age_days=50, confidence=0.5)
    in_window = _item("claim_confirmation", "Confirm weak memory",
                      age_days=13, confidence=0.5)
    strong_stale = _item("entity_merge", "Merge strong old contact?",
                         age_days=50, confidence=0.9)
    plan = plan_asks([stale, in_window, strong_stale], now=NOW)
    # GH: stale_low_value rows are decay-tier rows; they wait in
    # the decayed bucket (visible, counted) instead of suppression
    # partitioning before decay (aged c36 waiting_by_reason={}).
    assert plan.suppressed_reasons == {}
    assert [c.bucket_reason for c in plan.waiting
            if c.representative.id == stale.id] == ["decayed"]
    assert plan.accounting()["decay_fired_rows"] == 1
    live = {c.representative.id
            for c in plan.cards + plan.waiting}
    assert in_window.id in live and strong_stale.id in live


def _structure(owner_id, *, kind, label, state):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=0.8, label_confidence=0.8, pattern={},
        evidence_day_count=5, source_kinds=["calendar"],
        derivation_key=f"ee:{kind}:{uuid.uuid4().hex[:8]}",
        detector="test")


def _row(owner_id, kind, title, *, source_type, source_id=None,
         payload=None, status="pending", consequential=False):
    return ReviewItem(
        user_id=owner_id, kind=kind, source_type=source_type,
        source_id=source_id or uuid.uuid4(), title=title,
        status=status, payload=payload or {},
        consequential=consequential, confidence=0.8)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_live_decided_from_rows_not_payload(session, mock_user):
    ratified = _structure(mock_user.id, kind="routine",
                          label="Tuesday climbing gym",
                          state="ratified")
    rejected = _structure(mock_user.id, kind="employment",
                          label="Old job", state="rejected")
    proposed = _structure(mock_user.id, kind="project",
                          label="Live project", state="proposed")
    survivor = Entity(owner_user_id=mock_user.id, entity_type="person",
                      name="Maya Dev")
    session.add_all([ratified, rejected, proposed, survivor])
    await session.flush()
    merged = Entity(owner_user_id=mock_user.id, entity_type="person",
                    name="Maya D", is_superseded=True,
                    superseded_by=survivor.id)
    commitment = Commitment(owner_user_id=mock_user.id,
                            title="Track this", status="planned")
    session.add_all([merged, commitment])
    await session.flush()

    pair_key = f"structure:{uuid.uuid4()}:{uuid.uuid4()}"
    items = [
        # det card: payload has no state (proposal_card shape)
        _row(mock_user.id, "inferred_structure", "Climbing gym",
             source_type="inferred_structure", source_id=ratified.id,
             payload={"kind": "routine",
                      "label": "Tuesday climbing gym"}),
        # llm twin decided via det sibling
        _row(mock_user.id, "inferred_structure", "Old job",
             source_type="model_layer",
             payload={"structure_kind": "employment",
                      "label": "Old job"}),
        # live proposal stays
        _row(mock_user.id, "inferred_structure", "Live project",
             source_type="inferred_structure", source_id=proposed.id,
             payload={"kind": "project", "label": "Live project"}),
        # pair already said different on a decided twin card
        _row(mock_user.id, "structure_merge", "Same areas?",
             source_type="merge_adjudication",
             payload={"pair_key": pair_key}, consequential=True),
        _row(mock_user.id, "structure_merge", "Same areas?",
             source_type="life_area_duplicate",
             payload={"pair_key": pair_key}, status="rejected",
             consequential=True),
        _row(mock_user.id, "entity_merge", "Same person?",
             source_type="entity_merge_pair",
             payload={"survivor_id": str(survivor.id),
                      "merged_id": str(merged.id)}),
        _row(mock_user.id, "commitment_acceptance", "Review work",
             source_type="commitment", source_id=commitment.id,
             payload={"commitment_id": str(commitment.id)}),
    ]
    session.add_all(items)
    await session.commit()

    reasons = await live_decided_reasons(
        session, mock_user.id, items[:4] + items[5:], now=NOW)
    assert reasons[str(items[0].id)] == "already_ratified"
    assert reasons[str(items[1].id)] == "already_rejected"
    assert str(items[2].id) not in reasons
    assert reasons[str(items[3].id)] == "already_known_different"
    assert reasons[str(items[5].id)] == "already_merged"
    assert reasons[str(items[6].id)] == "already_accepted"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sweep_stamps_br_verdicts_and_planner_suppresses(
        session, mock_user):
    answered = _row(mock_user.id, "inferred_structure",
                    "Tuesday climbing gym", source_type="model_layer",
                    payload={"structure_kind": "routine",
                             "label": "Tuesday climbing gym"})
    live = _row(mock_user.id, "entity_merge", "Merge fresh person?",
                source_type="entity_merge_pair")
    attribution = _row(mock_user.id, "attribution_correction",
                       "Are these yours?", source_type="shared_device",
                       payload={"held_count": 2})
    sensitive = _row(mock_user.id, "claim_confirmation",
                     "Private claim", source_type="memory_claim",
                     payload={"sensitive_category": "health"})
    session.add_all([answered, live, attribution, sensitive])
    await session.commit()

    seen = []

    async def checker(summary, candidates):
        seen.extend(c.id for c in candidates)
        return {c.id: c.id == str(answered.id) for c in candidates}

    result = await sweep_answered_suppression(
        session, mock_user.id, checker=checker, now=NOW)
    await session.commit()
    assert result["checked"] == 2 and result["answered"] == 1
    assert result["skipped"]["attribution_or_s1"] == 1
    assert result["skipped"]["sensitive"] == 1
    assert str(attribution.id) not in seen
    assert str(sensitive.id) not in seen

    await session.refresh(answered)
    assert answered.payload["answered_check"]["verdict"] is True
    plan = plan_asks([answered, live, attribution, sensitive], now=NOW)
    assert plan.suppressed_reasons == {
        str(answered.id): "answered_by_data"}
    assert plan.accounting()["answered_checked_rows"] == 2

    # Fresh False verdict is not re-checked (no nightly re-spend).
    seen.clear()
    again = await sweep_answered_suppression(
        session, mock_user.id, checker=checker, now=NOW)
    assert again["checked"] == 0 and seen == []


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sweep_checker_failure_suppresses_nothing(
        session, mock_user):
    row = _row(mock_user.id, "entity_merge", "Merge fresh person?",
               source_type="entity_merge_pair")
    session.add(row)
    await session.commit()

    async def broken(summary, candidates):
        raise RuntimeError("helper down")

    result = await sweep_answered_suppression(
        session, mock_user.id, checker=broken, now=NOW)
    assert result["status"] == "queued"
    assert result["checked"] == 0 and result["answered"] == 0
    assert result["checker_error"] == "answered_check_unavailable"
    await session.refresh(row)
    assert "answered_check" not in (row.payload or {})
    assert plan_asks([row], now=NOW).suppressed == []

    async def partial(summary, candidates):
        return {}  # missing verdicts: partial, nothing stamped

    result = await sweep_answered_suppression(
        session, mock_user.id, checker=partial, now=NOW)
    assert result["status"] == "partial" and result["checked"] == 0
    await session.refresh(row)
    assert "answered_check" not in (row.payload or {})


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbox_plan_suppressed_reasons_and_checked_header(
        session, mock_user, async_client):
    now = datetime.now(UTC).replace(tzinfo=None)
    ratified = _structure(mock_user.id, kind="routine",
                          label="Tuesday climbing gym",
                          state="ratified")
    session.add(ratified)
    await session.flush()
    session.add_all([
        _row(mock_user.id, "inferred_structure", "Climbing gym",
             source_type="inferred_structure", source_id=ratified.id,
             payload={"kind": "routine",
                      "label": "Tuesday climbing gym"}),
        _row(mock_user.id, "claim_confirmation", "Answered claim",
             source_type="memory_claim",
             payload={"answered_check": {
                 "verdict": True, "checked_at": now.isoformat(),
                 "checker": "br_answered_check"}}),
        _row(mock_user.id, "entity_merge", "Merge fresh person?",
             source_type="entity_merge_pair"),
    ])
    await session.commit()

    response = await async_client.get("/api/v1/inbox")
    assert response.status_code == 200, response.text
    assert [r["title"] for r in response.json()] == [
        "Merge fresh person?"]
    assert response.headers["x-inbox-suppressed"] == "2"
    assert response.headers["x-inbox-answered-checked"] == "1"
    assert response.headers["x-inbox-pending-rows"] == "3"

    plan = (await async_client.get("/api/v1/inbox/plan")).json()
    assert plan["suppressed_by_reason"] == {
        "already_ratified": 1, "answered_by_data": 1}
    assert plan["answered_checked_rows"] == 1
    assert plan["accounted_rows"] == plan["pending_rows"] == 3

    pulled = await async_client.get(
        "/api/v1/inbox", params={"include_suppressed": "true"})
    assert len(pulled.json()) == 3  # pull-expandable, never deleted


@pytest.mark.asyncio
@pytest.mark.integration
async def test_nightly_lane_runs_suppression_sweep(session, mock_user):
    from app.services.model_wiring import run_model_nightly_lanes

    row = _row(mock_user.id, "inferred_structure",
               "Tuesday climbing gym", source_type="model_layer",
               payload={"structure_kind": "routine",
                        "label": "Tuesday climbing gym"})
    session.add(row)
    await session.commit()

    async def checker(summary, candidates):
        return {c.id: True for c in candidates}

    lanes = await run_model_nightly_lanes(
        session, ask_checker=checker, now=NOW)
    sweep = lanes["ask_suppression"]
    assert sweep["failed"] == 0
    result = sweep["results"][str(mock_user.id)]
    assert result["checked"] >= 1 and result["answered"] >= 1
    await session.refresh(row)
    assert row.payload["answered_check"]["verdict"] is True
