"""Megaloop O: ledger completeness + open-loop amendments + one life map.

Synthetic only. Pins: commitment/conflict asks charge the AskLedger at
creation, over-budget asks stay invisible, due-escalation asks are logged
but never budget-denied, map asks charge (surface=map) without double-
charging an outstanding Inbox ask, proposed loops are proposal-only in
the brief, and deterministic loops are auto-applied mechanical state --
never user-ratified.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.inference import InferredStructure
from app.services import open_loops as loops_svc
from app.services.inbox import upsert_review_item
from app.services.onboarding import build_life_map


async def _ledger(session, owner_id):
    return list((await session.execute(
        select(AskLedgerEntry).where(AskLedgerEntry.owner_user_id == owner_id)
    )).scalars().all())


async def _commitment_item(session, user_id, *, title, due=None, capture_id=None):
    payload = {"due_at": due.isoformat()} if due else {}
    return await upsert_review_item(
        session, user_id=user_id, kind="claim_conflict",
        source_type="memory_claim", source_id=uuid.uuid4(),
        title=title, payload=payload, consequential=True,
        capture_id=capture_id,
    )


@pytest.mark.asyncio
async def test_commitment_conflict_asks_charge_and_defer_over_budget(
    session, mock_user,
):
    # BW: commitment asks coalesce into one digest card per window --
    # all three surface as members of a single charged card.
    first = await _commitment_item(session, mock_user.id, title="Conflict A")
    second = await _commitment_item(session, mock_user.id, title="Conflict B")
    third = await _commitment_item(session, mock_user.id, title="Conflict C")
    await session.commit()
    for item in (first, second, third):
        assert not (item.payload or {}).get("ask_deferred")
        assert item.payload["ask_ledger"]["digest"] is True
    entries = await _ledger(session, mock_user.id)
    assert len(entries) == 3  # one audit row per member
    assert all(e.ask_class == "commitment" and e.surface == "inbox"
               for e in entries)
    assert len({e.batch_id for e in entries}) == 1  # one card charged


@pytest.mark.asyncio
async def test_due_escalation_ask_logged_never_starved(session, mock_user):
    # BW: due-soon alone no longer exempts (that was the 30/mo leak);
    # due asks join the open digest card and are logged as members.
    # Only a named tier-A S1 is cap-exempt (see BW test file).
    await _commitment_item(session, mock_user.id, title="Conflict A")
    await _commitment_item(session, mock_user.id, title="Conflict B")
    due_soon = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=5)
    urgent = await _commitment_item(
        session, mock_user.id, title="Due tomorrow conflict", due=due_soon)
    overdue = await _commitment_item(
        session, mock_user.id, title="Overdue conflict",
        due=due_soon - timedelta(days=3))
    await session.commit()
    assert not (urgent.payload or {}).get("ask_deferred")
    assert not (overdue.payload or {}).get("ask_deferred")
    assert urgent.payload["ask_ledger"]["due_escalation_exempt"] is False
    assert urgent.payload["ask_ledger"]["digest"] is True
    entries = await _ledger(session, mock_user.id)
    assert len(entries) == 4
    assert len({e.batch_id for e in entries}) == 1  # one digest card


@pytest.mark.asyncio
async def test_captured_board_batch_shares_one_charge(session, mock_user):
    capture_id = uuid.uuid4()
    items = []
    for index in range(5):
        items.append(await upsert_review_item(
            session, user_id=mock_user.id, kind="source_obligation",
            source_type="memory_claim", source_id=uuid.uuid4(),
            title=f"Board assignment {index}", capture_id=capture_id,
            payload={"due_date": (
                datetime.now(UTC).date() + timedelta(days=10)).isoformat()},
        ))
    await session.commit()
    assert all(not (i.payload or {}).get("ask_deferred") for i in items)
    # BW: user-captured work is budgeted/coalesced like any commitment
    # ask -- one digest card, no blanket exemption.
    assert all(i.payload["ask_ledger"]["digest"] for i in items)
    assert all(
        not i.payload["ask_ledger"]["user_captured_exempt"] for i in items)
    entries = await _ledger(session, mock_user.id)
    assert len(entries) == 5  # one audit row per member
    assert len({e.batch_id for e in entries}) == 1  # one digest charge


@pytest.mark.asyncio
async def test_map_ask_charges_once_and_reuses_inbox_ask(session, mock_user):
    structure = InferredStructure(
        owner_user_id=mock_user.id, kind="project", label="Robotics club",
        state="proposed", existence_confidence=0.9, label_confidence=0.9,
        derivation_key=uuid.uuid4().hex, detector="test",
        evidence_day_count=4, source_kinds=["capture"], pattern={},
    )
    session.add(structure)
    await session.commit()

    life_map = await build_life_map(session, mock_user.id)
    assert [p["label"] for p in life_map["proposals"]] == ["Robotics club"]
    entries = await _ledger(session, mock_user.id)
    assert len(entries) == 1
    assert entries[0].surface == "map" and entries[0].ask_class == "structure"

    # Re-opening the map is the same outstanding ask: no second charge.
    again = await build_life_map(session, mock_user.id)
    assert len(again["proposals"]) == 1
    assert len(await _ledger(session, mock_user.id)) == 1


@pytest.mark.asyncio
async def test_proposed_loop_brief_proposal_only_and_charged(
    session, mock_user,
):
    now = datetime.now(UTC).replace(tzinfo=None)
    mail = [loops_svc.MessageEvent(
        stream="email", direction="outbound",
        counterparty_key="lee@example.com", counterparty_label="Lee",
        occurred_at=now - timedelta(days=3),
        text="I'll send the budget spreadsheet by Thursday.",
        subject="Budget", thread_key="t9",
    )]
    result = await loops_svc.sync_open_loops(session, mock_user.id, mail, now=now)
    loop = result.created[0]
    assert loop.state == "proposed"

    items, tracked, proposal_count = await loops_svc.brief_open_loops(
        session, mock_user.id, now=now)
    assert tracked == 0 and proposal_count == 1
    assert items[0]["proposal_only"] is True
    assert items[0]["title"].startswith("Proposal only, not tracked yet:")
    assert "keep it to start tracking" in items[0]["next_step"]
    entries = await _ledger(session, mock_user.id)
    assert len(entries) == 1
    assert entries[0].subject_type == "open_loop"
    assert entries[0].surface == "brief"

    # Explicit keep closes the ledger row and is the only user ratification.
    kept = await loops_svc.ratify(session, mock_user.id, loop.id)
    assert loops_svc.ratification_provenance(kept) == "explicit"
    entries = await _ledger(session, mock_user.id)
    assert entries[0].verdict == "ratified"


@pytest.mark.asyncio
async def test_thread_loop_is_proposal_not_auto_applied_or_user_ratified(
    session, mock_user,
):
    # Integration-4 (U x O): REAUDIT-c3 N4 demotes ask-regex thread kinds
    # to proposed; O's provenance/ledger walls then apply in full — the
    # loop is a proposal-only ask charged to the ledger, never tracked
    # or auto-applied, and only the owner's keep makes it explicit.
    now = datetime.now(UTC).replace(tzinfo=None)
    mail = [loops_svc.MessageEvent(
        stream="email", direction="outbound",
        counterparty_key="sam@example.com", counterparty_label="Sam",
        occurred_at=now - timedelta(days=4),
        text="Could you review the contract redlines?",
        subject="Contract", thread_key="t1",
    )]
    result = await loops_svc.sync_open_loops(session, mock_user.id, mail, now=now)
    loop = result.created[0]
    assert loop.state == "proposed"
    assert loops_svc.ratification_provenance(loop) == "proposed"
    items, tracked, proposal_count = await loops_svc.brief_open_loops(
        session, mock_user.id, now=now)
    assert tracked == 0 and proposal_count == 1
    assert items[0]["ratification"] == "proposed"
    assert items[0]["proposal_only"] is True
    entries = await _ledger(session, mock_user.id)
    assert len(entries) == 1
    assert entries[0].subject_type == "open_loop"
    assert entries[0].surface == "brief"
    kept = await loops_svc.ratify(session, mock_user.id, loop.id)
    assert loops_svc.ratification_provenance(kept) == "explicit"
    assert (kept.data or {}).get("ratified_by") == "user"
