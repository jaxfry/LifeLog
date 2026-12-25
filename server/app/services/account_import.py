"""Restore a portable account export ZIP into a fresh account (anti-lock-in).

The inverse of ``account_export``: commitments, memories (claims), captures
with their original files, life areas, About Me declarations and conversations
are rebuilt under the importing owner with freshly remapped ids (exported ids
are never reused, so an archive cannot claim another account's rows).

Never restored, by design: connected-app grants, tokens, passwords or any
secret (none are in the archive) — connected apps must be re-granted.
Derived projections (search documents, evidence spans, readings, embeddings)
are also not restored; originals and captures are, and reprocessing rebuilds
the projections. Open commitments get fresh due reminders so a restored life
reminds again.

Safety: manifest format + per-file SHA-256 are verified before anything is
written; unsafe entry names and oversized archives are rejected; importing
over a non-empty account is refused rather than merged/duplicated.
"""

import hashlib
import io
import json
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.files import UPLOAD_DIR
from app.models.assistant_context import Conversation, ConversationTurn, UserContext
from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture, CaptureArtifact
from app.models.claims import MemoryClaim
from app.models.context import ContextLink, LifeArea
from app.models.files import Commitment, FileAttachment
from app.models.planning import WorkBreakdownItem
from app.services.audit import record_audit

MAX_ENTRIES = 20_000
MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024  # 1 GiB
_CAPTURE_KINDS = {"photo", "audio", "video", "note", "file", "scan"}
_CAPTURE_STATUSES = {
    "received", "preserved", "processing", "awaiting_review",
    "ready", "partially_ready", "failed", "cancelled",
}
_COMMITMENT_STATUSES = {"suggested", "planned", "in_progress", "completed", "cancelled"}
_STEP_STATUSES = {"suggested", "ready", "in_progress", "completed", "skipped", "cancelled"}


class ImportRejected(ValueError):
    """Archive is invalid/unsafe (HTTP 400)."""


class ImportConflict(ValueError):
    """Target account is not empty (HTTP 409)."""


def _dt(value: Any) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _read_archive(content: bytes) -> dict[str, bytes]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ImportRejected("Not a ZIP archive") from exc
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES:
        raise ImportRejected(f"Archive has too many entries (>{MAX_ENTRIES})")
    if sum(info.file_size for info in infos) > MAX_UNCOMPRESSED_BYTES:
        raise ImportRejected("Archive uncompressed size exceeds the 1 GiB restore limit")
    payloads: dict[str, bytes] = {}
    for info in infos:
        name = info.filename
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name:
            raise ImportRejected(f"Unsafe archive entry: {name!r}")
        if info.is_dir():
            continue
        payloads[name] = archive.read(info)
    manifest_raw = payloads.get("manifest.json")
    if manifest_raw is None:
        raise ImportRejected("Archive has no manifest.json; not a LifeLog export")
    try:
        manifest = json.loads(manifest_raw)
    except json.JSONDecodeError as exc:
        raise ImportRejected("manifest.json is not valid JSON") from exc
    if manifest.get("format") != "lifelog-account-export-v1":
        raise ImportRejected(f"Unsupported export format: {manifest.get('format')!r}")
    for name, meta in (manifest.get("files") or {}).items():
        data = payloads.get(name)
        if data is None:
            raise ImportRejected(f"Archive is missing {name} listed in the manifest")
        if hashlib.sha256(data).hexdigest() != meta.get("sha256"):
            raise ImportRejected(f"Checksum mismatch for {name}; archive is corrupt or tampered")
    return payloads


def _json(payloads: dict[str, bytes], name: str, default: Any) -> Any:
    raw = payloads.get(name)
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ImportRejected(f"{name} is not valid JSON") from exc


def _remap(value: Any, id_map: dict[str, str]) -> Any:
    """Rewrite exported ids inside JSON payloads to their restored ids."""
    if isinstance(value, str):
        return id_map.get(value, value)
    if isinstance(value, list):
        return [_remap(item, id_map) for item in value]
    if isinstance(value, dict):
        return {key: _remap(item, id_map) for key, item in value.items()}
    return value


async def _assert_fresh(session: AsyncSession, user: User) -> None:
    checks = [
        (Capture, Capture.user_id),
        (Commitment, Commitment.owner_user_id),
        (MemoryClaim, MemoryClaim.owner_user_id),
        (LifeArea, LifeArea.user_id),
        (UserContext, UserContext.owner_user_id),
        (Conversation, Conversation.owner_user_id),
        (SuppressedTopic, SuppressedTopic.owner_user_id),
    ]
    for model, owner_col in checks:
        existing = (await session.execute(
            select(model.id).where(owner_col == user.id).limit(1)
        )).scalars().first()
        if existing is not None:
            raise ImportConflict(
                "Restore requires a fresh account: this account already has "
                f"{model.__tablename__}. Export/wipe first, or restore into a new account."
            )


async def import_account_export(
    session: AsyncSession, user: User, content: bytes
) -> dict[str, Any]:
    """Restore ``content`` (export ZIP bytes) for ``user``. Caller commits."""
    payloads = _read_archive(content)
    await _assert_fresh(session, user)

    areas_payload = _json(payloads, "life_areas.json", [])
    captures_payload = _json(payloads, "captures/index.json", [])
    commitments_payload = _json(payloads, "commitments.json", {})
    claims_payload = _json(payloads, "memories.json", {})
    about_payload = _json(payloads, "about_me.json", [])
    conversations_payload = _json(payloads, "conversations.json", [])
    grants_payload = _json(payloads, "connected_clients.json", [])
    suppressions_payload = _json(payloads, "suppressions.json", [])
    files_payload = _json(payloads, "files.json", None)
    if files_payload is None:  # pre-restore export: originals without linkage
        files_payload = [
            {"id": name, "archive_path": name,
             "filename": PurePosixPath(name).name, "captures": []}
            for name in sorted(payloads) if name.startswith("captures/files/")
        ]

    id_map: dict[str, str] = {}
    skipped: list[str] = []

    area_by_name: dict[str, LifeArea] = {}
    for row in areas_payload:
        area = LifeArea(
            user_id=user.id, slug=row["slug"], name=row["name"],
            description=row.get("description"), icon=row.get("icon"),
            color=row.get("color"), definition=row.get("definition") or {},
            is_active=bool(row.get("is_active", True)),
        )
        session.add(area)
        await session.flush()
        id_map[str(row["id"])] = str(area.id)
        area_by_name[area.name] = area

    capture_ids: dict[str, uuid.UUID] = {}
    for row in captures_payload:
        if row.get("kind") not in _CAPTURE_KINDS:
            raise ImportRejected(f"Unknown capture kind: {row.get('kind')!r}")
        status = row.get("status") if row.get("status") in _CAPTURE_STATUSES else "ready"
        capture = Capture(
            user_id=user.id, kind=row["kind"],
            captured_at=_dt(row.get("captured_at")) or datetime.now(UTC).replace(tzinfo=None),
            timezone=row.get("timezone"), intent=row.get("intent"),
            text_content=row.get("text_content"),
            context_hints=_remap(row.get("context_hints") or {}, id_map),
            privacy=row.get("privacy") or {},
            classification=row.get("classification") or {},
            status=status,
        )
        if _dt(row.get("created_at")):
            capture.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        session.add(capture)
        await session.flush()
        capture_ids[str(row["id"])] = capture.id
        id_map[str(row["id"])] = str(capture.id)
        for area_name in row.get("life_areas") or []:
            area = area_by_name.get(area_name)
            if area is not None:
                session.add(ContextLink(
                    life_area_id=area.id, target_type="capture", target_id=capture.id,
                    source="import",
                ))

    file_ids: dict[str, uuid.UUID] = {}
    restored_files = 0
    for row in files_payload:
        data = payloads.get(row.get("archive_path") or "")
        if data is None:
            skipped.append(f"file {row.get('filename')}: original missing from archive")
            continue
        digest = hashlib.sha256(data).hexdigest()
        if row.get("content_hash") and row["content_hash"] != digest:
            raise ImportRejected(f"Content hash mismatch for {row.get('filename')}")
        stored_path = f"{digest[:2]}/{digest[2:4]}/{digest}"
        destination = UPLOAD_DIR / stored_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            destination.write_bytes(data)
        attachment = FileAttachment(
            owner_user_id=user.id,
            filename=row.get("filename") or "restored-file",
            stored_path=stored_path,
            mime_type=row.get("mime_type") or "application/octet-stream",
            size_bytes=len(data), content_hash=digest,
            category=row.get("category"), tags=row.get("tags") or [],
            description=row.get("description"),
            is_processed=True, processing_status="ready",
        )
        session.add(attachment)
        await session.flush()
        file_ids[str(row["id"])] = attachment.id
        id_map[str(row["id"])] = str(attachment.id)
        restored_files += 1
        for link in row.get("captures") or []:
            capture_id = capture_ids.get(str(link.get("capture_id")))
            if capture_id is not None:
                session.add(CaptureArtifact(
                    capture_id=capture_id, file_id=attachment.id,
                    role=link.get("role") or "original",
                    sequence=int(link.get("sequence") or 0),
                ))

    commitment_ids: dict[str, uuid.UUID] = {}
    restored_commitments: list[Commitment] = []
    for row in commitments_payload.get("commitments") or []:
        if row.get("status") not in _COMMITMENT_STATUSES:
            raise ImportRejected(f"Unknown commitment status: {row.get('status')!r}")
        commitment = Commitment(
            owner_user_id=user.id, title=row["title"],
            description=row.get("description"), status=row["status"],
            due_at=_dt(row.get("due_at")), not_before=_dt(row.get("not_before")),
            completed_at=_dt(row.get("completed_at")),
            confidence=row.get("confidence"), mapping_key=row.get("mapping_key"),
            source_file_id=file_ids.get(str(row.get("source_file_id"))),
            data=_remap(row.get("data") or {}, id_map),
        )
        if _dt(row.get("created_at")):
            commitment.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        session.add(commitment)
        await session.flush()
        commitment_ids[str(row["id"])] = commitment.id
        id_map[str(row["id"])] = str(commitment.id)
        restored_commitments.append(commitment)

    step_ids: dict[str, uuid.UUID] = {}
    steps = commitments_payload.get("steps") or []
    for row in steps:  # parents first pass below; create then link
        commitment_id = commitment_ids.get(str(row.get("commitment_id")))
        if commitment_id is None:
            skipped.append("step for unknown commitment")
            continue
        step = WorkBreakdownItem(
            owner_user_id=user.id, commitment_id=commitment_id, title=row["title"],
            position=int(row.get("position") or 0),
            estimated_minutes=int(row.get("estimated_minutes") or 15),
            status=row["status"] if row.get("status") in _STEP_STATUSES else "ready",
            origin=row.get("origin") or "import",
        )
        session.add(step)
        await session.flush()
        step_ids[str(row["id"])] = step.id
        id_map[str(row["id"])] = str(step.id)
    for row in steps:
        parent = step_ids.get(str(row.get("parent_id")))
        child = step_ids.get(str(row.get("id")))
        if parent and child:
            item = await session.get(WorkBreakdownItem, child)
            if item is not None:
                item.parent_id = parent
                session.add(item)

    restored_claims = 0
    seen_derivations: set[str] = set()
    for row in claims_payload.get("claims") or []:
        derivation = row.get("derivation_key") or f"import:{row.get('id')}"
        if derivation in seen_derivations:
            derivation = f"{derivation}:import:{uuid.uuid4().hex[:8]}"
        seen_derivations.add(derivation)
        canonical_id = None
        if row.get("canonical_target_type") == "commitment":
            canonical_id = commitment_ids.get(str(row.get("canonical_target_id")))
        claim = MemoryClaim(
            owner_user_id=user.id, kind=row["kind"], predicate=row["predicate"],
            value=_remap(row.get("value"), id_map),
            polarity=row.get("polarity") or "positive",
            modality=row.get("modality") or "asserted",
            valid_from=_dt(row.get("valid_from")), valid_until=_dt(row.get("valid_until")),
            time_precision=row.get("time_precision"),
            extraction_confidence=row.get("extraction_confidence"),
            interpretation_confidence=row.get("interpretation_confidence"),
            evidence_authority=row.get("evidence_authority"),
            authority_class=row.get("authority_class"),
            conclusion_confidence=row.get("conclusion_confidence"),
            quality_score=row.get("quality_score"),
            reconciliation_status=row.get("status") or "pending",
            extractor=row.get("extractor") or "imported-export",
            extraction_version=int(row.get("extraction_version") or 1),
            ontology_version=row.get("ontology_version") or "1",
            derivation_key=derivation,
            canonical_target_type=row.get("canonical_target_type") if canonical_id else None,
            canonical_target_id=canonical_id,
            data=_remap(row.get("data") or {}, id_map),
            learned_at=_dt(row.get("learned_at")) or datetime.now(UTC).replace(tzinfo=None),
        )
        session.add(claim)
        await session.flush()
        id_map[str(row["id"])] = str(claim.id)
        restored_claims += 1

    restored_about = 0
    for row in about_payload:
        source_capture = capture_ids.get(str(row.get("source_capture_id")))
        if source_capture is None:
            skipped.append(f"about_me {row.get('key')}: source capture not in archive")
            continue
        session.add(UserContext(
            owner_user_id=user.id, kind=row["kind"], key=row["key"],
            content=row["content"], revision=int(row.get("revision") or 1),
            is_current=bool(row.get("is_current", True)),
            visibility=row.get("visibility") or "global",
            area_id=uuid.UUID(id_map[str(row["area_id"])]) if row.get("area_id") in id_map else None,
            source_capture_id=source_capture,
            observed_at=_dt(row.get("observed_at")) or datetime.now(UTC).replace(tzinfo=None),
            withdrawn_at=_dt(row.get("withdrawn_at")),
        ))
        restored_about += 1

    restored_conversations = 0
    for row in conversations_payload:
        conversation = Conversation(
            owner_user_id=user.id, timezone=row.get("timezone") or "UTC",
            memory_mode=row.get("memory_mode") or "contribute",
            area_id=uuid.UUID(id_map[str(row["area_id"])]) if row.get("area_id") in id_map else None,
        )
        session.add(conversation)
        await session.flush()
        id_map[str(row["id"])] = str(conversation.id)
        for turn in row.get("turns") or []:
            session.add(ConversationTurn(
                conversation_id=conversation.id,
                request_id=turn.get("request_id") or f"import:{turn.get('id')}",
                role=turn["role"], content=turn["content"],
                status=turn.get("status") or "completed",
                result=turn.get("result") or {},
                created_at=_dt(turn.get("created_at")) or datetime.now(UTC).replace(tzinfo=None),
            ))
        restored_conversations += 1

    restored_suppressions = 0
    seen_patterns: set[str] = set()
    for row in suppressions_payload:
        pattern = " ".join(str(row.get("pattern") or "").split())[:200]
        if len(pattern) < 2 or pattern in seen_patterns:
            continue
        seen_patterns.add(pattern)
        topic = SuppressedTopic(
            owner_user_id=user.id, pattern=pattern,
            reason=(str(row["reason"])[:500] if row.get("reason") else None),
        )
        if _dt(row.get("created_at")):
            topic.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        session.add(topic)
        restored_suppressions += 1

    await session.flush()

    from app.services.commitments import ensure_due_reminder

    reminders = 0
    for commitment in restored_commitments:
        if commitment.status in {"planned", "in_progress"} and (
            await ensure_due_reminder(session, commitment) is not None
        ):
            reminders += 1

    summary: dict[str, Any] = {
        "life_areas": len(areas_payload),
        "captures": len(capture_ids),
        "files": restored_files,
        "commitments": len(restored_commitments),
        "steps": len(step_ids),
        "memories": restored_claims,
        "about_me": restored_about,
        "conversations": restored_conversations,
        "suppressions": restored_suppressions,
        "reminders_recreated": reminders,
        "grants_not_restored": len(grants_payload),
        "skipped": skipped,
        "note": "Connected apps were not restored; re-grant them. "
                "Derived search/evidence projections rebuild from originals.",
    }
    await record_audit(
        session, owner_user_id=user.id, actor_type="import",
        action="account_imported",
        detail={k: v for k, v in summary.items() if isinstance(v, int)},
    )
    return summary
