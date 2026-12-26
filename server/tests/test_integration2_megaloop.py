"""Megaloop INTEGRATION 2: H walls over J/K, I export over H ledger.

Synthetic only. Pins the cross-lane semantics the merges had to decide:
dormant asks charge the ask ledger (and die over budget), brief payload
excludes sensitive + legacy auto-ratified structure, K life map respects
H sensitive consent, and the ask ledger round-trips export->restore.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.context import ReviewItem
from app.models.inference import InferredStructure
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.amendments import set_sensitive_consent
from app.services.inference import surface_dormant_asks
from app.services.inference_wiring import brief_structure_payload
from app.services.onboarding import build_life_map


def _structure(owner_id, *, label, kind="employment", state="dormant",
               confidence=0.9, pattern=None, last_evidence_days=60):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=confidence, label_confidence=confidence,
        derivation_key=uuid.uuid4().hex, detector="test",
        evidence_day_count=10, source_kinds=["calendar"],
        pattern=pattern or {"was_ratified": True},
        last_evidence_at=datetime.now(UTC).replace(tzinfo=None)
        - timedelta(days=last_evidence_days),
    )


@pytest.mark.asyncio
async def test_dormant_ask_charges_ledger_and_respects_budget(session, mock_user):
    structure = _structure(mock_user.id, label="Acme Office")
    session.add(structure)
    await session.commit()

    assert await surface_dormant_asks(session, mock_user.id) == 1
    entries = list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert len(entries) == 1
    assert entries[0].ask_class == "dormant_reask"
    assert entries[0].subject_id == structure.id
    cards = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == mock_user.id,
            ReviewItem.status == "pending"))).scalars())
    assert len(cards) == 1
    # Outstanding card is never double-surfaced or double-charged.
    assert await surface_dormant_asks(session, mock_user.id) == 0
    entries = list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == mock_user.id))).scalars())
    assert len(entries) == 1


@pytest.mark.asyncio
async def test_dormant_ask_denied_over_ledger_budget(session, mock_user):
    # Cold-phase structure cap is 2/7d: two recent structure asks deny a third.
    now = datetime.now(UTC).replace(tzinfo=None)
    for _ in range(2):
        session.add(AskLedgerEntry(
            owner_user_id=mock_user.id, ask_class="structure",
            subject_type="inferred_structure", subject_id=uuid.uuid4(),
            surface="inbox", budget_phase="cold", surfaced_at=now,
            verdict="rejected", verdict_at=now))
    structure = _structure(mock_user.id, label="Acme Office")
    session.add(structure)
    await session.commit()

    assert await surface_dormant_asks(session, mock_user.id) == 0
    cards = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == mock_user.id))).scalars())
    assert cards == []
    # No dormant_asked_at stamp: it can surface when the budget frees.
    await session.refresh(structure)
    assert "dormant_asked_at" not in (structure.pattern or {})


@pytest.mark.asyncio
async def test_brief_payload_excludes_sensitive_and_auto_ratified(session, mock_user):
    session.add_all([
        _structure(mock_user.id, label="Acme Office", state="ratified",
                   pattern={"was_ratified": True}),
        _structure(mock_user.id, label="Clinic routine", kind="routine",
                   state="ratified",
                   pattern={"was_ratified": True,
                            "sensitive_category": "health"}),
        _structure(mock_user.id, label="Old Home", kind="place",
                   state="ratified", pattern={"auto_ratified": True}),
        _structure(mock_user.id, label="Maybe Job", state="proposed"),
    ])
    await session.commit()

    payload = await brief_structure_payload(session, mock_user.id)
    assert [row["label"] for row in payload] == ["Acme Office"]


@pytest.mark.asyncio
async def test_k_life_map_respects_h_sensitive_consent(session, mock_user):
    session.add(_structure(
        mock_user.id, label="Clinic routine", kind="routine",
        state="proposed", pattern={"sensitive_category": "health"}))
    await session.commit()

    life_map = await build_life_map(session, mock_user.id)
    assert life_map["withheld_sensitive_count"] == 1
    assert life_map["claims"] == []

    await set_sensitive_consent(session, mock_user.id, {"health": True})
    await session.commit()
    life_map = await build_life_map(session, mock_user.id)
    assert life_map["withheld_sensitive_count"] == 0
    assert [c["label"] for c in life_map["claims"]] == ["Clinic routine"]


@pytest.mark.asyncio
async def test_ask_ledger_round_trips_export_restore(session, mock_user):
    structure = _structure(mock_user.id, label="Acme Office", state="proposed")
    session.add(structure)
    await session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    session.add(AskLedgerEntry(
        owner_user_id=mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=structure.id,
        surface="inbox", budget_phase="cold", value_score=1.5,
        surfaced_at=now - timedelta(days=1), verdict="rejected",
        verdict_at=now))
    await session.commit()

    archive = await build_account_export_zip(session, mock_user)
    restored_user = User(username=f"u{uuid.uuid4().hex[:8]}",
                         hashed_password="x")
    session.add(restored_user)
    await session.commit()
    summary = await import_account_export(session, restored_user, archive)
    await session.commit()

    assert summary["ask_ledger_entries"] == 1
    entries = list((await session.execute(
        select(AskLedgerEntry).where(
            AskLedgerEntry.owner_user_id == restored_user.id))).scalars())
    assert len(entries) == 1
    assert entries[0].verdict == "rejected"
    # Subject remapped to the restored structure, not the source id.
    assert entries[0].subject_id != structure.id
    restored = await session.get(InferredStructure, entries[0].subject_id)
    assert restored is not None and restored.label == "Acme Office"
