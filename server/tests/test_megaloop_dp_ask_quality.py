"""DP ask quality: dedupe/batch/value-x-unlock/decay, no caps return.

Panel (c24): 34 cards, precision ~0.2, pile 40, push 20/14d.
DG uncapping stays; quality is presentation + generation dedupe.
Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.context import ReviewItem
from app.services.ask_pipeline import AskCandidate, run_ask_pipeline
from app.services.ask_quality import plan_asks, rank_key, value_unlock
from app.services.escalation import digest_has_named_s1

NOW = datetime(2027, 1, 20, 12, 0)


def _item(kind, title, *, age_days=0, confidence=0.9, priority="normal",
          consequential=False, payload=None, source_type="test",
          source_id=None):
    return SimpleNamespace(
        id=uuid.uuid4(), kind=kind, title=title, payload=payload or {},
        confidence=confidence, priority=priority,
        consequential=consequential, source_type=source_type,
        source_id=source_id or uuid.uuid4(),
        created_at=NOW - timedelta(days=age_days), status="pending")


def _c24_pile():
    """40-row pile shaped like the panel's: dupes, structure
    batches, stale low-value, answered, digest, distinct."""
    pile = [
        _item("attribution_correction", "Are these yours? 3 held items",
              payload={"held_count": 3}),
        _item("source_obligation", "Licence renewal payment",
              consequential=True, payload={
                  "due_date": "2027-01-21",
                  "ask_ledger": {"s1_named": True},
                  "s1_metadata": {"tier": "A",
                                  "eligible_named_s1": True}}),
    ]
    # 6 commitment digest members -> 1 card (DG, kept).
    for i in range(6):
        pile.append(_item(
            "source_obligation", f"Digest task number {i} alpha{i}",
            payload={"due_date": "2027-01-25",
                     "ask_ledger": {"digest": True,
                                    "digest_batch_id": "batch-1"}}))
    # 8 near-duplicates: 4 decisions x 2 phrasings, same due day.
    for name in ("physics lab report", "history essay draft",
                 "maths problem set", "chemistry quiz prep"):
        pile.append(_item("source_obligation", f"Submit {name}",
                          payload={"due_date": "2027-01-24"}))
        pile.append(_item("source_obligation",
                          f"Confirm this task: submit {name} please",
                          payload={"due_date": "2027-01-24"}))
    # 6 same-structure decisions: 2 structures x 3 cards.
    for structure in ("struct-a", "struct-b"):
        for decision in ("ratify cluster", "choose kind", "rename label"):
            pile.append(_item(
                "inferred_structure", f"{structure} {decision} decision",
                payload={"structure_id": structure, "kind": "routine"}))
    # 6 stale low-value -> waiting bucket.
    for i in range(6):
        pile.append(_item("entity_merge", f"Merge old contact {i} zeta{i}?",
                          age_days=30, confidence=0.15, priority="low"))
    # 4 answered by data -> suppressed, counted.
    for i in range(4):
        pile.append(_item("claim_confirmation", f"Answered claim {i} omega{i}",
                          payload={"answered_by_data": True}))
    # 8 distinct fresh decisions.
    for i in range(8):
        pile.append(_item("entity_merge", f"Merge distinct person{i} kappa{i}?",
                          confidence=0.9 - i * 0.01))
    assert len(pile) == 40
    return pile


def test_c24_pile_cards_before_after():
    pile = _c24_pile()
    # Before (DG): only digest collapse -> 40 - 5 = 35 cards shown.
    before = len({(i.payload.get("ask_ledger") or {}).get(
        "digest_batch_id") or i.id for i in pile})
    plan = plan_asks(pile, now=NOW)
    assert before == 35
    # After: 17 live cards -> EA front 10 + 7 rank-overflow waiting,
    # 6 decayed waiting, 4 suppressed; every row accounted for
    # exactly once (no cap, nothing dropped, waiting pull-expandable).
    assert len(plan.cards) == 10
    assert len(plan.waiting) == 13
    assert plan.accounting()["waiting_by_reason"] == {
        "decayed": 6, "rank_overflow": 7}
    assert len(plan.suppressed) == 4
    assert plan.member_rows + len(plan.suppressed) == 40
    reasons = [c.reason for c in plan.cards + plan.waiting
               if c.member_count > 1]
    assert reasons.count("digest") == 1
    assert reasons.count("near_duplicate") == 4
    assert reasons.count("same_structure") == 2
    # Attribution first, named S1 second, whatever their scores.
    assert plan.cards[0].representative.kind == "attribution_correction"
    assert "Licence" in plan.cards[1].representative.title
    # Grouped card names members + decisions, expandable.
    grouped = next(c for c in plan.cards + plan.waiting
                   if c.reason == "same_structure")
    override = grouped.payload_override()
    assert override["ask_group"]["member_count"] == 3
    assert len(override["ask_group"]["decisions"]) == 3


def test_rank_value_unlock_beats_priority_lexicographic():
    # High-priority trivial merge vs normal life-area structure:
    # value x unlock wins; priority is a factor, not a tier.
    trivial = _item("entity_merge", "Merge trivial contact?",
                    priority="high", confidence=0.3)
    structure = _item("inferred_structure", "Weekday job cluster",
                      confidence=0.9, payload={"kind": "employment"})
    assert value_unlock(structure, now=NOW) > value_unlock(trivial, now=NOW)
    assert rank_key(structure, now=NOW) < rank_key(trivial, now=NOW)


def test_decay_exemptions_and_no_cap():
    stale = _item("entity_merge", "Merge stale contact?",
                  age_days=30, confidence=0.15, priority="low")
    stale_high = _item("entity_merge", "Merge stale important?",
                       age_days=30, confidence=0.15, priority="high")
    stale_due = _item("source_obligation", "Stale but due soon",
                      age_days=30, confidence=0.15, priority="low",
                      payload={"due_date": "2027-01-22"})
    fresh_low = _item("entity_merge", "Merge fresh weak?",
                      confidence=0.15, priority="low")
    plan = plan_asks([stale, stale_high, stale_due, fresh_low], now=NOW)
    assert [c.representative for c in plan.waiting] == [stale]
    assert len(plan.cards) == 3  # waiting is pull-expandable, not hidden


def test_sensitive_and_s1_never_grouped():
    a = _item("claim_confirmation", "Private health claim alpha beta",
              payload={"sensitive_category": "health"})
    b = _item("claim_confirmation", "Private health claim alpha beta",
              payload={"sensitive_category": "health"})
    plan = plan_asks([a, b], now=NOW)
    assert len(plan.cards) == 2


@pytest.mark.asyncio
async def test_pipeline_dedupes_before_answered_check():
    seen = []

    async def checker(summary, candidates):
        seen.extend(c.id for c in candidates)
        return {c.id: False for c in candidates}

    def cand(cid, claim, p):
        return AskCandidate(
            id=cid, claim=claim, evidence="seen 4 days",
            why_checked="checked calendar", p=p, unlocks=2,
            cost_of_wrong=1)

    result = await run_ask_pipeline(
        [cand("a", "Physics lab report is due Friday", 0.9),
         cand("b", "Physics lab report due Friday please", 0.8),
         cand("c", "History essay draft is due Monday", 0.85)],
        evidence_summary="synthetic", suppression_patterns=[],
        answered_checker=checker)
    assert [a.candidate_id for a in result.selected] == ["a", "c"]
    assert result.metrics["deduped"] == 1
    assert "b" not in seen  # deduped before any model call


def test_push_named_s1_by_tier():
    assert digest_has_named_s1(
        [{"s1_metadata": {"tier": "A"}}, {"s1_metadata": {"tier": "C"}}])
    assert not digest_has_named_s1(
        [{"s1_metadata": {"tier": "B"}}, {}])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbox_grouped_waiting_suppressed_headers(
        session, mock_user, async_client):
    now = datetime.now(UTC).replace(tzinfo=None)

    def card(kind, title, **kw):
        return ReviewItem(
            user_id=mock_user.id, kind=kind, source_type="test",
            source_id=uuid.uuid4(), title=title, status="pending", **kw)

    session.add_all([
        card("source_obligation", "Submit physics lab report",
             confidence=0.9, payload={"due_date": "2027-01-24"}),
        card("source_obligation",
             "Confirm this task: submit physics lab report please",
             confidence=0.85, payload={"due_date": "2027-01-24"}),
        card("claim_confirmation", "Already answered claim",
             confidence=0.9, payload={"answered_by_data": True}),
        card("entity_merge", "Merge stale weak contact?",
             confidence=0.15, priority="low",
             created_at=now - timedelta(days=30)),
        card("entity_merge", "Merge fresh distinct person?",
             confidence=0.9),
    ])
    await session.commit()

    response = await async_client.get("/api/v1/inbox")
    assert response.status_code == 200, response.text
    rows = response.json()
    titles = [r["title"] for r in rows]
    assert len(rows) == 2  # deduped pair + fresh merge
    assert "Already answered claim" not in titles
    assert "Merge stale weak contact?" not in titles
    assert response.headers["x-inbox-suppressed"] == "1"
    assert response.headers["x-inbox-decayed"] == "1"
    assert response.headers["x-inbox-total"] == "3"
    assert response.headers["x-inbox-waiting"] == "1"
    grouped = next(r for r in rows if r["payload"].get("ask_group"))
    assert grouped["payload"]["ask_group"]["member_count"] == 2

    # Pull-expand waiting and the group: nothing is capped away.
    response = await async_client.get(
        "/api/v1/inbox", params={"include_waiting": "true"})
    assert len(response.json()) == 3
    response = await async_client.get(
        "/api/v1/inbox", params={"expand_group": grouped["id"]})
    assert len(response.json()) == 2
