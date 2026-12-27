"""Megaloop BW + DG: digest batching as presentation, uncapped.

Commitment asks coalesce into one digest card per window (cold 2d /
forming 3d / steady 10d) and ask load counts cards the user sees.
DG: the window never denies visibility, named tier-A S1 gets its
own card + top rank (not exemption), and AT ladder protection
reads pending items regardless. Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.context import ReviewItem
from app.services.amendments import (
    ask_load_summary,
    charge_review_item_ask,
    check_and_record_ask,
    is_named_s1_escalation,
    record_ask_verdict,
)
from app.services.escalation import pending_escalations
from app.services.inbox import upsert_review_item
from app.services.stakes_gate import stakes_hash

BASE = datetime(2027, 1, 6, 15, 0)  # naive UTC


async def _age_user(session, user, *, days, at=BASE):
    user.created_at = at - timedelta(days=days)
    session.add(user)
    await session.commit()


async def _item(session, user_id, *, title, due_days=4, at=BASE,
                confidence=0.9, consequential=True, payload_extra=None):
    payload = {"due_date": (at + timedelta(days=due_days)).date().isoformat()}
    payload.update(payload_extra or {})
    item = ReviewItem(
        user_id=user_id, kind="source_obligation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title=title, payload=payload, consequential=consequential,
        confidence=confidence,
    )
    session.add(item)
    await session.flush()
    return item


async def _ledger(session, owner_id):
    return list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == owner_id)
    )).scalars().all())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_sim_shaped_steady_load_batches_to_digest_cards(
    session, mock_user,
):
    # c6 aged-churn shape: steady account (270d), ~1 commitment card
    # arriving per day for 30 days, all consequential, none tier-A.
    await _age_user(session, mock_user, days=270)
    deferred = 0
    for day in range(30):
        at = BASE + timedelta(days=day)
        item = await _item(
            session, mock_user.id, title=f"Obligation {day}", at=at)
        _entry, reason = await charge_review_item_ask(
            session, item, now=at)
        deferred += reason is not None
        if reason is None:
            # Typical actor triages the digest members; outstanding
            # depth clears, the standing digest window stays open.
            await record_ask_verdict(
                session, mock_user.id, subject_type="review_item",
                subject_id=item.id, verdict="ratified",
                now=at + timedelta(hours=12))
    await session.commit()
    # Nothing lost: every item joined a digest card.
    assert deferred == 0
    summary = ask_load_summary(await _ledger(session, mock_user.id))
    assert summary["member_rows"] == 30
    assert summary["by_class"] == {"commitment": 3}
    assert summary["cards"] == 3
    # Structure surfaces beside the digests, uncapped (DG).
    entry, reason = await check_and_record_ask(
        session, mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=uuid.uuid4(),
        surface="inbox", now=BASE + timedelta(days=29, hours=1))
    assert entry is not None, reason
    summary = ask_load_summary(await _ledger(session, mock_user.id))
    assert summary["cards"] == 4


@pytest.mark.asyncio
@pytest.mark.integration
async def test_commitment_cards_decay_forming_to_steady(session, mock_user):
    # Same daily arrival for 14 days in each phase, fresh owners are
    # simulated by re-aging between runs on separate users is overkill:
    # run forming, count, then wipe ledger rows and run steady.
    async def run(age_days):
        await _age_user(session, mock_user, days=age_days)
        for day in range(14):
            at = BASE + timedelta(days=day)
            item = await _item(
                session, mock_user.id, title=f"Decay {age_days} {day}",
                at=at)
            _entry, reason = await charge_review_item_ask(
                session, item, now=at)
            if reason is None:
                await record_ask_verdict(
                    session, mock_user.id, subject_type="review_item",
                    subject_id=item.id, verdict="ratified",
                    now=at + timedelta(hours=12))
        await session.commit()
        entries = await _ledger(session, mock_user.id)
        cards = ask_load_summary(entries)["cards"]
        for entry in entries:
            await session.delete(entry)
        await session.commit()
        return cards

    forming_cards = await run(30)   # forming: 3d digest windows
    steady_cards = await run(270)   # steady: 10d digest windows
    # Presentation batching only: every arrival joined a card the
    # day it arrived (run() would have counted denials as missing
    # member rows); fewer, fuller cards as the account matures.
    assert steady_cards == 2
    assert forming_cards == 5
    assert forming_cards > steady_cards


@pytest.mark.asyncio
@pytest.mark.integration
async def test_named_tier_a_s1_gets_own_card_others_digest(
    session, mock_user,
):
    """DG: no cap exemption machinery -- unknown/flipped cards surface
    in the digest immediately; named S1 surfaces as its own card."""
    await _age_user(session, mock_user, days=270)
    for day in (0, 10, 20):
        at = BASE + timedelta(days=day)
        item = await _item(
            session, mock_user.id, title=f"Digest filler {day}", at=at)
        entry, reason = await charge_review_item_ask(
            session, item, now=at)
        assert entry is not None, reason
        await record_ask_verdict(
            session, mock_user.id, subject_type="review_item",
            subject_id=item.id, verdict="ratified",
            now=at + timedelta(hours=1))
    await session.commit()
    at = BASE + timedelta(days=30)

    # Unknown tier, due tomorrow, consequential: visible in digest.
    unknown = await _item(
        session, mock_user.id, title="Due tomorrow unknown tier",
        due_days=1, at=at)
    entry, reason = await charge_review_item_ask(session, unknown, now=at)
    assert entry is not None and reason is None
    assert "ask_deferred" not in unknown.payload
    assert unknown.payload["ask_ledger"]["digest"] is True

    # Tier A but escalation-flipped consequential: not named S1,
    # still visible in the digest.
    flipped = await _item(
        session, mock_user.id, title="Flipped tier A", due_days=1, at=at,
        payload_extra={
            "stakes": {"tier": "A", "hash": stakes_hash(
                "Flipped tier A",
                (at + timedelta(days=1)).date().isoformat())},
            "escalation_consequential": True})
    assert not is_named_s1_escalation(
        flipped, at + timedelta(days=1), at)
    entry, reason = await charge_review_item_ask(session, flipped, now=at)
    assert entry is not None and reason is None
    assert flipped.payload["ask_ledger"]["digest"] is True

    # Named tier-A S1 due tomorrow: own card, honestly counted.
    s1 = await _item(
        session, mock_user.id, title="Renew licence payment",
        due_days=1, at=at, payload_extra={
            "stakes": {"tier": "A", "hash": stakes_hash(
                "Renew licence payment",
                (at + timedelta(days=1)).date().isoformat())}})
    entry, reason = await charge_review_item_ask(session, s1, now=at)
    assert entry is not None and reason is None
    assert s1.payload["ask_ledger"]["s1_named"] is True
    assert entry.batch_id is None  # its own card
    await session.commit()
    summary = ask_load_summary(await _ledger(session, mock_user.id))
    assert summary["cards"] == 5  # 3 filler digests + 1 digest + S1
    assert summary["member_rows"] == 6


@pytest.mark.asyncio
@pytest.mark.integration
async def test_due_item_visible_and_named_by_at_ladder(
    session, mock_user,
):
    # DG: the card surfaces (digest) and the AT provisional ladder
    # still names the due item -- both protections, no deferral.
    await _age_user(session, mock_user, days=270)
    for day in (0, 10, 20):
        at = BASE + timedelta(days=day)
        item = await _item(
            session, mock_user.id, title=f"Filler {day}", at=at)
        await charge_review_item_ask(session, item, now=at)
        await record_ask_verdict(
            session, mock_user.id, subject_type="review_item",
            subject_id=item.id, verdict="ratified",
            now=at + timedelta(hours=1))
    at = BASE + timedelta(days=30)
    due = (at + timedelta(days=1)).date()
    item = ReviewItem(
        user_id=mock_user.id, kind="claim_confirmation",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title="Confirm this task: Renew transit pass",
        payload={"due_date": due.isoformat()},
        consequential=True, confidence=0.95,
    )
    session.add(item)
    await session.flush()
    entry, reason = await charge_review_item_ask(session, item, now=at)
    assert entry is not None and reason is None
    assert "ask_deferred" not in item.payload
    await session.commit()

    entries = await pending_escalations(session, mock_user.id, now=at)
    assert [e["title"] for e in entries] == ["Renew transit pass"]
    assert entries[0]["provisional"] is True
    assert entries[0]["consequential"] is True  # lead-eligible (AT)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbox_presents_one_digest_card_and_expands(
    session, mock_user, async_client,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    await _age_user(session, mock_user, days=270, at=now)
    due = (now + timedelta(days=20)).date().isoformat()
    for index in range(5):
        await upsert_review_item(
            session, user_id=mock_user.id, kind="source_obligation",
            source_type="memory_claim", source_id=uuid.uuid4(),
            title=f"Board assignment {index}",
            payload={"due_date": due}, consequential=True,
            confidence=0.9,
        )
    await session.commit()

    rows = (await async_client.get("/api/v1/inbox")).json()
    assert len(rows) == 1  # one card seen, one charge
    digest = rows[0]["payload"]["digest_card"]
    assert digest["member_count"] == 5
    assert digest["member_titles"] == [
        f"Board assignment {i}" for i in range(5)]

    expanded = (await async_client.get(
        "/api/v1/inbox",
        params={"digest_batch_id": digest["batch_id"]})).json()
    assert len(expanded) == 5

    ledger = (await async_client.get(
        "/api/v1/inference/ask-ledger")).json()
    assert ledger["ask_load_30d"] == {
        "cards": 1, "by_class": {"commitment": 1}, "member_rows": 5}
