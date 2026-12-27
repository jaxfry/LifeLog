"""Restore a portable account export ZIP into a fresh account (anti-lock-in).

The inverse of ``account_export``: commitments, memories (claims), captures
with their original files, life areas, About Me declarations and conversations
are rebuilt under the importing owner with freshly remapped ids (exported ids
are never reused, so an archive cannot claim another account's rows).

Never restored, by design: connected-app grants, tokens, passwords or any
secret (none are in the archive) — connected apps must be re-granted.
Consent state (DS) restores deterministically to the archive's state --
DI ratification/switches, DL sensitive consent, DH owner aliases -- so a
revoked consent cannot resurrect from whatever the target account had
toggled before the restore; a legacy archive without consent_state.json
resets consent to off rather than leaving the target's standing.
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
import re
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.files import UPLOAD_DIR
from app.models.ask_ledger import (
    ASK_CLASSES,
    ASK_SURFACES,
    ASK_VERDICTS,
    BUDGET_PHASES,
    AskLedgerEntry,
)
from app.models.assistant_context import Conversation, ConversationTurn, UserContext
from app.models.auth import Device, User
from app.models.brief import SuppressedTopic
from app.models.captures import Capture, CaptureArtifact, CaptureTombstone
from app.models.claims import MemoryClaim
from app.models.client_grants import ClientAccessGrant
from app.models.config import SystemConfig
from app.models.context import ContextLink, LifeArea, MemoryPolicy, ReviewItem
from app.models.files import Commitment, FileAttachment
from app.models.inference import (
    InferredStructure,
    MembershipAssignment,
    StructureEvidence,
    UserConstraint,
)
from app.models.ingest import Event
from app.models.kernel import Entity
from app.models.open_loops import OpenLoop
from app.models.ownership import AgentAuditEvent, ForgetTombstone
from app.models.planning import WorkBreakdownItem
from app.models.subjects import Subject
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
_LOOP_KINDS = {"waiting_on_them", "owe_reply", "owe_deliverable",
               "owed_to_me", "confirmed_watch", "inferred_gap"}
_LOOP_STATES = {"proposed", "ratified", "snoozed", "closed", "dropped", "suppressed"}
_LOOP_ORIGINS = {"deterministic", "extraction", "structured", "user"}
_SUBJECT_KINDS = {"self", "household", "proxy", "client"}
_CONSENT_STATUSES = {"pending", "granted", "revoked", "ended"}
_CONSENT_BASES = {"self", "subject_direct", "guardian", "legal_proxy", "contract"}
_SUBJECT_KIND_VALUES = {"self", "other", "unknown"}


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
    total_read = 0
    for info in infos:
        name = info.filename
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or "\x00" in name:
            raise ImportRejected(f"Unsafe archive entry: {name!r}")
        if info.is_dir():
            continue
        # Symlinks/devices/fifos are never legitimate export entries; the
        # restore writes only content-addressed regular files.
        mode_type = (info.external_attr >> 16) & 0o170000
        if mode_type not in (0, 0o100000):
            raise ImportRejected(f"Unsafe archive entry type: {name!r}")
        if name in payloads:
            raise ImportRejected(f"Duplicate archive entry: {name!r}")
        # Stream with an actual-bytes cap: header file_size can lie, and a
        # decompression bomb must not materialize in memory first.
        chunks: list[bytes] = []
        with archive.open(info) as handle:
            while chunk := handle.read(1024 * 1024):
                total_read += len(chunk)
                if total_read > MAX_UNCOMPRESSED_BYTES:
                    raise ImportRejected(
                        "Archive uncompressed size exceeds the 1 GiB restore limit")
                chunks.append(chunk)
        payloads[name] = b"".join(chunks)
    manifest_raw = payloads.get("manifest.json")
    if manifest_raw is None:
        raise ImportRejected("Archive has no manifest.json; not a LifeLog export")
    try:
        manifest = json.loads(manifest_raw)
    except json.JSONDecodeError as exc:
        raise ImportRejected("manifest.json is not valid JSON") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != "lifelog-account-export-v1":
        raise ImportRejected("Unsupported export format")
    manifest_files = manifest.get("files")
    if not isinstance(manifest_files, dict):
        raise ImportRejected("manifest.json has no file checksum table")
    # Every payload must be listed (and vice versa): an unlisted payload
    # would bypass checksum verification entirely.
    listed = set(manifest_files)
    present = set(payloads) - {"manifest.json"}
    if listed != present:
        raise ImportRejected(
            "Archive contents do not match the manifest "
            f"(unlisted: {sorted(present - listed)}, missing: {sorted(listed - present)})")
    for name, meta in manifest_files.items():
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


_REF_LIST_KEYS = {"capture_ids", "excluded_capture_ids", "depends_on_commitment_ids"}
_REF_KEYS = {"capture_id", "commitment_id", "possible_duplicate_of", "evidence_span_id"}


def _scrub_foreign_refs(data: dict, id_map: dict[str, str]) -> dict:
    """Drop id references that were not remapped from this archive.

    A crafted (or another account's) export must not plant references to
    rows outside the restore — e.g. a commitment whose capture_ids point
    at a private capture id would leak that id as its brief source_ref.
    """
    restored = set(id_map.values())
    cleaned = dict(data)
    for key in _REF_LIST_KEYS:
        if isinstance(cleaned.get(key), list):
            cleaned[key] = [v for v in cleaned[key] if str(v) in restored]
    for key in _REF_KEYS:
        value = cleaned.get(key)
        if value is not None and str(value) not in restored:
            cleaned.pop(key, None)
    return cleaned


async def _assert_fresh(session: AsyncSession, user: User) -> None:
    # Credentials that can still authenticate count as content: a
    # grant-only (or paired-device-only) account is not fresh, because
    # that pre-existing token would immediately read the restored life
    # even though restore is documented as not restoring connected
    # apps. Revoked/expired grants and inactive devices are inert
    # history and do not block.
    now = datetime.now(UTC).replace(tzinfo=None)
    live_grant = (await session.execute(
        select(ClientAccessGrant.id).where(
            ClientAccessGrant.owner_user_id == user.id,
            ClientAccessGrant.is_active == True,
            ClientAccessGrant.revoked_at.is_(None),
            (ClientAccessGrant.expires_at.is_(None))
            | (ClientAccessGrant.expires_at > now),
        ).limit(1)
    )).scalars().first()
    if live_grant is not None:
        raise ImportConflict(
            "Restore requires a fresh account: this account already has "
            "client_access_grants that can still authenticate and would "
            "read the restored data. Revoke connected-app grants first, "
            "or restore into a new account."
        )
    live_device = (await session.execute(
        select(Device.id).where(
            Device.user_id == user.id, Device.is_active == True,
        ).limit(1)
    )).scalars().first()
    if live_device is not None:
        raise ImportConflict(
            "Restore requires a fresh account: this account already has "
            "devices that can still authenticate. Unpair devices first, "
            "or restore into a new account."
        )
    checks = [
        (Capture, Capture.user_id),
        (Commitment, Commitment.owner_user_id),
        (MemoryClaim, MemoryClaim.owner_user_id),
        (LifeArea, LifeArea.user_id),
        (UserContext, UserContext.owner_user_id),
        (Conversation, Conversation.owner_user_id),
        (SuppressedTopic, SuppressedTopic.owner_user_id),
        (MemoryPolicy, MemoryPolicy.user_id),
        (ReviewItem, ReviewItem.user_id),
        (FileAttachment, FileAttachment.owner_user_id),
        (Event, Event.owner_user_id),
        (Entity, Entity.owner_user_id),
        (OpenLoop, OpenLoop.owner_user_id),
        (InferredStructure, InferredStructure.owner_user_id),
        (MembershipAssignment, MembershipAssignment.owner_user_id),
        (UserConstraint, UserConstraint.owner_user_id),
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


def _remap_capture_privacy(privacy: dict, id_map: dict[str, str],
                           skipped: list[str]) -> dict:
    """Remap allowed_area_ids to restored areas; never keep source UUIDs."""
    cleaned = _remap(privacy, id_map)
    allowed = privacy.get("allowed_area_ids")
    if isinstance(allowed, list):
        remapped = [id_map[str(area)] for area in allowed if str(area) in id_map]
        if len(remapped) != len(allowed):
            skipped.append(
                "capture privacy: allowed area not in archive was dropped "
                f"({len(allowed) - len(remapped)} area(s))")
        cleaned["allowed_area_ids"] = remapped
    return cleaned


def _scrub_classification(classification: dict) -> dict:
    """Drop references to source-account processing scopes/jobs."""
    cleaned = dict(classification)
    reading = cleaned.get("reading")
    if isinstance(reading, dict) and "scope_id" in reading:
        cleaned["reading"] = {k: v for k, v in reading.items() if k != "scope_id"}
    return cleaned


_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _parse_consent_state(payloads: dict[str, bytes]) -> dict | None:
    """Validate consent_state.json up front (DS); None = legacy archive.

    Strict on purpose: this file authorizes egress, so an unknown lane,
    category or non-bool value rejects the whole restore before any
    row is written rather than being silently coerced.
    """
    raw = payloads.get("consent_state.json")
    if raw is None:
        return None
    state = _json(payloads, "consent_state.json", None)
    if not isinstance(state, dict):
        raise ImportRejected("consent_state.json has the wrong shape")
    from app.services.amendments import SENSITIVE_CATEGORIES
    from app.services.model_lanes import (
        LANES,
        RATIFICATION_ACTION,
        SWITCH_ACTION,
    )

    lanes = state.get("model_lanes")
    if not isinstance(lanes, dict) or not isinstance(
            lanes.get("ratified"), bool) \
            or not isinstance(lanes.get("switches"), dict) \
            or not isinstance(lanes.get("decisions"), list):
        raise ImportRejected("consent_state.json model_lanes has the wrong shape")
    for lane, enabled in lanes["switches"].items():
        if lane not in LANES or not isinstance(enabled, bool):
            raise ImportRejected(
                f"consent_state.json has an invalid lane switch: {lane!r}")
    # DQ consent scope: ratified_lanes (snapshot) and per-decision
    # lanes, when present, must name known lanes only.
    ratified_lanes = lanes.get("ratified_lanes")
    if ratified_lanes is not None and (
            not isinstance(ratified_lanes, list)
            or any(lane not in LANES for lane in ratified_lanes)
            or len(set(ratified_lanes)) != len(ratified_lanes)):
        raise ImportRejected(
            "consent_state.json ratified_lanes is invalid")
    if len(lanes["decisions"]) > 10_000:
        raise ImportRejected("consent_state.json has too many decisions")
    last_seq = 0
    for entry in lanes["decisions"]:
        if not isinstance(entry, dict):
            raise ImportRejected("consent_state.json decision has the wrong shape")
        seq = entry.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq <= last_seq:
            raise ImportRejected(
                "consent_state.json decisions are not in seq order")
        last_seq = seq
        if entry.get("action") == RATIFICATION_ACTION:
            if not isinstance(entry.get("ratified"), bool):
                raise ImportRejected(
                    "consent_state.json ratification is not a bool")
            entry_lanes = entry.get("lanes")
            if entry_lanes is not None and (
                    not isinstance(entry_lanes, list)
                    or any(lane not in LANES for lane in entry_lanes)):
                raise ImportRejected(
                    "consent_state.json ratification lanes are invalid")
        elif entry.get("action") == SWITCH_ACTION:
            if entry.get("lane") not in LANES \
                    or not isinstance(entry.get("enabled"), bool):
                raise ImportRejected(
                    "consent_state.json lane switch is invalid")
        else:
            raise ImportRejected(
                f"consent_state.json has an unknown decision: "
                f"{entry.get('action')!r}")
    consent = state.get("sensitive_consent")
    if not isinstance(consent, dict) or any(
            category not in SENSITIVE_CATEGORIES
            or not isinstance(enabled, bool)
            for category, enabled in consent.items()):
        raise ImportRejected(
            "consent_state.json sensitive_consent is invalid")
    aliases = state.get("owner_aliases")
    if not isinstance(aliases, list) or len(aliases) > 100 or any(
            not isinstance(a, str) or not a.strip() or len(a) > 200
            for a in aliases):
        raise ImportRejected("consent_state.json owner_aliases is invalid")
    tombstones = state.get("capture_tombstones")
    if not isinstance(tombstones, list) or any(
            not isinstance(row, dict)
            or not _HEX64.match(str(row.get("key_hash") or ""))
            for row in tombstones):
        raise ImportRejected(
            "consent_state.json capture_tombstones is invalid")
    return state


async def _apply_consent_state(
        session: AsyncSession, user: User, state: dict | None,
        skipped: list[str]) -> dict[str, Any]:
    """Land consent exactly as the archive recorded it (DS).

    DI decisions replay in order onto the target's audit ledger, then
    corrective decisions close any gap between the replayed state and
    the archive snapshot -- so pre-existing target consent (ratified
    then wiped, toggled before import) can neither resurrect a revoked
    bundle nor keep a lane switched off/on against the archive. A
    legacy archive (state None) fails closed: ratification revoked,
    sensitive consent off, aliases cleared.
    """
    from app.services.amendments import (
        SENSITIVE_CATEGORIES,
        sensitive_consent,
        set_sensitive_consent,
    )
    from app.services.model_lanes import (
        LANES,
        RATIFICATION_ACTION,
        SWITCH_ACTION,
        _owner_decisions,
    )

    if state is None:
        skipped.append(
            "legacy archive has no consent_state.json: model-lane "
            "ratification, sensitive consent and owner aliases were "
            "reset to off rather than left as the target had them")
        state = {
            "model_lanes": {"ratified": False, "switches": {},
                            "decisions": []},
            "sensitive_consent": {},
            "owner_aliases": [],
            "capture_tombstones": [],
        }
    lanes_state = state["model_lanes"]
    # DQ consent scope (integration-25): replay each ratification
    # with exactly the lanes it covered. Archives predating scope
    # export (DS era) covered the original five lanes -- never
    # widen to today's bundle on restore.
    legacy_lanes = [lane for lane in LANES
                    if lane != "memory_synthesis"]
    wanted_lanes = lanes_state.get("ratified_lanes")
    if wanted_lanes is None:
        wanted_lanes = legacy_lanes if lanes_state["ratified"] else []
    prior = await _owner_decisions(session, user.id)
    seq = prior["decisions"]
    replayed = 0
    for entry in lanes_state["decisions"]:
        seq += 1
        if entry["action"] == RATIFICATION_ACTION:
            detail = {"ratified": entry["ratified"],
                      "lanes": list(entry.get("lanes") or legacy_lanes),
                      "seq": seq, "restored_from_export": True}
        else:
            detail = {"lane": entry["lane"], "enabled": entry["enabled"],
                      "seq": seq, "restored_from_export": True}
        event = await record_audit(
            session, owner_user_id=user.id, actor_type="owner",
            action=entry["action"], target_type="model_lanes",
            detail=detail)
        if _dt(entry.get("created_at")) is not None:
            event.created_at = _dt(entry["created_at"])  # type: ignore[assignment]
            session.add(event)
        replayed += 1
    # Corrective pass: final state must equal the archive snapshot even
    # when the target had decisions of its own. An absent switch and a
    # switch-on are enabled-equivalent in every ratification state, so
    # correcting an absent switch to on loses nothing.
    current = await _owner_decisions(session, user.id)
    corrections = 0
    wanted_scope = set(wanted_lanes) if lanes_state["ratified"] else set()
    if current["ratified"] != lanes_state["ratified"] or (
            set(current["ratified_lanes"]) != wanted_scope):
        seq += 1
        await record_audit(
            session, owner_user_id=user.id, actor_type="owner",
            action=RATIFICATION_ACTION, target_type="model_lanes",
            detail={"ratified": lanes_state["ratified"],
                    "lanes": list(wanted_lanes), "seq": seq,
                    "restored_from_export": True})
        corrections += 1
    for lane in LANES:
        wanted = lanes_state["switches"].get(lane)
        if current["switches"].get(lane) != wanted:
            seq += 1
            await record_audit(
                session, owner_user_id=user.id, actor_type="owner",
                action=SWITCH_ACTION, target_type="model_lanes",
                detail={"lane": lane,
                        "enabled": wanted if wanted is not None else True,
                        "seq": seq, "restored_from_export": True})
            corrections += 1
    await session.flush()

    # DL: full-map write (explicit offs) when a profile exists or any
    # category is on; all-off with no profile is already the state.
    wanted_consent = {c: bool(state["sensitive_consent"].get(c))
                      for c in SENSITIVE_CATEGORIES}
    from app.models.planning import PlanningProfile

    profile = await session.scalar(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == user.id))
    if profile is not None or any(wanted_consent.values()):
        await set_sensitive_consent(session, user.id, wanted_consent)
    consent_now = await sensitive_consent(session, user.id)

    # DH aliases: overwrite, never merge -- a target alias the archive
    # does not carry must not keep absorbing another person's mail.
    aliases = list(dict.fromkeys(
        a.strip() for a in state["owner_aliases"]))
    alias_key = f"owner_labels:{user.id}"
    alias_row = await session.get(SystemConfig, alias_key)
    if aliases:
        if alias_row is None:
            session.add(SystemConfig(
                key=alias_key, value=json.dumps(aliases),
                description="Confirmed owner name aliases for "
                            "attribution cues"))
        else:
            alias_row.value = json.dumps(aliases)
            session.add(alias_row)
    elif alias_row is not None:
        await session.delete(alias_row)

    # Erased-capture tombstones merge (forget only ever accumulates).
    existing_hashes = {
        row.key_hash for row in (await session.execute(
            select(CaptureTombstone).where(
                CaptureTombstone.user_id == user.id))).scalars()
    }
    restored_tombstones = 0
    for row in state["capture_tombstones"]:
        if row["key_hash"] in existing_hashes:
            continue
        existing_hashes.add(row["key_hash"])
        tombstone = CaptureTombstone(
            user_id=user.id, key_hash=row["key_hash"])
        if _dt(row.get("created_at")) is not None:
            tombstone.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        session.add(tombstone)
        restored_tombstones += 1
    await session.flush()
    return {
        "consent_decisions_restored": replayed,
        "consent_corrections": corrections,
        "model_lanes_ratified": lanes_state["ratified"],
        "sensitive_consent_on": sum(
            1 for v in consent_now.values() if v),
        "owner_aliases_restored": len(aliases),
        "capture_tombstones_restored": restored_tombstones,
    }


def _sanitize_egress_detail(
        detail: object, *, action: str = "model_egress",
) -> dict[str, Any] | None:
    """EG: re-whitelist + value-cap an archived egress detail dict.

    The archive is owner-supplied input; a crafted row must not be
    able to plant free-form content into the restored ledger surface.
    Only the egress writer's safe keys survive, strings are capped,
    and any other value shape rejects the row (None).
    """
    from app.services.egress_ledger import safe_egress_detail

    if not isinstance(detail, dict):
        return None
    clean: dict[str, Any] = {}
    for key, value in safe_egress_detail(detail, action=action).items():
        if isinstance(value, (bool, int, float)):
            clean[key] = value
        elif isinstance(value, str):
            # I29 (EG x EH): the EH media withheld reason names all
            # 12 sensitive categories (394 chars); the generic 300
            # cap truncated it on restore, so exit/restore did not
            # round-trip the owner-visible reason. Reason keys get
            # a bounded 600; everything else stays 300.
            cap = 600 if key in ("withheld_reason", "egress_reason") \
                else 300
            clean[key] = value[:cap]
        elif isinstance(value, list) and all(
                isinstance(v, str) for v in value):
            clean[key] = [v[:40] for v in value][:12]
        elif isinstance(value, dict) and all(
                isinstance(v, int) and not isinstance(v, bool)
                for v in value.values()):
            clean[key] = {str(k)[:60]: v for k, v in value.items()}
        elif value is None:
            clean[key] = None
        else:
            return None
    return clean


async def import_account_export(
    session: AsyncSession, user: User, content: bytes
) -> dict[str, Any]:
    """Restore ``content`` (export ZIP bytes) for ``user``. Caller commits."""
    payloads = _read_archive(content)
    consent_state = _parse_consent_state(payloads)
    await _assert_fresh(session, user)

    areas_payload = _json(payloads, "life_areas.json", [])
    captures_payload = _json(payloads, "captures/index.json", [])
    commitments_payload = _json(payloads, "commitments.json", {})
    claims_payload = _json(payloads, "memories.json", {})
    about_payload = _json(payloads, "about_me.json", [])
    conversations_payload = _json(payloads, "conversations.json", [])
    grants_payload = _json(payloads, "connected_clients.json", [])
    suppressions_payload = _json(payloads, "suppressions.json", [])
    links_payload = _json(payloads, "context_links.json", [])
    policies_payload = _json(payloads, "memory_policies.json", [])
    review_items_payload = _json(payloads, "review_items.json", None)
    open_loops_payload = _json(payloads, "open_loops.json", [])
    inferred_payload = _json(payloads, "inferred_structures.json", {})
    tombstones_payload = _json(payloads, "forget_tombstones.json", [])
    ask_ledger_payload = _json(payloads, "ask_ledger.json", [])
    egress_ledger_payload = _json(payloads, "egress_ledger.json", [])
    subjects_payload = _json(payloads, "subjects.json", [])
    for label, value, kind in (
        ("life_areas.json", areas_payload, list),
        ("captures/index.json", captures_payload, list),
        ("commitments.json", commitments_payload, dict),
        ("memories.json", claims_payload, dict),
        ("about_me.json", about_payload, list),
        ("conversations.json", conversations_payload, list),
        ("suppressions.json", suppressions_payload, list),
        ("context_links.json", links_payload, list),
        ("memory_policies.json", policies_payload, list),
        ("open_loops.json", open_loops_payload, list),
        ("inferred_structures.json", inferred_payload, dict),
        ("forget_tombstones.json", tombstones_payload, list),
        ("ask_ledger.json", ask_ledger_payload, list),
        ("egress_ledger.json", egress_ledger_payload, list),
        ("subjects.json", subjects_payload, list),
    ):
        if not isinstance(value, kind):
            raise ImportRejected(f"{label} has the wrong shape")
    if review_items_payload is not None and not isinstance(review_items_payload, list):
        raise ImportRejected("review_items.json has the wrong shape")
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

    # Subject partitions restore before content so capture/commitment
    # subject_id remaps onto them; a proxy record must never come back
    # as self. Consent state restores as recorded (sealed stays sealed).
    subject_ids: dict[str, uuid.UUID] = {}
    for row in subjects_payload:
        if row.get("kind") not in _SUBJECT_KINDS:
            raise ImportRejected(f"Unknown subject kind: {row.get('kind')!r}")
        if row.get("consent_status") not in _CONSENT_STATUSES:
            raise ImportRejected(
                f"Unknown consent status: {row.get('consent_status')!r}")
        basis = row.get("consent_basis")
        if basis is not None and basis not in _CONSENT_BASES:
            raise ImportRejected(f"Unknown consent basis: {basis!r}")
        subject = Subject(
            owner_user_id=user.id, slug=str(row["slug"])[:80],
            display_name=str(row["display_name"])[:200], kind=row["kind"],
            consent_status=row["consent_status"], consent_basis=basis,
            consent_note=(str(row["consent_note"])[:1000]
                          if row.get("consent_note") else None),
            consent_recorded_at=_dt(row.get("consent_recorded_at")),
            ended_at=_dt(row.get("ended_at")),
            end_reason=(str(row["end_reason"])[:500]
                        if row.get("end_reason") else None),
        )
        if _dt(row.get("created_at")):
            subject.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        session.add(subject)
        await session.flush()
        subject_ids[str(row["id"])] = subject.id
        id_map[str(row["id"])] = str(subject.id)

    # Sealed partitions (consent not granted, or ended): restore keeps
    # their content partitioned but must not resurrect actionable
    # cards, reminders or search projections for them (DS).
    sealed_subject_ids = {
        subject_ids[str(row["id"])] for row in subjects_payload
        if row.get("consent_status") != "granted" or row.get("ended_at")
    }

    def _partition_id(row: dict) -> uuid.UUID | None:
        raw = row.get("subject_id")
        if not raw:
            return None
        mapped = subject_ids.get(str(raw))
        if mapped is None:
            # Partition named but not in the archive: refuse rather than
            # silently un-partitioning proxy content into self.
            raise ImportRejected(
                "Record names a subject partition missing from subjects.json")
        return mapped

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
            context_hints={
                key: value for key, value in
                _remap(row.get("context_hints") or {}, id_map).items()
                # Grants/events are never restored or referenced by id.
                if key not in {"grant_id", "source_event_id"}
            },
            privacy=_remap_capture_privacy(row.get("privacy") or {}, id_map, skipped),
            classification=_scrub_classification(row.get("classification") or {}),
            status=status,
            actor_kind=(row.get("actor_kind") if row.get("actor_kind") in _SUBJECT_KIND_VALUES else "owner"),
            actor_label=row.get("actor_label"),
            subject_kind=(row.get("subject_kind")
                          if row.get("subject_kind") in _SUBJECT_KIND_VALUES
                          else "self"),
            subject_label=row.get("subject_label"),
            subject_id=_partition_id(row),
            attribution_confidence=row.get("attribution_confidence"),
            attribution_source=row.get("attribution_source"),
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
            owner_user_id=user.id, subject_id=_partition_id(row),
            title=row["title"],
            description=row.get("description"), status=row["status"],
            due_at=_dt(row.get("due_at")), not_before=_dt(row.get("not_before")),
            completed_at=_dt(row.get("completed_at")),
            confidence=row.get("confidence"), mapping_key=row.get("mapping_key"),
            source_file_id=file_ids.get(str(row.get("source_file_id"))),
            data=_scrub_foreign_refs(_remap(row.get("data") or {}, id_map), id_map),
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
    step_commitment = {
        str(row.get("id")): str(row.get("commitment_id")) for row in steps}
    parent_of: dict[str, str] = {}
    for row in steps:
        parent_raw, child_raw = row.get("parent_id"), row.get("id")
        if parent_raw is None:
            continue
        if str(parent_raw) not in step_ids or str(child_raw) not in step_ids:
            skipped.append("step parent not in archive")
            continue
        if step_commitment.get(str(parent_raw)) != step_commitment.get(str(child_raw)):
            raise ImportRejected("Step parent belongs to a different commitment")
        parent_of[str(child_raw)] = str(parent_raw)
    for start in parent_of:  # cycle check (incl. self-parent)
        seen: set[str] = set()
        node: str | None = start
        while node is not None:
            if node in seen:
                raise ImportRejected("Step parent chain contains a cycle")
            seen.add(node)
            node = parent_of.get(node)
    for child_raw, parent_raw in parent_of.items():
        item = await session.get(WorkBreakdownItem, step_ids[child_raw])
        if item is not None:
            item.parent_id = step_ids[parent_raw]
            session.add(item)

    restored_claims = 0
    restored_claim_rows: list[tuple[dict, MemoryClaim]] = []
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
            subject_id=_partition_id(row),
            subject_kind=(row.get("subject_kind")
                          if row.get("subject_kind") in {"self", "other", "unknown"}
                          else "unknown"),
            canonical_target_type=row.get("canonical_target_type") if canonical_id else None,
            canonical_target_id=canonical_id,
            data=_scrub_foreign_refs(_remap(row.get("data") or {}, id_map), id_map),
            learned_at=_dt(row.get("learned_at")) or datetime.now(UTC).replace(tzinfo=None),
        )
        session.add(claim)
        await session.flush()
        id_map[str(row["id"])] = str(claim.id)
        restored_claim_rows.append((row, claim))
        restored_claims += 1

    # Pending Inbox decisions: unaccepted obligations must survive restore
    # or be reported in skipped by title — never silently dropped.
    restored_review_items = 0
    restored_captures_for_cards = list((await session.execute(
        select(Capture).where(Capture.user_id == user.id))).scalars())
    if review_items_payload is None:
        # Legacy archive: re-derive pending obligations from restored
        # claims that were never decided and never became commitments.
        from app.services.inbox import review_source_obligation_claim

        for _row, claim in restored_claim_rows:
            action = (claim.data or {}).get("proposed_action") or {}
            if action.get("intent") != "obligation" \
                    or action.get("operation", "track") != "track" \
                    or (claim.data or {}).get("obligation_decision") \
                    or claim.canonical_target_type == "commitment" \
                    or claim.reconciliation_status in {"rejected", "superseded"}:
                continue
            capture_raw = (claim.data or {}).get("capture_id")
            capture_id = capture_ids.get(str(capture_raw)) if capture_raw else None
            area_id = None
            for policy_row in policies_payload:
                if str(policy_row.get("target_id")) == str(_row.get("id")) \
                        and policy_row.get("visibility") == "selected_areas" \
                        and policy_row.get("allowed_area_ids"):
                    mapped = id_map.get(str(policy_row["allowed_area_ids"][0]))
                    area_id = uuid.UUID(mapped) if mapped else None
                    break
            item = await review_source_obligation_claim(
                session, owner=user.id, claim=claim, capture_id=capture_id,
                area_id=area_id)
            if item is None:
                skipped.append(
                    f"pending obligation not restored: {action.get('title')}")
            else:
                restored_review_items += 1
    else:
        for row in review_items_payload:
            title = str(row.get("title") or row.get("kind") or "review item")
            kind = str(row.get("kind") or "")
            payload = _scrub_foreign_refs(
                _remap(row.get("payload") or {}, id_map), id_map)
            if kind == "proposed_action" and (
                    payload.get("grant_id") or payload.get("proposed_by")):
                # Agent proposals do not survive restore: grants are not
                # restored, so the proposal's authority is gone.
                skipped.append(
                    f"pending agent proposal not restored (grant not restored): {title}")
                continue
            # Sealed subject's pending card stays retired (DS): sealing
            # scrubbed it in the source; restore must not resurrect it.
            card_capture = capture_ids.get(str(row.get("capture_id")))
            payload_subject = str(payload.get("subject_id") or "")
            if (payload_subject in id_map
                    and uuid.UUID(id_map[payload_subject])
                    in sealed_subject_ids) or (
                    card_capture is not None and any(
                        c.id == card_capture
                        and c.subject_id in sealed_subject_ids
                        for c in restored_captures_for_cards)):
                skipped.append(
                    "pending review item not restored (sealed subject)")
                continue
            status = row.get("status") or "pending"
            if status not in {"pending", "accepted", "rejected",
                              "dismissed"} or (
                    status != "pending"
                    and kind != "attribution_correction"):
                skipped.append(
                    f"pending review item not restored: {title}")
                continue
            source_raw = str(row.get("source_id") or "")
            source_id = id_map.get(source_raw)
            if source_id is None and kind in {
                    "proposed_action", "attribution_correction"}:
                # Owner-staged / attribution pile: source id names no
                # row (DH pile id), so mint a fresh one; the payload's
                # remapped capture_ids carry the pile membership.
                source_id = str(uuid.uuid4())
            if source_id is None:
                skipped.append(f"pending review item not restored: {title}")
                continue
            capture_raw = row.get("capture_id")
            area_raw = row.get("life_area_id")
            item = ReviewItem(
                user_id=user.id, kind=kind,
                source_type=str(row.get("source_type") or ""),
                source_id=uuid.UUID(source_id),
                capture_id=capture_ids.get(str(capture_raw)) if capture_raw else None,
                life_area_id=(uuid.UUID(id_map[str(area_raw)])
                              if area_raw and str(area_raw) in id_map else None),
                title=title[:500], summary=row.get("summary"),
                payload=payload, choices=row.get("choices") or [],
                consequential=bool(row.get("consequential")),
                confidence=row.get("confidence"),
                priority=(row.get("priority")
                          if row.get("priority") in {"low", "normal", "high"}
                          else "normal"),
                expires_at=_dt(row.get("expires_at")),
                status=status,
            )
            if _dt(row.get("created_at")):
                item.created_at = _dt(row["created_at"])  # type: ignore[assignment]
            session.add(item)
            await session.flush()
            if row.get("id"):
                id_map[str(row["id"])] = str(item.id)
            if kind == "source_obligation":
                from app.services.memory_dependencies import depend

                await depend(session, user.id, "memory_claim",
                             uuid.UUID(source_id), "review_item", item.id)
            restored_review_items += 1

    # Forget tombstones merge first and win over everything else in the
    # archive (and over tombstones already on the target account): a
    # restore must never resurrect what was forgotten.
    from app.services.forget_tombstones import KINDS as _TOMBSTONE_KINDS
    from app.services.forget_tombstones import tombstone_hash

    existing_tombstones = {
        (row.kind, row.key_hash) for row in (await session.execute(
            select(ForgetTombstone).where(
                ForgetTombstone.owner_user_id == user.id))).scalars()
    }
    restored_tombstones = 0
    for row in tombstones_payload:
        kind, key_hash = str(row.get("kind") or ""), str(row.get("key_hash") or "")
        if kind not in _TOMBSTONE_KINDS or len(key_hash) != 64:
            skipped.append("forget tombstone not restored: malformed row")
            continue
        if (kind, key_hash) in existing_tombstones:
            continue
        existing_tombstones.add((kind, key_hash))
        tombstone = ForgetTombstone(
            owner_user_id=user.id, kind=kind, key_hash=key_hash)
        if _dt(row.get("created_at")):
            tombstone.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        session.add(tombstone)
        restored_tombstones += 1
    await session.flush()

    def _tombstoned(kind: str, key: str) -> bool:
        return (kind, tombstone_hash(kind, key)) in existing_tombstones

    # Open loops incl. dropped tombstones: the learned follow-up state
    # (and what must never be re-proposed) survives restore (P9).
    restored_open_loops = 0
    for row in open_loops_payload:
        if row.get("kind") not in _LOOP_KINDS or row.get("state") not in _LOOP_STATES \
                or row.get("origin") not in _LOOP_ORIGINS or not row.get("dedupe_key"):
            skipped.append(f"open loop not restored: {row.get('title')}")
            continue
        if _tombstoned("open_loop_dedupe", str(row["dedupe_key"])) \
                and row.get("state") not in {"dropped", "suppressed"}:
            skipped.append(f"open loop not restored (forgotten): {row.get('title')}")
            continue
        loop = OpenLoop(
            owner_user_id=user.id, kind=row["kind"], state=row["state"],
            origin=row["origin"], dedupe_key=str(row["dedupe_key"]),
            counterparty_key=str(row.get("counterparty_key") or "unknown"),
            counterparty_label=row.get("counterparty_label"),
            title=str(row.get("title") or "Open loop")[:500],
            evidence=row.get("evidence") or [],
            topic_tokens=row.get("topic_tokens") or [],
            confidence=min(1.0, max(0.0, float(row.get("confidence") or 0.5))),
            opened_at=_dt(row.get("opened_at")) or datetime.now(UTC).replace(tzinfo=None),
            due_at=_dt(row.get("due_at")),
            cadence_baseline_hours=row.get("cadence_baseline_hours"),
            why_now=row.get("why_now"),
            closure_state=(row.get("closure_state")
                           if row.get("closure_state") in {"none", "proposed", "confirmed"}
                           else "none"),
            closure_evidence=row.get("closure_evidence") or {},
            closed_at=_dt(row.get("closed_at")),
            resolution_label=row.get("resolution_label"),
            snoozed_until=_dt(row.get("snoozed_until")),
            snooze_count=int(row.get("snooze_count") or 0),
            surface_history=row.get("surface_history") or [],
            draft_text=row.get("draft_text"),
            draft_state=(row.get("draft_state")
                         if row.get("draft_state") in {"none", "staged", "approved", "discarded"}
                         else "none"),
            data=row.get("data") or {},
            subject_id=_partition_id(row),
            subject_kind=(row.get("subject_kind")
                          if row.get("subject_kind") in {"self", "other", "unknown"}
                          else "unknown"),
            draft_staged_at=_dt(row.get("draft_staged_at")),
        )
        if _dt(row.get("created_at")):
            loop.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        if _dt(row.get("updated_at")):
            loop.updated_at = _dt(row["updated_at"])  # type: ignore[assignment]
        session.add(loop)
        await session.flush()
        if row.get("id"):
            id_map[str(row["id"])] = str(loop.id)
        restored_open_loops += 1

    # Inferred structures + evidence + memberships + constraints: the
    # learned structure survives restore, ids remapped. Evidence and
    # membership targets that are not in the archive (events/sessions
    # are not exported) keep their exported id as an opaque stable
    # reference -- memberships carry their own interval, so deterministic
    # time math does not need the event row. Tombstoned derivations are
    # skipped: forget wins over restore.
    _STRUCTURE_STATES = {
        "candidate", "proposed", "ratified", "rejected", "dormant",
        "ended", "merged", "split", "withdrawn",
    }
    structure_ids: dict[str, uuid.UUID] = {}
    restored_structures = 0
    seen_structure_keys: set[str] = set()
    for row in inferred_payload.get("structures") or []:
        derivation = str(row.get("derivation_key") or "")
        if row.get("state") not in _STRUCTURE_STATES or not derivation \
                or not row.get("kind") or not row.get("label"):
            skipped.append(f"inferred structure not restored: {row.get('label')}")
            continue
        if _tombstoned("structure_derivation", derivation):
            skipped.append(
                f"inferred structure not restored (forgotten): {row.get('label')}")
            continue
        if derivation in seen_structure_keys:
            derivation = f"{derivation}:import:{uuid.uuid4().hex[:8]}"
        seen_structure_keys.add(derivation)
        claim_raw = str(row.get("claim_id") or "")
        structure = InferredStructure(
            owner_user_id=user.id, kind=str(row["kind"])[:100],
            label=str(row["label"])[:500],
            label_source=(row.get("label_source")
                          if row.get("label_source") in {"mechanical", "llm", "user"}
                          else "mechanical"),
            state=row["state"],
            existence_confidence=min(1.0, max(0.0, float(
                row.get("existence_confidence") or 0.0))),
            label_confidence=min(1.0, max(0.0, float(
                row.get("label_confidence") or 0.0))),
            confidence_components=_remap(row.get("confidence_components") or {}, id_map),
            pattern=_remap(row.get("pattern") or {}, id_map),
            entity_id=(uuid.UUID(id_map[str(row["entity_id"])])
                       if row.get("entity_id") and str(row["entity_id"]) in id_map
                       else None),
            life_area_id=(uuid.UUID(id_map[str(row["life_area_id"])])
                          if row.get("life_area_id")
                          and str(row["life_area_id"]) in id_map else None),
            claim_id=uuid.UUID(id_map[claim_raw]) if claim_raw in id_map else None,
            valid_from=_dt(row.get("valid_from")),
            valid_until=_dt(row.get("valid_until")),
            last_evidence_at=_dt(row.get("last_evidence_at")),
            evidence_day_count=int(row.get("evidence_day_count") or 0),
            source_kinds=list(row.get("source_kinds") or []),
            derivation_key=derivation,
            detector=str(row.get("detector") or "imported-export"),
            detector_version=int(row.get("detector_version") or 1),
        )
        if _dt(row.get("created_at")):
            structure.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        if _dt(row.get("updated_at")):
            structure.updated_at = _dt(row["updated_at"])  # type: ignore[assignment]
        session.add(structure)
        await session.flush()
        structure_ids[str(row["id"])] = structure.id
        id_map[str(row["id"])] = str(structure.id)
        restored_structures += 1
    for row in inferred_payload.get("structures") or []:
        # superseded_by second pass (self-reference within the set).
        child = structure_ids.get(str(row.get("id")))
        parent = structure_ids.get(str(row.get("superseded_by")))
        if child is not None and parent is not None and child != parent:
            restored_row = await session.get(InferredStructure, child)
            if restored_row is not None:
                restored_row.superseded_by = parent
                session.add(restored_row)

    # DZ: an archive ratified before the wrong-merge wall may carry
    # a multi-person label as one identity; heal on restore.
    from app.services.inference import repair_ratified_circles

    await repair_ratified_circles(session, user.id)

    restored_evidence = 0
    for row in inferred_payload.get("evidence") or []:
        structure_id = structure_ids.get(str(row.get("structure_id")))
        if structure_id is None or row.get("role") not in {
                "support", "contradict", "label"} or not row.get("target_id"):
            continue
        target_raw = str(row["target_id"])
        try:
            target_id = uuid.UUID(id_map.get(target_raw, target_raw))
        except ValueError:
            continue
        session.add(StructureEvidence(
            structure_id=structure_id,
            target_type=str(row.get("target_type") or "event")[:50],
            target_id=target_id, role=row["role"],
            signal_group=str(row.get("signal_group") or "imported")[:100],
            weight=float(row.get("weight") or 0.0),
            detail=_remap(row.get("detail") or {}, id_map),
            occurred_at=_dt(row.get("occurred_at"))
            or datetime.now(UTC).replace(tzinfo=None),
        ))
        restored_evidence += 1

    restored_memberships = 0
    for row in inferred_payload.get("memberships") or []:
        structure_id = structure_ids.get(str(row.get("structure_id")))
        if structure_id is None or row.get("band") not in {
                "certain", "ambiguous", "excluded"} or not row.get("target_id"):
            continue
        target_raw = str(row["target_id"])
        try:
            target_id = uuid.UUID(id_map.get(target_raw, target_raw))
        except ValueError:
            continue
        start = _dt(row.get("start_time"))
        end = _dt(row.get("end_time"))
        if start is None or end is None:
            continue
        session.add(MembershipAssignment(
            owner_user_id=user.id, structure_id=structure_id,
            target_type=str(row.get("target_type") or "event")[:50],
            target_id=target_id, start_time=start, end_time=end,
            p=min(1.0, max(0.0, float(row.get("p") or 0.0))),
            band=row["band"],
            origin=str(row.get("origin") or "inferred")[:50],
            method=str(row.get("method") or "inference")[:50],
            method_version=int(row.get("method_version") or 1),
            components=_remap(row.get("components") or {}, id_map),
            derivation_key=str(row.get("derivation_key")
                               or f"import:{row.get('id')}"),
        ))
        restored_memberships += 1

    restored_constraints = 0
    for row in inferred_payload.get("constraints") or []:
        if not row.get("constraint_type"):
            continue
        structure_raw = str(row.get("structure_id") or "")
        if structure_raw and structure_raw not in structure_ids:
            # Constraint on a structure that did not restore (e.g.
            # forgotten): its payload may quote the forgotten pattern.
            skipped.append(
                f"user constraint not restored: {row.get('constraint_type')}")
            continue
        target_raw = str(row.get("target_id") or "")
        try:
            target_id = (uuid.UUID(id_map.get(target_raw, target_raw))
                         if target_raw else None)
        except ValueError:
            target_id = None
        review_raw = str(row.get("source_review_item_id") or "")
        session.add(UserConstraint(
            owner_user_id=user.id,
            constraint_type=str(row["constraint_type"])[:100],
            structure_id=structure_ids.get(structure_raw),
            target_type=row.get("target_type"), target_id=target_id,
            payload=_remap(row.get("payload") or {}, id_map),
            fingerprint=str(row.get("fingerprint") or ""),
            source_review_item_id=(uuid.UUID(id_map[review_raw])
                                   if review_raw in id_map else None),
            active=bool(row.get("active", True)),
        ))
        restored_constraints += 1
    await session.flush()

    # Ask ledger (H): content-free budget/verdict history merges in, so a
    # restore cannot reset the decaying ask budget or resurrect answered
    # asks. Subject ids remap through id_map; unknown subjects keep their
    # exported id as an opaque reference (no content rides along).
    restored_ask_ledger = 0
    for row in ask_ledger_payload:
        if row.get("ask_class") not in ASK_CLASSES \
                or row.get("surface") not in ASK_SURFACES \
                or row.get("budget_phase") not in BUDGET_PHASES \
                or (row.get("verdict") is not None
                    and row.get("verdict") not in ASK_VERDICTS) \
                or not row.get("subject_type") or not row.get("subject_id") \
                or _dt(row.get("surfaced_at")) is None:
            skipped.append("ask ledger entry not restored: malformed row")
            continue
        subject_raw = str(row["subject_id"])
        try:
            subject_id = uuid.UUID(id_map.get(subject_raw, subject_raw))
            batch_id = (uuid.UUID(str(row["batch_id"]))
                        if row.get("batch_id") else None)
        except ValueError:
            skipped.append("ask ledger entry not restored: malformed id")
            continue
        entry = AskLedgerEntry(
            owner_user_id=user.id, ask_class=row["ask_class"],
            subject_type=str(row["subject_type"])[:100],
            subject_id=subject_id, surface=row["surface"],
            batch_id=batch_id, budget_phase=row["budget_phase"],
            value_score=float(row.get("value_score") or 0.0),
            surfaced_at=_dt(row["surfaced_at"]),
            verdict=row.get("verdict"), verdict_at=_dt(row.get("verdict_at")),
            deliberation_ms=row.get("deliberation_ms"),
            surface_privacy_tier=int(row.get("surface_privacy_tier") or 1),
            snapshot=row.get("snapshot") if isinstance(row.get("snapshot"), dict) else {},
        )
        if _dt(row.get("created_at")):
            entry.created_at = _dt(row["created_at"])  # type: ignore[assignment]
        session.add(entry)
        restored_ask_ledger += 1
    await session.flush()

    # EG egress ledger: replay the content-free audit rows so the
    # restored account's egress history equals the exported one --
    # exit must not erase the record of what left the machine.
    # Legacy archives without the file restore zero rows (reported
    # in the summary), never a fabricated history. Target ids remap
    # through id_map or drop: an unmapped id names a row in the
    # destroyed account and must not dangle into the new one.
    from app.services.egress_ledger import EGRESS_LEDGER_ACTIONS

    restored_egress_ledger = 0
    for row in egress_ledger_payload:
        detail = _sanitize_egress_detail(
            row.get("detail") if isinstance(row, dict) else None,
            action=str(row.get("action") or "")
            if isinstance(row, dict) else "")
        created = _dt(row.get("created_at")) if isinstance(row, dict) else None
        if not isinstance(row, dict) \
                or row.get("action") not in EGRESS_LEDGER_ACTIONS \
                or detail is None or created is None:
            skipped.append("egress ledger entry not restored: malformed row")
            continue
        target_raw = row.get("target_id")
        session.add(AgentAuditEvent(
            owner_user_id=user.id, actor_type="system",
            action=row["action"],
            target_type=(str(row["target_type"])[:80]
                         if row.get("target_type") else None),
            target_id=(id_map.get(str(target_raw))
                       if target_raw else None),
            detail=detail, created_at=created,
        ))
        restored_egress_ledger += 1
    await session.flush()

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
            visibility=(row.get("visibility")
                        if row.get("visibility") in {"global", "private"} else "private"),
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
            memory_mode=(row.get("memory_mode")
                         if row.get("memory_mode") in {"contribute", "private"} else "private"),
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
        from app.services.brief_quality import folded_pattern_length

        if folded_pattern_length(pattern) < 2 or pattern in seen_patterns:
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

    # Life-Area links + privacy policies: without these a restored
    # private/selected commitment would silently become whole-life global.
    restored_links = 0
    existing_links = {
        (str(link.life_area_id), link.target_type, str(link.target_id))
        for link in (await session.execute(
            select(ContextLink).join(
                LifeArea, LifeArea.id == ContextLink.life_area_id)
            .where(LifeArea.user_id == user.id))).scalars()
    }
    for row in links_payload:
        area_id = id_map.get(str(row.get("life_area_id")))
        target_id = id_map.get(str(row.get("target_id")))
        target_type = str(row.get("target_type") or "")
        if not area_id or not target_id or target_type not in {
            "capture", "commitment", "memory_claim", "file_attachment",
            "entity", "event", "review_item",
        }:
            continue
        key = (area_id, target_type, target_id)
        if key in existing_links:
            continue
        existing_links.add(key)
        session.add(ContextLink(
            life_area_id=uuid.UUID(area_id), target_type=target_type,
            target_id=uuid.UUID(target_id), source="import",
            role=str(row.get("role") or "relevant")[:50],
        ))
        restored_links += 1

    restored_policies = 0
    for row in policies_payload:
        target_id = id_map.get(str(row.get("target_id")))
        target_type = str(row.get("target_type") or "")
        visibility = row.get("visibility")
        if not target_id or visibility not in {"global", "selected_areas", "private"}:
            continue
        if target_type not in {
            "capture", "commitment", "memory_claim", "file_attachment",
            "entity", "event", "evidence_document", "evidence_span", "review_item",
        }:
            continue
        allowed = [id_map[str(a)] for a in (row.get("allowed_area_ids") or [])
                   if str(a) in id_map]
        session.add(MemoryPolicy(
            user_id=user.id, target_type=target_type,
            target_id=uuid.UUID(target_id), visibility=visibility,
            allowed_area_ids=allowed,
            sensitivity=(str(row["sensitivity"])[:50]
                         if row.get("sensitivity") else None),
            reason=(str(row["reason"])[:500] if row.get("reason") else None),
        ))
        restored_policies += 1

    await session.flush()

    # Rebuild the lexical projection for restored text captures so owner
    # search works immediately (selected-area notes included in explicit
    # whole-life search; private/excluded captures are never indexed).
    from app.services.retrieval import upsert_search_document

    restored_captures = list((await session.execute(
        select(Capture).where(Capture.user_id == user.id))).scalars())
    for capture in restored_captures:
        privacy = capture.privacy or {}
        if not capture.text_content or privacy.get("visibility") == "private" \
                or privacy.get("excluded") or privacy.get("process") is False \
                or capture.subject_id in sealed_subject_ids:
            continue
        await upsert_search_document(
            session, source_type="capture", source_id=capture.id,
            title=capture.intent or "Note", content=capture.text_content,
            occurred_at=capture.captured_at,
            metadata={"owner_user_id": str(user.id)})

    from app.services.commitments import ensure_due_reminder

    reminders = 0
    for commitment in restored_commitments:
        if commitment.subject_id in sealed_subject_ids:
            continue  # sealed partition: no reminder resurrection (DS)
        if commitment.status in {"planned", "in_progress"} and (
            await ensure_due_reminder(session, commitment) is not None
        ):
            reminders += 1

    consent_summary = await _apply_consent_state(
        session, user, consent_state, skipped)

    summary: dict[str, Any] = {
        "life_areas": len(areas_payload),
        "captures": len(capture_ids),
        "files": restored_files,
        "commitments": len(restored_commitments),
        "steps": len(step_ids),
        "memories": restored_claims,
        # FD: a truncated archive must say so on restore, not just in
        # the manifest nobody opens. Legacy archives: False/0.
        "claims_truncated": bool(claims_payload.get("truncated")),
        "claims_dropped": (
            claims_payload.get("claims_dropped")
            if isinstance(claims_payload.get("claims_dropped"), int)
            and not isinstance(claims_payload.get("claims_dropped"), bool)
            else 0),
        "about_me": restored_about,
        "conversations": restored_conversations,
        "suppressions": restored_suppressions,
        "context_links": restored_links,
        "memory_policies": restored_policies,
        "pending_review_items": restored_review_items,
        "open_loops": restored_open_loops,
        "inferred_structures": restored_structures,
        "structure_evidence": restored_evidence,
        "memberships": restored_memberships,
        "user_constraints": restored_constraints,
        "forget_tombstones": restored_tombstones,
        "ask_ledger_entries": restored_ask_ledger,
        "egress_ledger_entries": restored_egress_ledger,
        "subjects": len(subject_ids),
        **consent_summary,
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
