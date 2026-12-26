"""Megaloop INTEGRATION 3: N x O x Q cross-lane walls.

Synthetic only. Pins the semantics the N/O/Q merges had to decide:
N's sensitive-label fallback holds on O's one life map (claims AND
groups), O's map-surface ledger rows survive I's export/restore, and
Q's OAuth tokens never ride along in the exit archive.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import select

from app.models.ask_ledger import AskLedgerEntry
from app.models.auth import User
from app.models.config import Extension
from app.models.inference import InferredStructure
from app.models.sources import SourceConnection
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.amendments import set_sensitive_consent
from app.services.onboarding import build_life_map
from app.services.source_secrets import set_source_secret


def _structure(owner_id, *, label, kind="routine", state="ratified",
               confidence=0.95, pattern=None):
    return InferredStructure(
        owner_user_id=owner_id, kind=kind, label=label, state=state,
        existence_confidence=confidence, label_confidence=confidence,
        derivation_key=uuid.uuid4().hex, detector="test",
        evidence_day_count=10, source_kinds=["calendar"],
        pattern=pattern or {"was_ratified": True},
    )


@pytest.mark.asyncio
async def test_renamed_sensitive_label_withheld_from_one_life_map(
        session, mock_user):
    # N (RT-05): renamed into a sensitive label, no pattern flag.
    # O: one life map; groups must not leak what claims withhold.
    session.add_all([
        _structure(mock_user.id, label="Therapy Tuesdays"),
        _structure(mock_user.id, label="Robotics club", kind="project"),
    ])
    await session.commit()

    life_map = await build_life_map(session, mock_user.id)
    assert life_map["withheld_sensitive_count"] == 1
    assert [c["label"] for c in life_map["claims"]] == ["Robotics club"]
    grouped_labels = [
        entry["label"]
        for entries in life_map["groups"].values() for entry in entries
    ]
    assert grouped_labels == ["Robotics club"]

    await set_sensitive_consent(session, mock_user.id, {"health": True})
    await session.commit()
    life_map = await build_life_map(session, mock_user.id)
    assert life_map["withheld_sensitive_count"] == 0
    assert {c["label"] for c in life_map["claims"]} == {
        "Therapy Tuesdays", "Robotics club"}


@pytest.mark.asyncio
async def test_map_surface_ledger_row_round_trips_export_restore(
        session, mock_user):
    # O charges map asks on surface="map" (migration 054); I's
    # export/restore must preserve that surface, not drop/relabel it.
    structure = _structure(mock_user.id, label="Robotics club",
                           kind="project", state="proposed")
    session.add(structure)
    await session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    session.add(AskLedgerEntry(
        owner_user_id=mock_user.id, ask_class="structure",
        subject_type="inferred_structure", subject_id=structure.id,
        surface="map", budget_phase="cold", value_score=0.9,
        surfaced_at=now - timedelta(days=1)))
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
    assert entries[0].surface == "map"
    assert entries[0].subject_id != structure.id


@pytest.mark.asyncio
async def test_oauth_tokens_never_in_exit_archive(session, mock_user):
    # Q stores OAuth tokens as SourceSecrets; I's archive is the exit
    # path and must carry zero credential material.
    extension_id = "com.lifelog.gmail"
    if await session.get(Extension, extension_id) is None:
        session.add(Extension(id=extension_id, version="0.1.0", config={
            "id": extension_id, "version": "0.1.0",
            "capabilities": ["collector", "normalizer"]}))
    connection = SourceConnection(
        user_id=mock_user.id, extension_id=extension_id,
        name="Gmail", config={})
    session.add(connection)
    await session.flush()
    canary = f"oauth-canary-{uuid.uuid4().hex}"
    await set_source_secret(session, connection.id, "access_token", canary)
    await set_source_secret(session, connection.id, "refresh_token", canary)
    await set_source_secret(session, connection.id, "oauth_pending", canary)
    await session.commit()

    archive = await build_account_export_zip(session, mock_user)
    assert canary.encode() not in archive
    assert b"access_token" not in archive
    assert b"refresh_token" not in archive
    assert b"oauth_pending" not in archive
