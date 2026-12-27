"""INTEGRATION-14 (BW x BX): digest ask + quarantine walls.

BW coalesces commitment asks into one budgeted digest card with a
named-S1-only exemption; BX quarantines un-attributed shared-source
obligations out of brief/push. Cross-lane: a quarantined commitment
must not ride the digest (member titles, expansion, bulk accept),
the brief, or a push -- including rows minted/charged before the
shared-source sweep quarantined their capture -- and only a proven
named tier-A S1 is cap-exempt. Synthetic only.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.captures import Capture
from app.models.client_grants import ClientAccessGrant
from app.models.context import ReviewItem
from app.models.files import Commitment, Notification
from app.models.open_loops import OpenLoop
from app.services.amendments import (
    build_s1_metadata,
    charge_commitment_digest_ask,
    charge_review_item_ask,
    is_named_s1_escalation,
)
from app.services.commitments import ensure_due_reminder
from app.services.escalation import pending_escalations
from app.services.mcp_server import compile_context_brief
from app.services.open_loops import brief_open_loops
from app.services.stakes_gate import stakes_hash

NOW = datetime.now(UTC).replace(tzinfo=None)


def _capture(user_id, *, title, text, actor="owner", subject="self",
             source="clip", confidence=0.65, app="Mail"):
    return Capture(
        user_id=user_id, kind="note", captured_at=NOW, intent=title,
        text_content=text, actor_kind=actor, subject_kind=subject,
        attribution_source=source, attribution_confidence=confidence,
        context_hints={"source": "clip", "source_app": app})


def _card(user_id, *, title, capture_id=None, kind="source_obligation",
          payload_extra=None, confidence=0.9, consequential=True):
    payload = {"due_date": (NOW + timedelta(days=1)).date().isoformat()}
    payload.update(payload_extra or {})
    return ReviewItem(
        user_id=user_id, kind=kind, source_type="memory_claim",
        source_id=uuid.uuid4(), capture_id=capture_id, title=title,
        payload=payload, consequential=consequential,
        confidence=confidence)


async def _grant(session, user):
    grant = ClientAccessGrant(
        owner_user_id=user.id, name="Solace", token_prefix="llg_i14",
        token_hash=uuid.uuid4().hex, scope_all_areas=True,
        capabilities=["read"])
    session.add(grant)
    await session.commit()
    return grant


async def _ledger(session, user_id):
    return list((await session.execute(select(AskLedgerEntry).where(
        AskLedgerEntry.owner_user_id == user_id))).scalars())


@pytest.mark.asyncio
@pytest.mark.integration
async def test_quarantined_card_no_digest_s1_brief_push_or_bulk(
        session, mock_user, async_client):
    mock_user.created_at = NOW - timedelta(days=270)
    session.add(mock_user)
    robin = _capture(
        mock_user.id, title="Renew Robin Ashford licence",
        text="Hi Robin Ashford, renew licence due tomorrow.",
        actor="unknown", subject="unknown", source="inferred",
        confidence=0.55)
    mine = _capture(
        mock_user.id, title="Renew library card",
        text="Hi regular, renew library card due tomorrow.")
    session.add_all([robin, mine])
    await session.flush()
    # Tier-A, consequential, due tomorrow: S1-shaped, but quarantined.
    held_card = _card(
        mock_user.id, title="Renew Robin Ashford licence",
        capture_id=robin.id, payload_extra={
            "stakes": {"tier": "A", "hash": stakes_hash(
                "Renew Robin Ashford licence",
                (NOW + timedelta(days=1)).date().isoformat())}})
    clean_card = _card(
        mock_user.id, title="Renew library card", capture_id=mine.id)
    session.add_all([held_card, clean_card])
    await session.commit()

    entry, reason = await charge_review_item_ask(session, held_card)
    assert entry is None and reason == "attribution_quarantined"
    assert not is_named_s1_escalation(
        held_card, NOW + timedelta(days=1), NOW)
    await session.commit()
    assert await _ledger(session, mock_user.id) == []

    rows = (await async_client.get("/api/v1/inbox")).json()
    titles = [r["title"] for r in rows]
    member_titles = [
        t for r in rows
        for t in (r["payload"].get("digest_card") or {}).get(
            "member_titles", [])]
    assert "Renew library card" in titles + member_titles
    assert not any("Robin" in t for t in titles + member_titles)

    brief = await compile_context_brief(
        session, await _grant(session, mock_user))
    assert "Robin" not in str(brief.get("unaccepted_due"))
    assert "Robin" not in str(brief.get("open_commitments"))
    escalations = await pending_escalations(session, mock_user.id, now=NOW)
    assert not any("Robin" in e["title"] for e in escalations)

    bulk = (await async_client.post(
        "/api/v1/inbox/bulk-accept",
        json={"item_ids": [str(held_card.id)]})).json()
    assert bulk["accepted"] == []
    assert bulk["skipped"][0]["reasons"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_precharged_digest_member_hidden_then_restored_no_recharge(
        session, mock_user, async_client):
    mock_user.created_at = NOW - timedelta(days=270)
    session.add(mock_user)
    capture = _capture(
        mock_user.id, title="Pay retreat deposit",
        text="Reminder: pay the retreat deposit due tomorrow.")
    session.add(capture)
    await session.flush()
    card = _card(mock_user.id, title="Pay retreat deposit",
                 capture_id=capture.id)
    session.add(card)
    await session.commit()
    entry, reason = await charge_review_item_ask(session, card)
    assert entry is not None and reason is None  # digest member
    await session.commit()
    assert len(await _ledger(session, mock_user.id)) == 1

    # Quarantine lands after the charge: outstanding row must not
    # keep the card visible in the digest.
    capture.actor_kind = "unknown"
    capture.subject_kind = "unknown"
    capture.attribution_source = "inferred"
    session.add(capture)
    await session.commit()
    entry, reason = await charge_review_item_ask(session, card)
    assert entry is None and reason == "attribution_quarantined"
    await session.commit()
    rows = (await async_client.get("/api/v1/inbox")).json()
    assert rows == []

    # Owner correction restores the card on its original charge.
    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [str(capture.id)], "actor_kind": "owner"})).json()
    assert fixed["corrected"] == 1
    rows = (await async_client.get("/api/v1/inbox")).json()
    assert [r["title"] for r in rows] == ["Pay retreat deposit"]
    assert len(await _ledger(session, mock_user.id)) == 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_s1_exempt_named_only(session, mock_user):
    due = NOW + timedelta(days=1)
    due_date = due.date().isoformat()

    def stamped(title, confidence=0.9):
        # CA: exemption reads stamped metadata, not a bare tier.
        return {
            "stakes": {"tier": "A",
                       "hash": stakes_hash(title, due_date)},
            "s1_metadata": build_s1_metadata(
                title=title, due_date=due_date, tier="A",
                consequential=True, confidence=confidence),
        }

    base = stamped("Renew licence payment")
    named = _card(mock_user.id, title="Renew licence payment",
                  payload_extra=base)
    assert is_named_s1_escalation(named, due, NOW)
    # A bare tier assertion without stamp/hash is unproven (CA).
    bare = _card(mock_user.id, title="Renew licence payment",
                 payload_extra={"stakes": {"tier": "A"}})
    assert not is_named_s1_escalation(bare, due, NOW)
    # Missing confidence is unproven, not exempt.
    no_conf = _card(mock_user.id, title="Renew licence payment",
                    payload_extra=stamped(
                        "Renew licence payment", confidence=None),
                    confidence=None)
    assert not is_named_s1_escalation(no_conf, due, NOW)
    # DK: the 0.70 cliff is gone -- 0.69 names; below the coin-flip
    # reading floor (0.50) still fails closed.
    low_conf = _card(mock_user.id, title="Renew licence payment",
                     payload_extra=stamped(
                         "Renew licence payment", confidence=0.69),
                     confidence=0.69)
    assert is_named_s1_escalation(low_conf, due, NOW)
    below_floor = _card(mock_user.id, title="Renew licence payment",
                        payload_extra=stamped(
                            "Renew licence payment", confidence=0.49),
                        confidence=0.49)
    assert not is_named_s1_escalation(below_floor, due, NOW)
    # A generic placeholder names nothing.
    generic = _card(mock_user.id, title="Deadline",
                    payload_extra=stamped("Deadline"))
    assert not is_named_s1_escalation(generic, due, NOW)
    # Quarantine flags defeat S1 even with tier/confidence/title.
    held = _card(mock_user.id, title="Renew licence payment",
                 payload_extra={**base, "quarantined": True})
    assert not is_named_s1_escalation(held, due, NOW)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_shared_sweep_retracts_commitment_push_and_digest_card(
        session, mock_user, async_client):
    mock_user.created_at = NOW - timedelta(days=270)
    session.add(mock_user)
    due = (NOW + timedelta(days=1)).date().isoformat()
    rows = [
        _capture(mock_user.id, title="Renew library card",
                 text=f"Hi regular,\n\nRenew library card due {due}."),
        _capture(mock_user.id, title="Renew Robin Ashford licence",
                 text=f"Hi Robin Ashford,\n\nRenew licence due {due}."),
        _capture(mock_user.id, title="Yoga retreat deposit",
                 text=f"Reminder: pay the retreat deposit due {due}."),
    ]
    session.add_all(rows)
    await session.flush()
    # Pre-sweep absorption: planned commitment + scheduled push +
    # digest-charged card, all from the cue-less shared-source row.
    commitment = Commitment(
        owner_user_id=mock_user.id, title="Yoga retreat deposit",
        status="planned", due_at=NOW + timedelta(days=1),
        confidence=0.9, data={"source_capture_id": str(rows[2].id),
                              "due_date": due})
    session.add(commitment)
    await session.flush()
    push = Notification(
        owner_user_id=mock_user.id, commitment_id=commitment.id,
        kind="commitment_due", title="Yoga retreat deposit",
        scheduled_for=NOW + timedelta(hours=12), status="pending")
    card = _card(mock_user.id, title="Yoga retreat deposit",
                 capture_id=rows[2].id)
    session.add_all([push, card])
    await session.commit()
    entry, reason = await charge_review_item_ask(session, card)
    assert entry is not None and reason is None
    await session.commit()

    # DH (disease D1): the sweep holds only Robin's belonging-cue
    # row. The cue-less row is the owner's and its already-surfaced
    # planned commitment/push/card are never retracted on a regex.
    result = (await async_client.post(
        "/api/v1/anylife/attribution/shared-sources", json={})).json()
    assert result["quarantined"] == 1, result
    for row in rows:
        await session.refresh(row)
    assert rows[0].actor_kind == "owner"  # owner's mail untouched
    assert rows[1].actor_kind == "unknown"  # Robin belonging cue
    assert rows[2].actor_kind == "owner"  # cue-less = owner's
    await session.refresh(commitment)
    assert commitment.status == "planned"
    assert not (commitment.data or {}).get("attribution_pending")
    await session.refresh(push)
    assert push.status == "pending"

    # An explicit owner correction to "other" is a decision, not a
    # regex: it still retracts commitment + push + card.
    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [str(rows[2].id)], "actor_kind": "other",
            "actor_label": "Robin Ashford"})).json()
    assert fixed["corrected"] == 1
    await session.refresh(commitment)
    assert commitment.status == "suggested"
    assert (commitment.data or {}).get("quarantined") is True
    await session.refresh(push)
    assert push.status == "cancelled"
    assert await ensure_due_reminder(session, commitment) is None
    inbox = (await async_client.get("/api/v1/inbox")).json()
    assert not any("Yoga" in r["title"] for r in inbox)
    brief = await compile_context_brief(
        session, await _grant(session, mock_user))
    assert "Yoga retreat" not in str(brief.get("open_commitments"))
    assert "Yoga retreat" not in str(brief.get("unaccepted_due"))

    # Correction back to the owner restores commitment + card.
    fixed = (await async_client.post(
        "/api/v1/anylife/attribution/batch-correct", json={
            "capture_ids": [str(rows[2].id)], "actor_kind": "owner"})).json()
    assert fixed["obligations_promoted"] >= 1
    await session.refresh(commitment)
    assert commitment.status == "planned"
    assert not commitment.data.get("attribution_pending")
    inbox = (await async_client.get("/api/v1/inbox")).json()
    assert any("Yoga" in r["title"] for r in inbox)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_quarantined_open_loop_no_digest_or_brief(session, mock_user):
    loop = OpenLoop(
        owner_user_id=mock_user.id, kind="owe_deliverable",
        state="proposed", origin="extraction",
        dedupe_key="i14-held-loop", counterparty_key="lee@example.com",
        title="Send Robin Ashford the budget spreadsheet",
        evidence=[{"quote": "I'll send it Thursday"}],
        confidence=0.9, opened_at=NOW - timedelta(days=3),
        due_at=NOW + timedelta(days=1),
        data={"attribution_pending": True, "quarantined": True})
    session.add(loop)
    await session.commit()

    entry, reason, batch = await charge_commitment_digest_ask(
        session, mock_user.id, subject_type="open_loop",
        subject_id=loop.id, surface="brief", now=NOW)
    assert entry is None and batch is None
    assert reason == "attribution_quarantined"
    items, tracked, proposals = await brief_open_loops(
        session, mock_user.id, now=NOW)
    assert items == [] and tracked == 0 and proposals == 0
    assert await _ledger(session, mock_user.id) == []
