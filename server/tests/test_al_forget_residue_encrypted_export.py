"""Megaloop AL (cycle 9): forget residue classes + encrypted export.

FINAL-c7 finding 9 / review R06 residue classes, each proven closed
or disclosed: non-iOS raw-log payloads, paraphrase-shaped summary /
timeline / notification / review copies quoting distinctive tokens,
shared content-addressed blobs, entity/measurement derivations, and
the unencrypted whole-life export ZIP (now an encrypted option with
import round-trip). Synthetic data only.
"""

import json
import uuid
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact
from app.models.context import ReviewItem
from app.models.files import ContentChunk, FileAttachment, Notification
from app.models.ingest import Event, RawLog
from app.models.intelligence import MemorySummary
from app.models.kernel import Entity, EntityMerge, Measurement
from app.models.processing import DailySummary, TimelineEntry
from app.services.capture_privacy import erase_capture
from app.services.encrypted_export import (
    EncryptedExportError,
    decrypt_export_bytes,
    encrypt_export_bytes,
    is_encrypted_export,
)
from app.services.forget_cascade import cascade_forget_derived

NOW = datetime(2027, 1, 4, 15, 0)
CANARY = "CANARY-AL-739391"
PASS = "correct horse battery staple"


async def _user(session: AsyncSession) -> User:
    user = User(username=f"u{uuid.uuid4().hex[:8]}", hashed_password="x")
    session.add(user)
    await session.commit()
    return user


# ---------------------------------------------------------- encrypted export


def test_encrypted_export_roundtrip_tamper_and_wrong_passphrase() -> None:
    plaintext = (b"PK\x03\x04 fake zip " + CANARY.encode()) * 5000
    blob = encrypt_export_bytes(plaintext, PASS)
    assert is_encrypted_export(blob)
    assert CANARY.encode() not in blob
    assert decrypt_export_bytes(blob, PASS) == plaintext
    with pytest.raises(EncryptedExportError):
        decrypt_export_bytes(blob, "wrong passphrase entirely")
    with pytest.raises(EncryptedExportError):
        decrypt_export_bytes(blob, None)
    tampered = blob[:-1] + bytes([blob[-1] ^ 1])
    with pytest.raises(EncryptedExportError):
        decrypt_export_bytes(tampered, PASS)
    with pytest.raises(EncryptedExportError):  # truncation never passes
        decrypt_export_bytes(blob[: len(blob) // 2], PASS)
    with pytest.raises(EncryptedExportError):  # short passphrase refused
        encrypt_export_bytes(plaintext, "short")


@pytest.mark.asyncio
@pytest.mark.integration
async def test_encrypted_export_api_roundtrip_and_import(
    session: AsyncSession, async_client: AsyncClient, mock_user: User,
) -> None:
    capture = Capture(
        user_id=mock_user.id, kind="note", status="ready", captured_at=NOW,
        timezone="UTC", text_content=f"note {CANARY}")
    session.add(capture)
    await session.commit()

    missing = await async_client.get("/api/v1/account/export?encrypted=true")
    assert missing.status_code == 400, missing.text

    exported = await async_client.get(
        "/api/v1/account/export?encrypted=true",
        headers={"X-LifeLog-Export-Passphrase": PASS})
    assert exported.status_code == 200, exported.text
    assert exported.headers["x-lifelog-export-encryption"] == "scrypt-aes-256-gcm"
    assert is_encrypted_export(exported.content)
    assert CANARY.encode() not in exported.content
    plain = decrypt_export_bytes(exported.content, PASS)
    assert plain[:2] == b"PK"
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(plain)) as archive:
        whole = b"".join(archive.read(name) for name in archive.namelist())
    assert CANARY.encode() in whole

    # Wrong passphrase on import: loud 400, no partial restore.
    bad = await async_client.post(
        "/api/v1/account/import",
        files={"file": ("export.zip.llenc", exported.content,
                        "application/octet-stream")},
        headers={"X-LifeLog-Export-Passphrase": "not the passphrase"})
    assert bad.status_code == 400, bad.text

    # Decrypted archive restores into a fresh account (exit still works).
    from app.services.account_import import import_account_export

    fresh = await _user(session)
    summary = await import_account_export(session, fresh, plain)
    await session.commit()
    assert summary["captures"] == 1


# ------------------------------------------------------------- raw-log residue


@pytest.mark.asyncio
@pytest.mark.integration
async def test_non_ios_raw_log_payload_erased_with_note(session: AsyncSession) -> None:
    owner = await _user(session)
    raw = RawLog(
        owner_user_id=owner.id, device_id="d1",
        extension_id="com.example.android-notes",
        payload={"events": [
            {"id": "n1", "type": "note",
             "data": {"text": f"secret {CANARY}", "external_id": "n1"}},
            {"id": "n2", "type": "note", "data": {"text": "keep me"}},
        ], "echo": f"secret {CANARY}"},
        payload_hash="h-al-1")
    session.add(raw)
    await session.flush()
    event = Event(
        owner_user_id=owner.id, source_log_id=raw.id, event_type="note",
        start_time=NOW, end_time=NOW,
        data={"text": f"secret {CANARY}", "external_id": "n1",
              "observation_kind": "user_authored"})
    session.add(event)
    await session.flush()
    capture = Capture(
        user_id=owner.id, kind="note", status="ready", captured_at=NOW,
        timezone="UTC", text_content=f"secret {CANARY}",
        context_hints={"source_event_id": str(event.id),
                       "source_log_id": str(raw.id)})
    session.add(capture)
    await session.commit()

    _paths, report = await erase_capture(
        session, capture=capture, owner_user_id=owner.id)
    await session.commit()

    refreshed = await session.get(RawLog, raw.id)
    assert refreshed is not None
    payload_text = json.dumps(refreshed.payload)
    assert CANARY not in payload_text
    assert "keep me" in payload_text  # sibling record untouched
    assert report["residue_disclosure"]  # unreachable classes disclosed


@pytest.mark.asyncio
@pytest.mark.integration
async def test_derived_copy_classes_scrubbed_on_capture_forget(
    session: AsyncSession,
) -> None:
    owner = await _user(session)
    capture = Capture(
        user_id=owner.id, kind="note", status="ready", captured_at=NOW,
        timezone="UTC", text_content=f"the code is {CANARY} today")
    session.add(capture)
    await session.flush()
    session.add_all([
        MemorySummary(
            owner_user_id=owner.id, scope_type="topic",
            summary_text=f"Owner mentioned {CANARY} (paraphrased copy).",
            observations=[{"note": CANARY}], dependency_hash="d1",
            derivation_key="al-summary"),
        DailySummary(
            owner_user_id=owner.id, logical_date="2027-01-04",
            summary_text=f"Day included {CANARY}.",
            key_activities=[f"did {CANARY}"]),
        TimelineEntry(
            owner_user_id=owner.id, start_time=NOW, end_time=NOW,
            activity=f"Activity {CANARY}", notes=CANARY),
        Notification(
            owner_user_id=owner.id, kind="memory_digest",
            title=f"Digest {CANARY}", body=f"body {CANARY}",
            scheduled_for=NOW, payload={"items": [{"title": CANARY}]}),
        ReviewItem(
            user_id=owner.id, kind="proposal", source_type="test",
            source_id=uuid.uuid4(), title=f"Review {CANARY}",
            summary=CANARY, payload={"quote": CANARY}),
    ])
    await session.commit()

    _paths, report = await erase_capture(
        session, capture=capture, owner_user_id=owner.id)
    await session.commit()

    assert report["memory_summaries_scrubbed"] == 1
    assert report["daily_summaries_scrubbed"] == 1
    assert report["timeline_entries_scrubbed"] == 1
    assert report["notifications_scrubbed"] == 1
    assert report["review_items_scrubbed"] == 1
    for model in (MemorySummary, DailySummary, TimelineEntry,
                  Notification, ReviewItem):
        rows = list((await session.execute(select(model))).scalars())
        assert rows and CANARY not in json.dumps(
            [row.model_dump() for row in rows], default=str), model


# --------------------------------------------------------------- shared blobs


@pytest.mark.asyncio
@pytest.mark.integration
async def test_shared_attachment_survives_sibling_capture_erase(
    session: AsyncSession,
) -> None:
    owner = await _user(session)
    attachment = FileAttachment(
        owner_user_id=owner.id, filename="photo.jpg",
        stored_path="ab/cd/sharedblob", mime_type="image/jpeg",
        content_hash="sharedblob")
    session.add(attachment)
    await session.flush()
    chunk = ContentChunk(
        file_id=attachment.id, sequence=0, content=f"ocr {CANARY}",
        content_type="text")
    captures = [
        Capture(user_id=owner.id, kind="photo", status="ready",
                captured_at=NOW, timezone="UTC")
        for _ in range(2)
    ]
    session.add_all([chunk, *captures])
    await session.flush()
    session.add_all([
        CaptureArtifact(capture_id=c.id, file_id=attachment.id)
        for c in captures
    ])
    await session.commit()

    paths, report = await erase_capture(
        session, capture=captures[0], owner_user_id=owner.id)
    await session.commit()
    assert report["shared_blobs_retained"] == 1
    assert paths == []  # nothing queued for physical deletion
    assert await session.get(FileAttachment, attachment.id) is not None
    assert await session.get(ContentChunk, chunk.id) is not None
    assert await session.get(Capture, captures[1].id) is not None

    paths, report = await erase_capture(
        session, capture=captures[1], owner_user_id=owner.id)
    await session.commit()
    assert report["shared_blobs_retained"] == 0
    assert [str(p) for p in paths] == ["ab/cd/sharedblob"]
    assert await session.get(FileAttachment, attachment.id) is None


# ------------------------------------------------- entity/measurement residue


@pytest.mark.asyncio
@pytest.mark.integration
async def test_cascade_deletes_chunk_measurement_and_merge_snapshot(
    session: AsyncSession,
) -> None:
    owner = await _user(session)
    entity = Entity(owner_user_id=owner.id, entity_type="place",
                    name=f"Place {CANARY}", canonical_key="place:al")
    other = Entity(owner_user_id=owner.id, entity_type="place",
                   name="Other", canonical_key="place:other")
    session.add_all([entity, other])
    await session.flush()
    raw = RawLog(owner_user_id=owner.id, device_id="d",
                 extension_id="com.test", payload={}, payload_hash="h-al-2")
    session.add(raw)
    await session.flush()
    event = Event(owner_user_id=owner.id, source_log_id=raw.id,
                  event_type="visit", start_time=NOW, end_time=NOW, data={})
    session.add(event)
    await session.flush()
    chunk_id = event.id
    session.add_all([
        Measurement(owner_user_id=owner.id, entity_id=entity.id,
                    metric="visits", value=3.0, source_event_id=event.id),
        EntityMerge(survivor_id=other.id, merged_id=entity.id,
                    snapshot={"name": f"Place {CANARY}"}),
    ])
    await session.commit()

    counts = await cascade_forget_derived(
        session, owner.id, erased_ids={chunk_id},
        candidate_entity_ids={entity.id})
    await session.commit()
    assert counts["measurements_deleted"] == 1
    assert counts["entities_deleted"] == 1
    assert await session.get(Entity, entity.id) is None
    assert list((await session.execute(select(EntityMerge))).scalars()) == []
    assert await session.get(Entity, other.id) is not None
