"""Full-account portable open-format ZIP export (anti-lock-in guarantee).

Produces a self-contained, human-readable archive on disk (streaming-friendly so
large media vaults never OOM the API worker):
- LIFE.md (rendered owner-declared About Me entries)
- COMMITMENTS.md + commitments.json (tasks, deadlines, reminders, outcomes)
- captures/index.json + captures/notes/*.md + captures/files/* (all owned originals!)
- memories.json (derived interpretations, kept separate from raw originals)
- about_me.json (structured owner declarations; LIFE.md is the rendering)
- suppressions.json (owner "stop mentioning X" rules; restored on import)
- open_loops.json (follow-up loops incl. dropped-loop tombstones + drafts)
- inferred_structures.json (structures + evidence + soft memberships +
  user constraints: the learned structure, not just raw originals)
- forget_tombstones.json (content-free hashes; a forget survives restore)
- ask_ledger.json (content-free ask history; budget/verdicts survive restore)
- egress_ledger.json (EG: content-free model egress/withheld/queue audit
  rows, detail whitelisted; the record of what left the machine survives
  exit instead of being erased by it)
- subjects.json (subject partitions + consent records; capture/commitment
  subject_id rides their payloads so restore never un-partitions a proxy
  record into the self partition)
- consent_state.json (DS: DI model-lane ratification/switch decisions in
  order, DL per-category sensitive consent, DH learned owner aliases,
  erased-capture tombstones -- consent must survive restore exactly,
  neither lost nor reversed)
- review_items.json (pending Inbox decisions; unaccepted obligations
  must survive restore or be reported skipped, never silently dropped)
- context_links.json + memory_policies.json (Life-Area links and privacy
  policies, so restore never widens a private/selected record to global)
- files.json (every exported original + which captures it belongs to)
- conversations.json (chat continuity)
- life_areas.json + connected_clients.json (metadata only; zero secrets/hashes)
- manifest.json (format version, counts, truncation flags, SHA-256 digests)
"""

import asyncio
import hashlib
import json
import os
import re
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from fastapi.encoders import jsonable_encoder
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.files import UPLOAD_DIR
from app.models.ask_ledger import AskLedgerEntry
from app.models.assistant_context import Conversation, ConversationTurn, UserContext
from app.models.auth import User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture, CaptureArtifact, CaptureTombstone
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.context import ContextLink, LifeArea, MemoryPolicy, ReviewItem
from app.models.files import Commitment, FileAttachment
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
    UserConstraint,
)
from app.models.open_loops import OpenLoop
from app.models.ownership import AgentAuditEvent, ForgetTombstone
from app.models.planning import WorkBreakdownItem
from app.models.subjects import Subject
from app.services.assistant_context import render_life_markdown

# GB: page size for claims export, not a cap. The archive pages
# through every eligible claim; truncating a life at 5000 memories
# on exit was quantified by FD and is now removed (decision:
# pagination to completeness, fields kept for archive compat).
_CLAIMS_LIMIT = 5000
_PRECOMPRESSED_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".gif",
    ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".mp4", ".mov", ".webm",
    ".pdf", ".zip", ".gz", ".7z",
})
_UNSAFE_FILENAME_CHARS = re.compile(r"[^\w.\- ()]+")


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _safe_filename(raw: str | None, fallback: str) -> str:
    # Strip both POSIX and Windows path separators before cleaning.
    leaf = (raw or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    cleaned = _UNSAFE_FILENAME_CHARS.sub("_", leaf).strip(". ")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:160]


def _render_commitments_markdown(commitments: list[Commitment]) -> str:
    lines = [
        "# COMMITMENTS.md",
        "",
        "Tracked commitments, deadlines, reminder preferences, and user-reported outcomes.",
        "",
    ]
    if not commitments:
        lines.append("_No commitments recorded._")
        return "\n".join(lines) + "\n"

    active = [c for c in commitments if c.status in {"suggested", "planned", "in_progress"}]
    closed = [c for c in commitments if c.status not in {"suggested", "planned", "in_progress"}]

    def append_section(heading: str, rows: list[Commitment]) -> None:
        if not rows:
            return
        lines.append(f"## {heading}")
        lines.append("")
        for item in rows:
            data = item.data or {}
            due = item.due_at.isoformat() if item.due_at else data.get("due_date") or "No deadline"
            check = "x" if item.status == "completed" else " "
            lines.append(f"- [{check}] **{item.title}** (`{item.status}` · due: {due})")
            if item.description:
                excerpt = " ".join(item.description.split())[:240]
                lines.append(f"  > {excerpt}")
        lines.append("")

    append_section("Open", active)
    append_section("Completed & Closed", closed)
    return "\n".join(lines).rstrip() + "\n"


def _render_capture_markdown(capture: Capture, area_names: list[str]) -> str:
    hints = capture.context_hints or {}
    frontmatter = [
        "---",
        f"id: {capture.id}",
        f"kind: {json.dumps(capture.kind)}",
        f"captured_at: {json.dumps(capture.captured_at.isoformat() + 'Z')}",
        f"timezone: {json.dumps(capture.timezone or 'UTC')}",
        f"status: {json.dumps(capture.status)}",
    ]
    if capture.intent:
        frontmatter.append(f"intent: {json.dumps(capture.intent)}")
    if hints.get("source_url"):
        frontmatter.append(f"source_url: {json.dumps(str(hints['source_url']))}")
    if hints.get("source_app"):
        frontmatter.append(f"source_app: {json.dumps(str(hints['source_app']))}")
    if area_names:
        frontmatter.append(f"life_areas: {json.dumps(area_names)}")
    frontmatter.append("---")
    body = (capture.text_content or "").strip() or f"_{capture.kind} capture (see attached files if present)._"
    return "\n".join(frontmatter) + "\n\n" + body + "\n"


def _write_export_zip_sync(
    *,
    zip_path: Path,
    storage_root: Path,
    exported_at: datetime,
    owner_id: str,
    owner_username: str,
    life_md: str,
    commitments_md: str,
    captures_index: list[dict],
    capture_notes: list[tuple[str, str]],
    binary_sources: list[tuple[str, Path]],
    commitments_payload: dict,
    claims_payload: dict,
    conversations_payload: list[dict],
    areas_payload: list[dict],
    grants_payload: list[dict],
    about_payload: list[dict],
    files_payload: list[dict],
    suppressions_payload: list[dict],
    links_payload: list[dict],
    policies_payload: list[dict],
    review_items_payload: list[dict],
    open_loops_payload: list[dict],
    inferred_payload: dict,
    tombstones_payload: list[dict],
    ask_ledger_payload: list[dict],
    egress_ledger_payload: list[dict],
    subjects_payload: list[dict],
    consent_payload: dict,
    truncated: dict[str, object],
) -> None:
    """Write the archive to disk off the async event loop, streaming media files."""
    file_checksums: dict[str, dict[str, object]] = {}
    used_arcnames: set[str] = set()

    def unique_arcname(candidate: str) -> str:
        if candidate not in used_arcnames:
            used_arcnames.add(candidate)
            return candidate
        stem, dot, ext = candidate.rpartition(".")
        prefix = stem if dot else candidate
        suffix = f".{ext}" if dot else ""
        index = 2
        while True:
            alt = f"{prefix}-{index}{suffix}"
            if alt not in used_arcnames:
                used_arcnames.add(alt)
                return alt
            index += 1

    def write_bytes(archive: zipfile.ZipFile, arcname: str, data: bytes) -> None:
        name = unique_arcname(arcname)
        archive.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
        file_checksums[name] = {
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    def write_json(archive: zipfile.ZipFile, arcname: str, payload: object) -> None:
        encoded = json.dumps(jsonable_encoder(payload), indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8")
        write_bytes(archive, arcname, encoded)

    exported_files = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        write_bytes(archive, "LIFE.md", life_md.encode("utf-8"))
        write_bytes(archive, "COMMITMENTS.md", commitments_md.encode("utf-8"))
        write_json(archive, "captures/index.json", captures_index)
        for md_path, md_content in capture_notes:
            write_bytes(archive, md_path, md_content.encode("utf-8"))

        for desired_arcname, source in binary_sources:
            resolved = source.resolve()
            if not (resolved.is_file() and resolved.is_relative_to(storage_root)):
                continue
            arcname = unique_arcname(desired_arcname)
            compress = (
                zipfile.ZIP_STORED
                if resolved.suffix.lower() in _PRECOMPRESSED_EXTENSIONS
                else zipfile.ZIP_DEFLATED
            )
            digest = hashlib.sha256()
            size = 0
            zinfo = zipfile.ZipInfo(arcname)
            zinfo.compress_type = compress
            with resolved.open("rb") as src, archive.open(zinfo, "w") as dst:
                while chunk := src.read(65536):
                    digest.update(chunk)
                    size += len(chunk)
                    dst.write(chunk)
            file_checksums[arcname] = {"bytes": size, "sha256": digest.hexdigest()}
            exported_files += 1

        write_json(archive, "commitments.json", commitments_payload)
        write_json(archive, "memories.json", claims_payload)
        write_json(archive, "conversations.json", conversations_payload)
        write_json(archive, "life_areas.json", areas_payload)
        write_json(archive, "connected_clients.json", grants_payload)
        write_json(archive, "about_me.json", about_payload)
        write_json(archive, "files.json", files_payload)
        write_json(archive, "suppressions.json", suppressions_payload)
        write_json(archive, "context_links.json", links_payload)
        write_json(archive, "memory_policies.json", policies_payload)
        write_json(archive, "review_items.json", review_items_payload)
        write_json(archive, "open_loops.json", open_loops_payload)
        write_json(archive, "inferred_structures.json", inferred_payload)
        write_json(archive, "forget_tombstones.json", tombstones_payload)
        write_json(archive, "ask_ledger.json", ask_ledger_payload)
        write_json(archive, "egress_ledger.json", egress_ledger_payload)
        write_json(archive, "subjects.json", subjects_payload)
        write_json(archive, "consent_state.json", consent_payload)

        manifest = {
            "format": "lifelog-account-export-v1",
            "exported_at": exported_at.isoformat() + "Z",
            "owner": {"id": owner_id, "username": owner_username},
            "counts": {
                "captures": len(captures_index),
                "binary_files": exported_files,
                "commitments": len(commitments_payload["commitments"]),
                "claims": len(claims_payload["claims"]),
                "conversations": len(conversations_payload),
                "life_areas": len(areas_payload),
                "connected_clients": len(grants_payload),
                "about_me": len(about_payload),
                "suppressions": len(suppressions_payload),
                "context_links": len(links_payload),
                "memory_policies": len(policies_payload),
                "pending_review_items": len(review_items_payload),
                "open_loops": len(open_loops_payload),
                "inferred_structures": len(inferred_payload["structures"]),
                "structure_evidence": len(inferred_payload["evidence"]),
                "memberships": len(inferred_payload["memberships"]),
                "user_constraints": len(inferred_payload["constraints"]),
                "forget_tombstones": len(tombstones_payload),
                "ask_ledger_entries": len(ask_ledger_payload),
                "egress_ledger_entries": len(egress_ledger_payload),
                "subjects": len(subjects_payload),
                "consent_decisions": len(
                    consent_payload["model_lanes"]["decisions"]),
                "sensitive_consent_on": sum(
                    1 for v in consent_payload["sensitive_consent"]
                    .values() if v),
                "owner_aliases": len(consent_payload["owner_aliases"]),
                "capture_tombstones": len(
                    consent_payload["capture_tombstones"]),
            },
            # Restore contract: POST /account/import rebuilds the record into a
            # fresh account with remapped ids. Grants/secrets are never in the
            # archive and are never restored; connected apps must re-grant.
            "restore": {
                "endpoint": "POST /api/v1/account/import",
                "grants_restored": False,
                "secrets_restored": False,
                "reminders_recreated_for_open_commitments": True,
            },
            "truncated": truncated,
            "files": file_checksums,
        }
        archive.writestr(
            "manifest.json",
            json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False).encode("utf-8"),
            compress_type=zipfile.ZIP_DEFLATED,
        )


def sweep_stale_export_temp_files(max_age_seconds: float = 3600) -> int:
    """Delete stranded export temp files (crash between build and stream).

    R06: a readable whole-life ZIP stranded in the temp dir by a crash
    is residue. Temp files are mkstemp (0600) and normally deleted by
    the response background task; anything with our prefix older than
    an hour is by definition stranded. Best-effort, never raises.
    """
    import time

    removed = 0
    cutoff = time.time() - max_age_seconds
    try:
        candidates = list(Path(tempfile.gettempdir()).glob("lifelog-export-*"))
    except OSError:
        return 0
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


async def build_account_export_file(session: AsyncSession, user: User) -> Path:
    """Assemble a verified portable ZIP export on disk and return its temp file path.

    Caller is responsible for deleting the returned temporary file after streaming it.
    """
    sweep_stale_export_temp_files()
    exported_at = _utcnow()

    areas = list(
        (
            await session.execute(
                select(LifeArea).where(LifeArea.user_id == user.id).order_by(LifeArea.name)
            )
        ).scalars()
    )
    area_by_id = {area.id: area.name for area in areas}

    captures = list(
        (
            await session.execute(
                select(Capture)
                .where(Capture.user_id == user.id)
                .order_by(col(Capture.captured_at).desc())
            )
        ).scalars()
    )

    # Use SQL JOINs on owner instead of `.in_(capture_ids)` to avoid bind-parameter ceilings.
    area_links_by_capture: dict[str, list[str]] = {}
    link_rows = list(
        (
            await session.execute(
                select(ContextLink)
                .join(Capture, Capture.id == ContextLink.target_id)
                .where(
                    ContextLink.target_type == "capture",
                    Capture.user_id == user.id,
                )
            )
        ).scalars()
    )
    for link in link_rows:
        name = area_by_id.get(link.life_area_id)
        if name:
            area_links_by_capture.setdefault(str(link.target_id), []).append(name)

    # Export ALL owner-controlled files: both capture-linked artifacts AND standalone /files uploads.
    artifact_rows = list(
        (
            await session.execute(
                select(CaptureArtifact, FileAttachment)
                .join(FileAttachment, FileAttachment.id == CaptureArtifact.file_id)
                .join(Capture, Capture.id == CaptureArtifact.capture_id)
                .where(
                    Capture.user_id == user.id,
                    (FileAttachment.owner_user_id == user.id) | (FileAttachment.owner_user_id.is_(None)),
                )
                .order_by(CaptureArtifact.capture_id, CaptureArtifact.sequence)
            )
        ).all()
    )
    capture_attachments = [attachment for _artifact, attachment in artifact_rows]
    artifacts_by_file: dict[str, list[dict]] = {}
    for artifact, attachment in artifact_rows:
        artifacts_by_file.setdefault(str(attachment.id), []).append(
            {
                "capture_id": str(artifact.capture_id),
                "role": artifact.role,
                "sequence": artifact.sequence,
            }
        )
    owned_attachments = list(
        (
            await session.execute(
                select(FileAttachment)
                .where(FileAttachment.owner_user_id == user.id)
                .order_by(col(FileAttachment.created_at).desc())
            )
        ).scalars()
    )
    binary_sources: list[tuple[str, Path]] = []
    files_payload: list[dict] = []
    seen_file_ids: set[str] = set()
    for attachment in [*capture_attachments, *owned_attachments]:
        fid = str(attachment.id)
        if fid in seen_file_ids or not attachment.stored_path:
            continue
        seen_file_ids.add(fid)
        safe_name = _safe_filename(attachment.filename, f"file-{fid[:8]}")
        # Full id in the name: archive path is a stable restore key, no collisions.
        arcname = f"captures/files/{fid}-{safe_name}"
        binary_sources.append((arcname, UPLOAD_DIR / attachment.stored_path))
        files_payload.append(
            {
                "id": fid,
                "archive_path": arcname,
                "filename": attachment.filename,
                "mime_type": attachment.mime_type,
                "size_bytes": attachment.size_bytes,
                "content_hash": attachment.content_hash,
                "category": attachment.category,
                "tags": attachment.tags or [],
                "description": attachment.description,
                "captures": artifacts_by_file.get(fid, []),
            }
        )

    commitments = list(
        (
            await session.execute(
                select(Commitment)
                .where(Commitment.owner_user_id == user.id)
                .order_by(col(Commitment.created_at).desc())
            )
        ).scalars()
    )
    open_loop_rows = list(
        (
            await session.execute(
                select(OpenLoop)
                .where(OpenLoop.owner_user_id == user.id)
                .order_by(col(OpenLoop.created_at))
            )
        ).scalars()
    )
    open_loops_payload = [
        {
            "id": str(loop.id),
            "kind": loop.kind,
            "state": loop.state,
            "origin": loop.origin,
            "dedupe_key": loop.dedupe_key,
            "counterparty_key": loop.counterparty_key,
            "counterparty_label": loop.counterparty_label,
            "title": loop.title,
            "evidence": loop.evidence,
            "topic_tokens": loop.topic_tokens,
            "confidence": loop.confidence,
            "opened_at": loop.opened_at.isoformat(),
            "due_at": loop.due_at.isoformat() if loop.due_at else None,
            "cadence_baseline_hours": loop.cadence_baseline_hours,
            "why_now": loop.why_now,
            "closure_state": loop.closure_state,
            "closure_evidence": loop.closure_evidence,
            "closed_at": loop.closed_at.isoformat() if loop.closed_at else None,
            "resolution_label": loop.resolution_label,
            "snoozed_until": loop.snoozed_until.isoformat() if loop.snoozed_until else None,
            "snooze_count": loop.snooze_count,
            "surface_history": loop.surface_history,
            "draft_text": loop.draft_text,
            "draft_staged_at": loop.draft_staged_at.isoformat() if loop.draft_staged_at else None,
            "draft_state": loop.draft_state,
            "data": loop.data,
            "subject_id": str(loop.subject_id) if loop.subject_id else None,
            "subject_kind": loop.subject_kind,
            "created_at": loop.created_at.isoformat(),
            "updated_at": loop.updated_at.isoformat(),
        }
        for loop in open_loop_rows
    ]
    breakdown_rows = list(
        (
            await session.execute(
                select(WorkBreakdownItem)
                .where(WorkBreakdownItem.owner_user_id == user.id)
                .order_by(WorkBreakdownItem.commitment_id, WorkBreakdownItem.position)
            )
        ).scalars()
    )

    # GB pagination decision: page through ALL eligible claims
    # (newest first, id tiebreak for a stable page boundary).
    # FD quantified the old 5000 cap's loss; exit must not drop the
    # oldest memories. truncated/dropped stay in the archive shape
    # (now always False/0) so older importers keep parsing.
    claims: list[MemoryClaim] = []
    offset = 0
    while True:
        page = list(
            (
                await session.execute(
                    select(MemoryClaim)
                    .where(
                        MemoryClaim.owner_user_id == user.id,
                        MemoryClaim.invalidated_at.is_(None),
                        # Unratified structure is not exported as
                        # fact (§2); ratified structure claims
                        # export with the record.
                        ~(
                            (MemoryClaim.extractor == "inference")
                            & (MemoryClaim.reconciliation_status
                               != "accepted")
                        ),
                    )
                    .order_by(col(MemoryClaim.learned_at).desc(),
                              col(MemoryClaim.id))
                    .offset(offset)
                    .limit(_CLAIMS_LIMIT)
                )
            ).scalars()
        )
        claims.extend(page)
        if len(page) < _CLAIMS_LIMIT:
            break
        offset += _CLAIMS_LIMIT
    claims_truncated = False
    claims_total = len(claims)
    claims_dropped = 0

    conversations = list(
        (
            await session.execute(
                select(Conversation)
                .where(Conversation.owner_user_id == user.id)
                .order_by(col(Conversation.updated_at).desc())
            )
        ).scalars()
    )
    turns = list(
        (
            await session.execute(
                select(ConversationTurn)
                .join(Conversation, Conversation.id == ConversationTurn.conversation_id)
                .where(
                    Conversation.owner_user_id == user.id,
                    ConversationTurn.retracted_at.is_(None),
                )
                .order_by(ConversationTurn.conversation_id, ConversationTurn.created_at)
            )
        ).scalars()
    )
    turns_by_conv: dict[str, list[dict]] = {}
    for turn in turns:
        turns_by_conv.setdefault(str(turn.conversation_id), []).append(
            {
                "id": str(turn.id),
                "role": turn.role,
                "content": turn.content,
                "status": turn.status,
                "request_id": turn.request_id,
                "result": turn.result or {},
                "created_at": turn.created_at.isoformat(),
            }
        )

    grants = list(
        (
            await session.execute(
                select(ClientAccessGrant)
                .where(ClientAccessGrant.owner_user_id == user.id)
                .order_by(col(ClientAccessGrant.created_at).desc())
            )
        ).scalars()
    )

    about_rows = list(
        (
            await session.execute(
                select(UserContext)
                .where(UserContext.owner_user_id == user.id)
                .order_by(UserContext.kind, UserContext.key, UserContext.revision)
            )
        ).scalars()
    )
    about_payload = [
        {
            "id": str(row.id),
            "kind": row.kind,
            "key": row.key,
            "content": row.content,
            "revision": row.revision,
            "is_current": row.is_current,
            "visibility": row.visibility,
            "area_id": str(row.area_id) if row.area_id else None,
            "source_capture_id": str(row.source_capture_id),
            "observed_at": row.observed_at.isoformat(),
            "withdrawn_at": row.withdrawn_at.isoformat() if row.withdrawn_at else None,
        }
        for row in about_rows
    ]

    suppression_rows = list(
        (
            await session.execute(
                select(SuppressedTopic)
                .where(SuppressedTopic.owner_user_id == user.id)
                .order_by(SuppressedTopic.created_at)
            )
        ).scalars()
    )
    suppressions_payload = [
        {
            "id": str(row.id),
            "pattern": row.pattern,
            "reason": row.reason,
            "created_at": row.created_at.isoformat(),
        }
        for row in suppression_rows
    ]

    link_rows = list(
        (
            await session.execute(
                select(ContextLink)
                .join(LifeArea, LifeArea.id == ContextLink.life_area_id)
                .where(LifeArea.user_id == user.id)
            )
        ).scalars()
    )
    links_payload = [
        {
            "life_area_id": str(link.life_area_id),
            "target_type": link.target_type,
            "target_id": str(link.target_id),
            "role": link.role,
        }
        for link in link_rows
    ]
    policy_rows = list(
        (
            await session.execute(
                select(MemoryPolicy).where(MemoryPolicy.user_id == user.id)
            )
        ).scalars()
    )
    policies_payload = [
        {
            "target_type": policy.target_type,
            "target_id": str(policy.target_id),
            "visibility": policy.visibility,
            "allowed_area_ids": list(policy.allowed_area_ids or []),
            "sensitivity": policy.sensitivity,
            "reason": policy.reason,
        }
        for policy in policy_rows
    ]

    # Pending decisions, plus decided attribution piles (DS/DH): a
    # dismissed/decided pile's do-not-reask state has no other carrier,
    # so dropping it would re-ask a question the owner already answered.
    review_rows = list(
        (
            await session.execute(
                select(ReviewItem)
                .where(
                    ReviewItem.user_id == user.id,
                    (ReviewItem.status == "pending")
                    | (ReviewItem.kind == "attribution_correction"),
                )
                .order_by(ReviewItem.created_at)
            )
        ).scalars()
    )
    review_items_payload = [
        {
            "id": str(row.id),
            "kind": row.kind,
            "source_type": row.source_type,
            "source_id": str(row.source_id),
            "capture_id": str(row.capture_id) if row.capture_id else None,
            "life_area_id": str(row.life_area_id) if row.life_area_id else None,
            "title": row.title,
            "summary": row.summary,
            "payload": row.payload or {},
            "choices": row.choices or [],
            "consequential": row.consequential,
            "confidence": row.confidence,
            "priority": row.priority,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "status": row.status,
            "created_at": row.created_at.isoformat(),
        }
        for row in review_rows
    ]

    structure_rows = list((await session.execute(
        select(InferredStructure)
        .where(InferredStructure.owner_user_id == user.id)
        .order_by(col(InferredStructure.created_at))
    )).scalars())
    structure_ids = [row.id for row in structure_rows]
    evidence_rows = list((await session.execute(
        select(StructureEvidence)
        .where(col(StructureEvidence.structure_id).in_(structure_ids))
        .order_by(col(StructureEvidence.occurred_at))
    )).scalars()) if structure_ids else []
    membership_rows = list((await session.execute(
        select(MembershipAssignment)
        .where(MembershipAssignment.owner_user_id == user.id)
        .order_by(col(MembershipAssignment.start_time))
    )).scalars())
    constraint_rows = list((await session.execute(
        select(UserConstraint)
        .where(UserConstraint.owner_user_id == user.id)
        .order_by(col(UserConstraint.created_at))
    )).scalars())
    inferred_payload = {
        "structures": [
            {
                "id": str(row.id), "kind": row.kind, "label": row.label,
                "label_source": row.label_source, "state": row.state,
                "existence_confidence": row.existence_confidence,
                "label_confidence": row.label_confidence,
                "confidence_components": row.confidence_components,
                "pattern": row.pattern,
                "entity_id": str(row.entity_id) if row.entity_id else None,
                "life_area_id": str(row.life_area_id) if row.life_area_id else None,
                "claim_id": str(row.claim_id) if row.claim_id else None,
                "valid_from": row.valid_from.isoformat() if row.valid_from else None,
                "valid_until": row.valid_until.isoformat() if row.valid_until else None,
                "last_evidence_at": row.last_evidence_at.isoformat() if row.last_evidence_at else None,
                "evidence_day_count": row.evidence_day_count,
                "source_kinds": row.source_kinds,
                "derivation_key": row.derivation_key,
                "detector": row.detector,
                "detector_version": row.detector_version,
                "superseded_by": str(row.superseded_by) if row.superseded_by else None,
                "created_at": row.created_at.isoformat(),
                "updated_at": row.updated_at.isoformat(),
            } for row in structure_rows
        ],
        "evidence": [
            {
                "id": str(row.id), "structure_id": str(row.structure_id),
                "target_type": row.target_type, "target_id": str(row.target_id),
                "role": row.role, "signal_group": row.signal_group,
                "weight": row.weight, "detail": row.detail,
                "occurred_at": row.occurred_at.isoformat(),
                "created_at": row.created_at.isoformat(),
            } for row in evidence_rows
        ],
        "memberships": [
            {
                "id": str(row.id), "structure_id": str(row.structure_id),
                "target_type": row.target_type, "target_id": str(row.target_id),
                "start_time": row.start_time.isoformat(),
                "end_time": row.end_time.isoformat(),
                "p": row.p, "band": row.band, "origin": row.origin,
                "method": row.method, "method_version": row.method_version,
                "components": row.components,
                "derivation_key": row.derivation_key,
                "created_at": row.created_at.isoformat(),
                "updated_at": row.updated_at.isoformat(),
            } for row in membership_rows
        ],
        "constraints": [
            {
                "id": str(row.id), "constraint_type": row.constraint_type,
                "structure_id": str(row.structure_id) if row.structure_id else None,
                "target_type": row.target_type,
                "target_id": str(row.target_id) if row.target_id else None,
                "payload": row.payload, "fingerprint": row.fingerprint,
                "source_review_item_id": (
                    str(row.source_review_item_id) if row.source_review_item_id else None),
                "active": row.active,
                "created_at": row.created_at.isoformat(),
            } for row in constraint_rows
        ],
    }
    tombstone_rows = list((await session.execute(
        select(ForgetTombstone)
        .where(ForgetTombstone.owner_user_id == user.id)
        .order_by(col(ForgetTombstone.created_at))
    )).scalars())
    tombstones_payload = [
        {"kind": row.kind, "key_hash": row.key_hash,
         "created_at": row.created_at.isoformat()}
        for row in tombstone_rows
    ]
    # Ask ledger (H): content-free ids/classes/verdicts only. Restoring it
    # keeps the decaying ask budget and reject/defer history honest after
    # exit; without it a restore would reset the nagging budget to zero.
    ask_rows = list((await session.execute(
        select(AskLedgerEntry)
        .where(AskLedgerEntry.owner_user_id == user.id)
        .order_by(col(AskLedgerEntry.surfaced_at))
    )).scalars())
    ask_ledger_payload = [
        {
            "id": str(row.id), "ask_class": row.ask_class,
            "subject_type": row.subject_type,
            "subject_id": str(row.subject_id), "surface": row.surface,
            "batch_id": str(row.batch_id) if row.batch_id else None,
            "budget_phase": row.budget_phase,
            "value_score": row.value_score,
            "surfaced_at": row.surfaced_at.isoformat(),
            "verdict": row.verdict,
            "verdict_at": row.verdict_at.isoformat() if row.verdict_at else None,
            "deliberation_ms": row.deliberation_ms,
            "surface_privacy_tier": row.surface_privacy_tier,
            "snapshot": row.snapshot or {},
            "created_at": row.created_at.isoformat(),
        }
        for row in ask_rows
    ]

    # EG egress ledger: the owner-visible audit of what left the
    # machine (and what was withheld/queued). Content-free by
    # construction; detail is re-whitelisted here so a legacy row
    # carrying an extra key cannot smuggle content into the archive.
    # Without this, export->destroy->restore erased the ledger --
    # exit must not be a way to lose the egress record.
    from app.services.egress_ledger import (
        EGRESS_LEDGER_ACTIONS,
        safe_egress_detail,
    )

    egress_rows = list((await session.execute(
        select(AgentAuditEvent)
        .where(
            AgentAuditEvent.owner_user_id == user.id,
            col(AgentAuditEvent.action).in_(list(EGRESS_LEDGER_ACTIONS)),
        )
        .order_by(col(AgentAuditEvent.created_at))
    )).scalars())
    egress_ledger_payload = [
        {
            "action": row.action,
            "target_type": row.target_type,
            "target_id": row.target_id,
            "detail": safe_egress_detail(row.detail, action=row.action),
            "created_at": row.created_at.isoformat(),
        }
        for row in egress_rows
    ]

    life_md = await render_life_markdown(session, user.id)
    commitments_md = _render_commitments_markdown(commitments)

    captures_index = [
        {
            "id": str(cap.id),
            "kind": cap.kind,
            "captured_at": cap.captured_at.isoformat(),
            "timezone": cap.timezone,
            "status": cap.status,
            "intent": cap.intent,
            "text_content": cap.text_content,
            "context_hints": cap.context_hints,
            "privacy": cap.privacy,
            "classification": cap.classification,
            "actor_kind": cap.actor_kind,
            "actor_label": cap.actor_label,
            "subject_kind": cap.subject_kind,
            "subject_label": cap.subject_label,
            "subject_id": str(cap.subject_id) if cap.subject_id else None,
            "attribution_confidence": cap.attribution_confidence,
            "attribution_source": cap.attribution_source,
            "created_at": cap.created_at.isoformat(),
            "life_areas": area_links_by_capture.get(str(cap.id), []),
        }
        for cap in captures
    ]
    capture_notes = [
        (
            f"captures/notes/{cap.captured_at.date().isoformat()}-{str(cap.id)[:8]}.md",
            _render_capture_markdown(cap, area_links_by_capture.get(str(cap.id), [])),
        )
        for cap in captures
    ]
    commitments_payload = {
        "commitments": [
            {
                "id": str(c.id),
                "subject_id": str(c.subject_id) if c.subject_id else None,
                "title": c.title,
                "description": c.description,
                "status": c.status,
                "due_at": c.due_at.isoformat() if c.due_at else None,
                "not_before": c.not_before.isoformat() if c.not_before else None,
                "completed_at": c.completed_at.isoformat() if c.completed_at else None,
                "data": c.data,
                "confidence": c.confidence,
                "mapping_key": c.mapping_key,
                "source_file_id": str(c.source_file_id) if c.source_file_id else None,
                "created_at": c.created_at.isoformat(),
                "updated_at": c.updated_at.isoformat(),
            }
            for c in commitments
        ],
        "steps": [
            {
                "id": str(s.id),
                "commitment_id": str(s.commitment_id),
                "parent_id": str(s.parent_id) if s.parent_id else None,
                "title": s.title,
                "status": s.status,
                "position": s.position,
                "estimated_minutes": s.estimated_minutes,
                "origin": s.origin,
            }
            for s in breakdown_rows
        ],
    }
    claims_payload = {
        "note": "Derived interpretations kept separate from raw originals in captures/.",
        "truncated": claims_truncated,
        "claims_total": claims_total,
        "claims_dropped": claims_dropped,
        "claims": [
            {
                "id": str(claim.id),
                "kind": claim.kind,
                "predicate": claim.predicate,
                "value": claim.value,
                "polarity": claim.polarity,
                "modality": claim.modality,
                "status": claim.reconciliation_status,
                "authority_class": claim.authority_class,
                "valid_from": claim.valid_from.isoformat() if claim.valid_from else None,
                "valid_until": claim.valid_until.isoformat() if claim.valid_until else None,
                "time_precision": claim.time_precision,
                "extraction_confidence": claim.extraction_confidence,
                "interpretation_confidence": claim.interpretation_confidence,
                "evidence_authority": claim.evidence_authority,
                "conclusion_confidence": claim.conclusion_confidence,
                "quality_score": claim.quality_score,
                "extractor": claim.extractor,
                "extraction_version": claim.extraction_version,
                "ontology_version": claim.ontology_version,
                "derivation_key": claim.derivation_key,
                "canonical_target_type": claim.canonical_target_type,
                "canonical_target_id": (
                    str(claim.canonical_target_id) if claim.canonical_target_id else None
                ),
                "learned_at": claim.learned_at.isoformat(),
                "subject_id": str(claim.subject_id) if claim.subject_id else None,
                "subject_kind": claim.subject_kind,
                "data": claim.data,
            }
            for claim in claims
        ],
    }
    conversations_payload = [
        {
            "id": str(conv.id),
            "timezone": conv.timezone,
            "memory_mode": conv.memory_mode,
            "area_id": str(conv.area_id) if conv.area_id else None,
            "created_at": conv.created_at.isoformat(),
            "updated_at": conv.updated_at.isoformat(),
            "turns": turns_by_conv.get(str(conv.id), []),
        }
        for conv in conversations
    ]
    areas_payload = [
        {
            "id": str(area.id),
            "slug": area.slug,
            "name": area.name,
            "description": area.description,
            "icon": area.icon,
            "color": area.color,
            "definition": area.definition or {},
            "is_active": area.is_active,
        }
        for area in areas
    ]
    grants_payload = [
        {
            "id": str(grant.id),
            "name": grant.name,
            "client_type": grant.client_type,
            "token_prefix": grant.token_prefix,
            "scope_all_areas": grant.scope_all_areas,
            "area_ids": grant.area_ids,
            "capabilities": grant.capabilities,
            # Grant algebra metadata (never token material); grants are
            # not restored -- connected apps must re-grant after restore.
            "stream_types": list(grant.stream_types or []),
            "window_start": grant.window_start.isoformat() if grant.window_start else None,
            "window_end": grant.window_end.isoformat() if grant.window_end else None,
            "purpose": grant.purpose,
            "mode": grant.mode,
            "tier": grant.tier,
            "max_response_chars": grant.max_response_chars,
            "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
            "is_active": grant.is_active,
            "use_count": grant.use_count,
            "created_at": grant.created_at.isoformat(),
        }
        for grant in grants
    ]

    subject_rows = list((await session.execute(
        select(Subject).where(Subject.owner_user_id == user.id)
        .order_by(col(Subject.created_at))
    )).scalars())
    subjects_payload = [
        {
            "id": str(row.id), "slug": row.slug,
            "display_name": row.display_name, "kind": row.kind,
            "consent_status": row.consent_status,
            "consent_basis": row.consent_basis,
            "consent_note": row.consent_note,
            "consent_recorded_at": (
                row.consent_recorded_at.isoformat()
                if row.consent_recorded_at else None),
            "ended_at": row.ended_at.isoformat() if row.ended_at else None,
            "end_reason": row.end_reason,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
        }
        for row in subject_rows
    ]

    # DS consent state: the decisions that authorize (or refuse) egress
    # and attribution. DI decisions replay in seq order on restore so
    # revoke-then-re-ratify and per-lane switches land exactly; DL
    # consent is the full per-category map (explicit offs included, so
    # a revoked category cannot resurrect); DH aliases are the learned
    # owner names; capture tombstones keep erased offline captures
    # erased. All content-free apart from the aliases themselves.
    from app.services.amendments import sensitive_consent
    from app.services.model_lanes import (
        LANES,
        RATIFICATION_ACTION,
        SWITCH_ACTION,
        resolve_lanes,
    )

    decision_rows = list((await session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == user.id,
            col(AgentAuditEvent.action).in_(
                [RATIFICATION_ACTION, SWITCH_ACTION]),
        ))).scalars())
    decision_rows.sort(key=lambda r: (
        int((r.detail or {}).get("seq") or 0), r.created_at))
    decisions_payload = []
    for row in decision_rows:
        detail = row.detail or {}
        entry: dict = {
            "action": row.action,
            "seq": int(detail.get("seq") or 0),
            "created_at": row.created_at.isoformat(),
        }
        if row.action == RATIFICATION_ACTION:
            entry["ratified"] = bool(detail.get("ratified"))
            # DQ consent scope (integration-25): a ratification
            # covers exactly the lanes named when the owner
            # decided. Carry that scope, or restore would widen an
            # old five-lane ratification to today's bundle
            # (memory_synthesis consented by nobody). Legacy rows
            # without a lane list cover the original five.
            named = detail.get("lanes")
            entry["lanes"] = (
                [lane for lane in LANES if lane in named]
                if isinstance(named, list) and named
                else [lane for lane in LANES
                      if lane != "memory_synthesis"])
        else:
            entry["lane"] = detail.get("lane")
            entry["enabled"] = bool(detail.get("enabled"))
        decisions_payload.append(entry)
    lanes_now = await resolve_lanes(session, user.id)
    # GB: FJ scoped alias records ({label, scope, ...}) replaced
    # plain strings; the old isinstance(str) filter silently dropped
    # every alias from the archive (DS round-trip red at int35 tip).
    # Export labels via the records loader (legacy strings included);
    # scope provenance does not ride the archive -- restored aliases
    # land legacy-scoped and stay removable.
    from app.services.shared_device import load_owner_alias_records

    owner_aliases = [
        record["label"]
        for record in await load_owner_alias_records(session, user.id)
    ]
    capture_tombstone_rows = list((await session.execute(
        select(CaptureTombstone)
        .where(CaptureTombstone.user_id == user.id)
        .order_by(col(CaptureTombstone.created_at))
    )).scalars())
    consent_payload = {
        "model_lanes": {
            "ratified": lanes_now["ratified"],
            "ratified_lanes": list(lanes_now["ratified_lanes"]),
            "switches": {
                lane: state["switch"]
                for lane, state in lanes_now["lanes"].items()
                if state["switch"] is not None
            },
            "decisions": decisions_payload,
        },
        "sensitive_consent": await sensitive_consent(session, user.id),
        "owner_aliases": owner_aliases,
        "capture_tombstones": [
            {"key_hash": row.key_hash,
             "created_at": row.created_at.isoformat()}
            for row in capture_tombstone_rows
        ],
    }

    fd, tmp_name = tempfile.mkstemp(prefix="lifelog-export-", suffix=".zip")
    os.close(fd)
    zip_path = Path(tmp_name)
    try:
        await asyncio.to_thread(
            _write_export_zip_sync,
            zip_path=zip_path,
            storage_root=UPLOAD_DIR.resolve(),
            exported_at=exported_at,
            owner_id=str(user.id),
            owner_username=user.username,
            life_md=life_md,
            commitments_md=commitments_md,
            captures_index=captures_index,
            capture_notes=capture_notes,
            binary_sources=binary_sources,
            commitments_payload=commitments_payload,
            claims_payload=claims_payload,
            conversations_payload=conversations_payload,
            areas_payload=areas_payload,
            grants_payload=grants_payload,
            about_payload=about_payload,
            files_payload=files_payload,
            suppressions_payload=suppressions_payload,
            links_payload=links_payload,
            policies_payload=policies_payload,
            review_items_payload=review_items_payload,
            open_loops_payload=open_loops_payload,
            inferred_payload=inferred_payload,
            tombstones_payload=tombstones_payload,
            ask_ledger_payload=ask_ledger_payload,
            egress_ledger_payload=egress_ledger_payload,
            subjects_payload=subjects_payload,
            consent_payload=consent_payload,
            truncated={"claims": claims_truncated, "claims_total": claims_total,
                       "claims_dropped": claims_dropped},
        )
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    return zip_path


async def build_account_export_zip(session: AsyncSession, user: User) -> bytes:
    """Convenience helper returning the archive bytes (for callers/tests expecting bytes)."""
    path = await build_account_export_file(session, user)
    try:
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)
