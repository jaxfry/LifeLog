"""Megaloop I: export/forget completeness.

Inferred structures/evidence/memberships/constraints + open loops +
forget tombstones round-trip export->restore (tombstone wins); forget
cascades to derived inferences, open-loop quotes and orphan entities;
tombstones block re-derivation; disconnect-and-erase a source deletes
secrets/records/derivations with a verified receipt while multi-source
facts survive on remaining evidence. Synthetic data only.
"""

import io
import json
import uuid
import zipfile
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import ClaimEvidence, MemoryClaim
from app.models.config import Extension
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
    UserConstraint,
)
from app.models.ingest import Event, RawLog
from app.models.kernel import Entity
from app.models.open_loops import OpenLoop
from app.models.sources import SourceCheckpoint, SourceConnection, SourceRecord
from app.services.account_export import build_account_export_zip
from app.services.account_import import import_account_export
from app.services.capture_privacy import erase_capture
from app.services.forget_tombstones import is_tombstoned, record_tombstones
from app.services.source_erase import disconnect_and_erase_source
from app.services.source_secrets import set_source_secret

NOW = datetime(2027, 1, 4, 15, 0)


async def _user(session: AsyncSession) -> User:
    user = User(username=f"u{uuid.uuid4().hex[:8]}",
                hashed_password="<redacted>", is_active=True)
    session.add(user)
    await session.commit()
    return user


async def _structure(session, owner, *, key, evidence_targets, entity=None):
    structure = InferredStructure(
        owner_user_id=owner.id, kind="routine", label=f"label {key}",
        state="ratified", existence_confidence=0.9, label_confidence=0.8,
        pattern={"seed_features": [key]},
        entity_id=entity.id if entity else None,
        evidence_day_count=len(evidence_targets), source_kinds=["note"],
        derivation_key=key, detector="test",
    )
    session.add(structure)
    await session.flush()
    for index, target_id in enumerate(evidence_targets):
        session.add(StructureEvidence(
            structure_id=structure.id, target_type="capture",
            target_id=target_id, role="support", signal_group="test",
            weight=1.0, occurred_at=NOW - timedelta(days=index)))
    await session.commit()
    return structure


@pytest.mark.asyncio
@pytest.mark.integration
async def test_export_restore_inferred_loops_tombstones(session: AsyncSession):
    owner = await _user(session)
    capture = Capture(user_id=owner.id, kind="note", status="ready",
                      captured_at=NOW, timezone="UTC",
                      text_content="studio session notes")
    session.add(capture)
    await session.flush()
    structure = await _structure(
        session, owner, key="inference:test:keep", evidence_targets=[capture.id])
    session.add_all([
        MembershipAssignment(
            owner_user_id=owner.id, structure_id=structure.id,
            target_type="capture", target_id=capture.id,
            start_time=NOW, end_time=NOW + timedelta(hours=1),
            p=0.9, band="certain", derivation_key="membership:test:1"),
        UserConstraint(
            owner_user_id=owner.id, constraint_type="rename",
            structure_id=structure.id, payload={"label": "Studio"},
            fingerprint="fp1", active=True),
        OpenLoop(
            owner_user_id=owner.id, kind="owe_reply", state="ratified",
            origin="deterministic", dedupe_key="loop:keep",
            counterparty_key="sam", title="Reply to Sam",
            evidence=[{"quote": "ping", "source_ref": str(capture.id)}],
            confidence=0.9, opened_at=NOW, draft_text="hi",
            draft_state="staged", draft_staged_at=NOW),
    ])
    await record_tombstones(
        session, owner.id, "structure_derivation", ["inference:test:forgotten"])
    await session.commit()

    archive = await build_account_export_zip(session, owner)
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        names = set(zf.namelist())
        assert {"inferred_structures.json", "forget_tombstones.json",
                "open_loops.json"} <= names
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["counts"]["inferred_structures"] == 1
        assert manifest["counts"]["forget_tombstones"] == 1
        # Tombstones are hashes only: the forgotten key never appears.
        assert b"inference:test:forgotten" not in zf.read("forget_tombstones.json")

    restored = await _user(session)
    summary = await import_account_export(session, restored, archive)
    await session.commit()
    assert summary["inferred_structures"] == 1
    assert summary["structure_evidence"] == 1
    assert summary["memberships"] == 1
    assert summary["user_constraints"] == 1
    assert summary["open_loops"] == 1
    assert summary["forget_tombstones"] == 1
    loop = (await session.execute(select(OpenLoop).where(
        OpenLoop.owner_user_id == restored.id))).scalars().one()
    assert loop.draft_staged_at == NOW
    assert await is_tombstoned(
        session, restored.id, "structure_derivation", "inference:test:forgotten")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_restore_tombstone_wins_over_archive_structure(session: AsyncSession):
    owner = await _user(session)
    capture = Capture(user_id=owner.id, kind="note", status="ready",
                      captured_at=NOW, timezone="UTC", text_content="x")
    session.add(capture)
    await session.flush()
    await _structure(session, owner, key="inference:test:doomed",
                     evidence_targets=[capture.id])
    archive = await build_account_export_zip(session, owner)

    restored = await _user(session)
    # The target account already forgot this derivation: restore must
    # not resurrect it from an older export.
    await record_tombstones(
        session, restored.id, "structure_derivation", ["inference:test:doomed"])
    await session.commit()
    summary = await import_account_export(session, restored, archive)
    await session.commit()
    assert summary["inferred_structures"] == 0
    assert any("forgotten" in item for item in summary["skipped"])


@pytest.mark.asyncio
@pytest.mark.integration
async def test_forget_capture_cascades_derived_and_orphan_entity(
        session: AsyncSession):
    owner = await _user(session)
    doomed = Capture(user_id=owner.id, kind="note", status="ready",
                     captured_at=NOW, timezone="UTC",
                     text_content="canary-quokka studio")
    survivor = Capture(user_id=owner.id, kind="note", status="ready",
                       captured_at=NOW, timezone="UTC",
                       text_content="other day")
    entity = Entity(owner_user_id=owner.id, entity_type="place",
                    name="Quokka Studio", canonical_key="quokka studio")
    session.add_all([doomed, survivor, entity])
    await session.flush()
    sole = await _structure(session, owner, key="inference:test:sole",
                            evidence_targets=[doomed.id], entity=entity)
    multi = await _structure(
        session, owner, key="inference:test:multi",
        evidence_targets=[doomed.id, survivor.id])
    session.add(OpenLoop(
        owner_user_id=owner.id, kind="owe_reply", state="ratified",
        origin="deterministic", dedupe_key="loop:canary",
        counterparty_key="sam", title="Reply about canary-quokka",
        evidence=[{"quote": "canary-quokka quote",
                   "source_ref": str(doomed.id)}],
        confidence=0.9, opened_at=NOW, draft_text="canary-quokka draft",
        draft_state="staged"))
    await session.commit()

    _paths, report = await erase_capture(
        session, capture=doomed, owner_user_id=owner.id)
    await session.commit()
    assert report["derived_forget"]["structures_forgotten"] == 1
    assert await session.get(InferredStructure, sole.id) is None
    # Multi-evidence structure survives, recomputed on remaining evidence.
    kept = await session.get(InferredStructure, multi.id)
    assert kept is not None and kept.evidence_day_count == 1
    # Orphan entity (only lineage was the forgotten structure) is gone.
    assert await session.get(Entity, entity.id) is None
    loop = (await session.execute(select(OpenLoop).where(
        OpenLoop.dedupe_key == "loop:canary"))).scalars().one()
    assert loop.state == "dropped"
    assert "canary" not in loop.title and not loop.evidence
    assert not loop.draft_text
    assert await is_tombstoned(
        session, owner.id, "structure_derivation", "inference:test:sole")
    assert await is_tombstoned(session, owner.id, "open_loop_dedupe", "loop:canary")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_tombstone_blocks_open_loop_reproposal(session: AsyncSession):
    from app.services import open_loops as svc

    owner = await _user(session)
    await record_tombstones(session, owner.id, "open_loop_dedupe", [])
    messages = [
        svc.MessageEvent(
            stream="email", direction="inbound", counterparty_key="sam@x",
            counterparty_label="Sam", thread_key="t1", subject="hi",
            text="can you send the file?", occurred_at=NOW - timedelta(days=5)),
    ]
    result = await svc.sync_open_loops(session, owner.id, messages, now=NOW)
    assert result.created
    dedupe = result.created[0].dedupe_key
    # Forget it: scrub + tombstone, then re-sync same evidence.
    await record_tombstones(session, owner.id, "open_loop_dedupe", [dedupe])
    loop = result.created[0]
    loop.state = "dropped"
    loop.title = "[forgotten]"
    loop.evidence = []
    session.add(loop)
    await session.commit()
    result2 = await svc.sync_open_loops(session, owner.id, messages, now=NOW)
    assert not result2.created and not result2.updated
    assert result2.suppressed_skipped >= 1


@pytest.mark.asyncio
@pytest.mark.integration
async def test_disconnect_erase_source_verified_receipt(session: AsyncSession):
    owner = await _user(session)
    extension = Extension(id="com.test.source", version="1")
    connection = SourceConnection(
        user_id=owner.id, extension_id=extension.id, name="Test source",
        config={"endpoint": "https://example.invalid"})
    session.add_all([extension, connection])
    await session.flush()
    record = SourceRecord(connection_id=connection.id,
                          external_key="msg-1", current_revision="1")
    raw = RawLog(owner_user_id=owner.id, device_id="d",
                 extension_id=extension.id,
                 source_connection_id=connection.id, external_key="msg-1",
                 payload={"text": "canary-erase-me"}, payload_hash="h1")
    capture = Capture(user_id=owner.id, kind="note", status="ready",
                      captured_at=NOW, timezone="UTC",
                      text_content="canary-erase-me",
                      source_connection_id=connection.id)
    session.add_all([record, raw, capture,
                     SourceCheckpoint(connection_id=connection.id,
                                      stream="default", value={"c": 1})])
    await session.flush()
    event = Event(owner_user_id=owner.id, source_log_id=raw.id,
                  event_type="note", start_time=NOW, end_time=NOW,
                  data={"text": "canary-erase-me"})
    session.add(event)
    await session.flush()
    # Sole-evidence claim dies; multi-source claim survives.
    sole_claim = MemoryClaim(
        owner_user_id=owner.id, kind="attribute", predicate="likes",
        value={"x": "canary-erase-me"}, reconciliation_status="accepted",
        extractor="test", extraction_version=1, ontology_version="1",
        derivation_key="claim:sole")
    multi_claim = MemoryClaim(
        owner_user_id=owner.id, kind="attribute", predicate="likes",
        value={"x": "tea"}, reconciliation_status="accepted",
        extractor="test", extraction_version=1, ontology_version="1",
        derivation_key="claim:multi")
    other_capture = Capture(user_id=owner.id, kind="note", status="ready",
                            captured_at=NOW, timezone="UTC",
                            text_content="tea")
    session.add_all([sole_claim, multi_claim, other_capture])
    await session.flush()
    session.add_all([
        ClaimEvidence(claim_id=sole_claim.id, event_id=event.id),
        ClaimEvidence(claim_id=multi_claim.id, event_id=event.id),
        ClaimEvidence(claim_id=multi_claim.id,
                      source_record_id=record.id, role="context"),
    ])
    # Accepted commitment sourced only from the erased capture: keep/drop.
    commitment = Commitment(
        owner_user_id=owner.id, title="Return the canary recorder",
        status="planned", data={"capture_ids": [str(capture.id)],
                                "user_confirmed": True})
    session.add(commitment)
    await set_source_secret(session, connection.id, "api_token", "s3cret")
    await session.commit()
    # Give multi_claim a surviving evidence row via a second claim-evidence
    # anchor that is not erased: use role correction on... simplest is a
    # span-less row pointing at nothing is invalid, so instead assert the
    # sole/multi split through a second event from another raw log.
    other_raw = RawLog(owner_user_id=owner.id, device_id="d",
                       extension_id="com.test.other",
                       payload={"text": "tea"}, payload_hash="h2")
    session.add(other_raw)
    await session.flush()
    other_event = Event(owner_user_id=owner.id, source_log_id=other_raw.id,
                        event_type="note", start_time=NOW, end_time=NOW,
                        data={"text": "tea"})
    session.add(other_event)
    await session.flush()
    session.add(ClaimEvidence(claim_id=multi_claim.id,
                              event_id=other_event.id, role="context"))
    await session.commit()

    receipt, _paths = await disconnect_and_erase_source(
        session, owner_user_id=owner.id, connection=connection)
    await session.commit()
    assert receipt["verified"] is True, receipt
    assert all(v == 0 for v in receipt["remaining"].values())
    counts = receipt["counts"]
    assert counts["secrets_deleted"] == 1
    assert counts["checkpoints_deleted"] == 1
    assert counts["source_records_deleted"] == 1
    assert counts["raw_logs_deleted"] == 1
    assert counts["events_deleted"] == 1
    assert counts["captures_deleted"] == 1
    assert counts["claims_deleted"] == 1
    assert counts["claims_surviving_on_remaining_evidence"] == 1
    assert counts["commitment_keep_drop_items"] == 1
    assert await session.get(MemoryClaim, sole_claim.id) is None
    assert await session.get(MemoryClaim, multi_claim.id) is not None
    assert await session.get(Commitment, commitment.id) is not None
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.kind == "source_erased_commitment"))).scalars().one()
    assert item.payload["commitment_id"] == str(commitment.id)
    archive = await build_account_export_zip(session, owner)
    assert b"canary-erase-me" not in archive
    assert b"s3cret" not in archive


@pytest.mark.asyncio
@pytest.mark.integration
async def test_disconnect_erase_endpoint_returns_receipt(
        async_client: AsyncClient, session: AsyncSession, mock_user: User):
    session.add(mock_user)
    session.add(Extension(
        id="com.lifelog.canvas", version="1.0.0",
        config={"id": "com.lifelog.canvas", "version": "1.0.0",
                "capabilities": ["collector", "normalizer"]}))
    await session.commit()
    created = await async_client.post("/api/v1/sources", json={
        "extension_id": "com.lifelog.canvas", "name": "Endpoint source",
        "config": {}, "secrets": {"api_token": "tok"},
    })
    assert created.status_code == 201, created.text
    connection_id = created.json()["id"]
    erased = await async_client.post(
        f"/api/v1/sources/{connection_id}/disconnect-erase")
    assert erased.status_code == 200, erased.text
    receipt = erased.json()
    assert receipt["verified"] is True
    assert receipt["counts"]["secrets_deleted"] == 1
    assert "backups" in receipt["backups_note"].lower()
