"""EA ask-pile front/waiting: sane front, waiting emitted, dedupe.

c27 typical pending36 -> front30/waiting0/suppressed0; ignorer p4
39 cards/51 pending front-waiting unmeasured; duplicate_proposals
3 (llm+det same structure, different phrasings). Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.context import ReviewItem
from app.services.ask_quality import FRONT_SIZE, plan_asks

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


def test_front_sized_waiting_ranked_uncapped_accounted():
    # c27 shape: 36 fresh distinct pending -> front is presentation
    # (10), the ranked remainder waits visibly, nothing denied.
    pile = [_item("entity_merge", f"Merge distinct person{i} kappa{i}?",
                  confidence=0.9 - i * 0.01) for i in range(36)]
    plan = plan_asks(pile, now=NOW)
    assert len(plan.cards) == FRONT_SIZE == 10
    assert len(plan.waiting) == 26
    assert all(c.bucket_reason == "rank_overflow" for c in plan.waiting)
    acct = plan.accounting()
    assert acct["pending_rows"] == acct["accounted_rows"] == 36
    assert acct["waiting_by_reason"] == {"rank_overflow": 26}
    # Ranked: front holds the highest value, waiting continues order.
    assert "person0" in plan.cards[0].representative.title
    assert "person10" in plan.waiting[0].representative.title


def test_attribution_and_s1_never_rank_overflow():
    pile = [_item("entity_merge", f"Merge distinct person{i} kappa{i}?")
            for i in range(15)]
    pile += [_item("attribution_correction", f"Are these yours? {i}",
                   payload={"held_count": 2}) for i in range(3)]
    pile.append(_item(
        "source_obligation", "Licence renewal payment",
        consequential=True,
        payload={"due_date": "2027-01-21",
                 "ask_ledger": {"s1_named": True},
                 "s1_metadata": {"eligible_named_s1": True}}))
    plan = plan_asks(pile, now=NOW)
    front_kinds = [c.representative.kind for c in plan.cards]
    assert front_kinds.count("attribution_correction") == 3
    assert "source_obligation" in front_kinds
    assert plan.accounting()["accounted_rows"] == len(pile)


def test_suppression_derived_from_row_data_with_reasons():
    expired = _item("inferred_structure", "Weekday gym cluster",
                    expires_at=NOW - timedelta(days=1),
                    payload={"kind": "routine", "label": "Gym"})
    decided = _item("inferred_structure", "Old job cluster",
                    payload={"kind": "employment", "label": "Old job",
                             "state": "ratified"})
    stale_weak = _item("entity_merge", "Merge ancient weak contact?",
                       age_days=60, confidence=0.1, priority="low")
    answered = _item("claim_confirmation", "Answered claim",
                     payload={"answered_by_data": True})
    # Exemptions: expired consequential / high priority stay live.
    expired_important = _item(
        "source_obligation", "Expired but consequential",
        consequential=True, expires_at=NOW - timedelta(days=1))
    fresh = _item("entity_merge", "Merge fresh distinct person?")
    plan = plan_asks([expired, decided, stale_weak, answered,
                      expired_important, fresh], now=NOW)
    reasons = plan.suppressed_reasons
    assert reasons[str(expired.id)] == "expired"
    assert reasons[str(decided.id)] == "already_ratified"
    # GH: stale tier is the decay tier -- decay-eligible rows wait
    # visibly in the decayed bucket, not suppressed (aged A5).
    assert str(stale_weak.id) not in reasons
    assert [c.bucket_reason for c in plan.waiting
            if c.representative.id == stale_weak.id] == ["decayed"]
    assert reasons[str(answered.id)] == "answered_by_data"
    live_ids = {c.representative.id for c in plan.cards + plan.waiting}
    assert expired_important.id in live_ids and fresh.id in live_ids
    acct = plan.accounting()
    assert acct["suppressed_rows"] == 3
    assert acct["decay_fired_rows"] == 1
    assert acct["accounted_rows"] == acct["pending_rows"] == 6


def test_llm_det_duplicate_proposals_dedupe_one_card():
    # p4 duplicate_proposals: deterministic claim sentence vs LLM
    # bare label, same (kind, label) -> one card, both members named.
    det = _item(
        "inferred_structure",
        "Looks like a recurring thing: Tuesday climbing gym",
        source_type="inferred_structure",
        payload={"kind": "routine", "label": "Tuesday climbing gym",
                 "structure_id": str(uuid.uuid4())})
    llm = _item(
        "inferred_structure", "Tuesday climbing gym",
        source_type="model_layer",
        payload={"structure_kind": "routine",
                 "label": "Tuesday climbing gym"})
    other = _item(
        "inferred_structure", "Wednesday climbing gym",
        source_type="model_layer",
        payload={"structure_kind": "routine",
                 "label": "Wednesday climbing gym"})
    plan = plan_asks([det, llm, other], now=NOW)
    assert len(plan.cards) == 2
    grouped = next(c for c in plan.cards if c.member_count == 2)
    override = grouped.payload_override()
    sources = {d["source_type"]
               for d in override["ask_group"]["decisions"]}
    assert sources == {"inferred_structure", "model_layer"}
    assert plan.accounting()["grouped_member_rows"] == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbox_plan_endpoint_and_pull_expand(
        session, mock_user, async_client):
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = []
    for i in range(14):
        rows.append(ReviewItem(
            user_id=mock_user.id, kind="entity_merge",
            source_type="test", source_id=uuid.uuid4(),
            title=f"Merge distinct person{i} kappa{i}?",
            confidence=0.9 - i * 0.01, status="pending"))
    rows.append(ReviewItem(
        user_id=mock_user.id, kind="inferred_structure",
        source_type="test", source_id=uuid.uuid4(),
        title="Expired structure proposal", confidence=0.8,
        status="pending", expires_at=now - timedelta(days=1),
        payload={"kind": "routine", "label": "Expired thing"}))
    session.add_all(rows)
    await session.commit()

    response = await async_client.get("/api/v1/inbox")
    assert response.status_code == 200, response.text
    assert len(response.json()) == FRONT_SIZE
    assert response.headers["x-inbox-front"] == str(FRONT_SIZE)
    assert response.headers["x-inbox-waiting-cards"] == "4"
    assert response.headers["x-inbox-suppressed"] == "1"
    assert response.headers["x-inbox-pending-rows"] == "15"

    # Pull-expand: waiting + suppressed return whole, ranked.
    response = await async_client.get(
        "/api/v1/inbox",
        params={"include_waiting": "true",
                "include_suppressed": "true", "limit": 500})
    assert len(response.json()) == 15

    plan = (await async_client.get("/api/v1/inbox/plan")).json()
    assert plan["front_cards"] == FRONT_SIZE
    assert plan["waiting_cards"] == 4
    assert plan["waiting_by_reason"] == {"rank_overflow": 4}
    assert plan["suppressed_by_reason"] == {"expired": 1}
    assert plan["accounted_rows"] == plan["pending_rows"] == 15
    assert len(plan["front"]) == FRONT_SIZE
    assert len(plan["waiting"]) == 4
    assert plan["suppressed"][0]["reason"] == "expired"
