import hashlib
import json
import os
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, Response, UploadFile, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select
from starlette.datastructures import Headers
from starlette.responses import StreamingResponse

from app.core.config import settings
from app.core.database import get_session
from app.core.dependencies import CaptureActor, get_capture_actor, get_owner_capture_actor
from app.core.files import UPLOAD_DIR, calculate_hash, create_attachment
from app.core.logger import get_logger
from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact, CaptureTombstone, ProcessingJob, UploadSession
from app.models.context import ReviewItem
from app.models.files import ContentChunk, FileAttachment
from app.models.retrieval import SearchDocument
from app.models.sources import SourceConnection
from app.services import capture_hooks
from app.services.context import copy_context, copy_policy, get_owned_area, link_target, recognize_areas, set_policy
from app.services.jobs import complete_job, refresh_capture_status, start_job
from app.services.retrieval import upsert_search_document
from app.services.workflows import claim_processing_job, queue_processing_job, retry_processing_job

router = APIRouter()
logger = get_logger(__name__)
UPLOAD_SESSION_DIR = Path("storage/upload_sessions")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _normalize_dt(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(UTC).replace(tzinfo=None)
    return value


def _parse_json_object(value: str | None, field: str) -> dict:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"{field} must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail=f"{field} must be a JSON object")
    return parsed


class NoteCaptureCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=1_000_000)
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    timezone: str | None = None
    intent: str | None = None
    context_hints: dict = Field(default_factory=dict)
    privacy: dict = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=200)
    source_connection_id: uuid.UUID | None = None
    life_area_ids: list[uuid.UUID] = Field(default_factory=list)
    # Actor/subject attribution (subject != owner groundwork). Omitted =
    # owner/self default; shared-device captures say other/unknown and
    # are quarantined from inference and briefs until attributed.
    actor_kind: Literal["owner", "other", "unknown"] | None = None
    actor_label: str | None = Field(default=None, max_length=200)
    subject_kind: Literal["self", "other", "unknown"] | None = None
    subject_label: str | None = Field(default=None, max_length=200)
    attribution_confidence: float | None = Field(default=None, ge=0, le=1)
    # Subject partition: capture lands in this subject's wall
    # (consent must be recorded); omitted = owner-self.
    subject_id: uuid.UUID | None = None
    # FO structured source provenance (see ClipCaptureCreate).
    provenance: dict | None = None


class CaptureDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["photo", "audio", "video", "file", "scan", "note"]
    captured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    timezone: str | None = None
    intent: str | None = None
    context_hints: dict = Field(default_factory=dict)
    privacy: dict = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=200)
    source_connection_id: uuid.UUID | None = None
    life_area_ids: list[uuid.UUID] = Field(default_factory=list)
    # Actor/subject attribution (subject != owner groundwork). Omitted =
    # owner/self default; shared-device captures say other/unknown and
    # are quarantined from inference and briefs until attributed.
    actor_kind: Literal["owner", "other", "unknown"] | None = None
    actor_label: str | None = Field(default=None, max_length=200)
    subject_kind: Literal["self", "other", "unknown"] | None = None
    subject_label: str | None = Field(default=None, max_length=200)
    attribution_confidence: float | None = Field(default=None, ge=0, le=1)
    # Subject partition: capture lands in this subject's wall
    # (consent must be recorded); omitted = owner-self.
    subject_id: uuid.UUID | None = None
    expected_artifacts: int | None = Field(default=None, ge=1, le=500)


class UploadSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str = Field(min_length=1, max_length=500)
    mime_type: str = Field(min_length=1, max_length=200)
    total_bytes: int = Field(gt=0)
    role: str = Field(default="original", min_length=1, max_length=100)
    sequence: int | None = Field(default=None, ge=0)
    occurred_at: datetime | None = None
    offset_ms: int | None = Field(default=None, ge=0)
    metadata: dict = Field(default_factory=dict)


class UploadSessionOut(BaseModel):
    """Wire shape for the iOS tus client, which decodes camelCase keys."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    receivedBytes: int = Field(alias="received_bytes")
    status: str
    contentHash: str | None = Field(alias="content_hash")


class ClassificationReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=200)


class CapturePrivacyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keep_local: bool | None = None
    process: bool | None = None
    excluded: bool | None = None
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    visibility: Literal["global", "selected_areas", "private"] | None = None
    allowed_area_ids: list[uuid.UUID] | None = None


class CaptureDetail(BaseModel):
    capture: Capture
    artifacts: list[FileAttachment]
    jobs: list[ProcessingJob]
    processing: dict[str, Any] = Field(default_factory=dict)
    # Duplicate-photo signal: the upload matched an existing capture by
    # content hash, so no new capture (and no duplicate obligations) was
    # created. ``duplicate_of_capture_id`` links the original.
    duplicate: bool = False
    duplicate_of_capture_id: uuid.UUID | None = None
    # Client clock ahead of the server at capture time (captured_at in the
    # future): recorded and flagged, never rejected. Past captured_at is
    # ordinary offline/backfill and is not skew.
    clock_skew: bool = False
    clock_skew_seconds: int | None = None


class ManualObligation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    due_date: str | None = None
    due_at: str | None = None
    description: str | None = Field(default=None, max_length=4000)
    deadline_timezone: str | None = Field(default=None, max_length=100)


class ManualObligationsCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    obligations: list[ManualObligation] = Field(min_length=1, max_length=50)
    resolve_attention: bool = True


async def _owned_capture(session: AsyncSession, capture_id: uuid.UUID, user: User) -> Capture:
    capture = await session.get(Capture, capture_id)
    if capture is None or capture.user_id != user.id:
        raise HTTPException(status_code=404, detail="Capture not found")
    return capture


# Context-hint keys the server owns. A client (especially a capture-only
# device) must not forge provenance: claiming source=mcp_client/clip or a
# grant_id, or erasing the route that actually saved the capture.
RESERVED_CONTEXT_HINTS = frozenset({
    "source", "grant_id", "client_name", "captured_via", "clock_skew",
    "source_event_id", "source_log_id",
    # DT: server-owned attribution tag; a client must not forge it
    # (suppress/cap inference) or strip a server-stamped one.
    "attribution_weak",
    # FW: server-owned attribution proposal + post-claim
    # absorption stamp; a client must not forge either (forge a
    # proposal to quarantine, forge/strip a stamp to escape or
    # enter a claim's undo scope).
    "attribution_proposal", "attribution_absorbed_by",
    # FO: server-stamped source provenance (account/calendar/
    # device/session + shared-context flags). Clients supply it
    # only through the structured provenance field, never as a
    # raw hint another client could strip or forge.
    "source_provenance",
})


async def _capture_for_actor(
    session: AsyncSession, capture_id: uuid.UUID, actor: CaptureActor,
    *, device_may_continue: bool = False,
) -> Capture:
    """Owned capture, with device keys confined to their own captures.

    ``device_may_continue`` is only for the upload flow (create/append/
    complete an artifact upload on a draft the same device created).
    Every other per-capture route is owner-only via
    ``get_owner_capture_actor``; this check is defense in depth so a
    device key can never touch a capture it did not create.
    """
    capture = await _owned_capture(session, capture_id, actor.user)
    if actor.device is not None and (
            not device_may_continue or capture.device_id != actor.device.id):
        raise HTTPException(
            status_code=403,
            detail=("Device keys are capture-only and may only continue "
                    "uploads on captures they created."),
        )
    return capture


async def _validate_connection(
    session: AsyncSession,
    connection_id: uuid.UUID | None,
    user: User,
) -> SourceConnection | None:
    if connection_id is None:
        return None
    connection = await session.get(SourceConnection, connection_id)
    if connection is None or connection.user_id != user.id:
        raise HTTPException(status_code=400, detail="Invalid source connection")
    return connection


async def _detail(session: AsyncSession, capture: Capture) -> CaptureDetail:
    links = (
        (
            await session.execute(
                select(CaptureArtifact)
                .where(CaptureArtifact.capture_id == capture.id)
                .order_by(CaptureArtifact.sequence)
            )
        )
        .scalars()
        .all()
    )
    files = []
    for link in links:
        attachment = await session.get(FileAttachment, link.file_id)
        if attachment is not None:
            files.append(attachment)
    jobs = (
        (
            await session.execute(
                select(ProcessingJob).where(ProcessingJob.capture_id == capture.id).order_by(ProcessingJob.created_at)
            )
        )
        .scalars()
        .all()
    )
    from app.services.capture_failures import pending_failures
    from app.services.capture_progress import interpretation_progress, pending_obligations

    progress = await interpretation_progress(session, [capture])
    pending = await pending_obligations(session, [capture])
    failures = await pending_failures(session, [capture.id])
    failure = failures.get(capture.id)
    from app.services.reminder_reliability import clock_skew as _clock_skew

    stamped = (capture.context_hints or {}).get("clock_skew") or {}
    if isinstance(stamped, dict) and stamped.get("seconds") is not None:
        skew_flag, skew_seconds = True, int(stamped["seconds"])
    else:
        skew_flag, skew_seconds = _clock_skew(capture.captured_at, capture.created_at)
        if skew_seconds is not None and skew_seconds <= 0:
            skew_flag, skew_seconds = False, None
    return CaptureDetail(capture=capture, artifacts=files, jobs=list(jobs),
                         clock_skew=skew_flag, clock_skew_seconds=skew_seconds,
                         processing=processing_summary(
                             capture, list(jobs), progress.get(capture.id),
                             pending_review=capture.id in pending,
                             attention_reason=(failure.payload or {}).get("reason") if failure else None,
                         ))


async def _enqueue_file(request: Request, file_id: uuid.UUID) -> None:
    """Compatibility nudge; durable dispatch is recorded in the transaction."""
    pool = getattr(request.app.state, "arq_pool", None)
    if pool is not None:
        try:
            await pool.enqueue_job("task_dispatch_workflow_outbox")
        except Exception:
            # Durable processing intent already committed with the original.
            pass


async def _add_artifact_jobs(
    session: AsyncSession,
    capture: Capture,
    attachment: FileAttachment,
) -> None:
    from app.services.context import capture_processable

    if not capture_processable(capture):
        return
    from app.services.artifact_workflow import queue_artifact_workflow

    await queue_artifact_workflow(session, attachment, capture.id)


async def _new_capture(
    session: AsyncSession,
    user: User,
    *,
    kind: str,
    captured_at: datetime,
    timezone: str | None,
    intent: str | None,
    context_hints: dict,
    privacy: dict,
    idempotency_key: str | None,
    source_connection_id: uuid.UUID | None,
    device_id: str | None = None,
    life_area_ids: list[uuid.UUID] | None = None,
    text_content: str | None = None,
    actor_kind: str | None = None,
    actor_label: str | None = None,
    subject_kind: str | None = None,
    subject_label: str | None = None,
    attribution_confidence: float | None = None,
    subject_id: uuid.UUID | None = None,
    server_hints: dict | None = None,
    # FO: structured source provenance from the adapter/client
    # (account/calendar/device/session identity + shared-context
    # flags); normalized and server-stamped, never a raw hint.
    provenance: dict | None = None,
) -> tuple[Capture, bool]:
    if device_id is not None and source_connection_id is not None:
        # A device key must not claim a connected source's identity/policy
        # (e.g. spoofing school/email provenance). Source-attributed
        # captures are created by the owner or by the source poller.
        raise HTTPException(
            status_code=403,
            detail="Device keys cannot submit captures as a connected source.",
        )
    _connection = await _validate_connection(
        session, source_connection_id, user)
    for observer in capture_hooks.observers:
        await observer.validate(session, user, context_hints)
    if idempotency_key:
        await session.execute(select(User.id).where(User.id == user.id).with_for_update(key_share=True))
        tombstone = (await session.execute(select(CaptureTombstone.id).where(
            CaptureTombstone.user_id == user.id,
            CaptureTombstone.key_hash == hashlib.sha256(idempotency_key.encode()).hexdigest(),
        ))).scalars().first()
        if tombstone:
            raise HTTPException(status_code=410, detail="This capture was erased; discard its queued retry")
        existing = (
            (
                await session.execute(
                    select(Capture).where(
                        Capture.user_id == user.id,
                        Capture.idempotency_key == idempotency_key,
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            if device_id is not None and existing.device_id != device_id:
                raise HTTPException(
                    status_code=409,
                    detail="Idempotency key already belongs to a different capture.",
                )
            if text_content is not None and existing.text_content != text_content:
                raise HTTPException(status_code=409, detail="Idempotency key belongs to different original text")
            return existing, False
    # Future captured_at = client clock skew. Stamp it server-side (the
    # key is server-owned: a client-supplied value is never trusted) so
    # the flag survives and is queryable; the capture itself is kept.
    from app.services.reminder_reliability import clock_skew as _clock_skew

    hints = {k: v for k, v in (context_hints or {}).items()
             if k not in RESERVED_CONTEXT_HINTS}
    hints.update(server_hints or {})
    hints["captured_via"] = "device" if device_id is not None else "owner"
    # FO source-provenance capture: explicit structured provenance
    # wins; otherwise a source connection whose config marks it
    # shared (household mailbox / family calendar / shared media
    # account) stamps that context, so cue-less items from it are
    # attribution-uncertain instead of silently the owner's. The
    # device id is provenance too (shared-device context).
    from app.services.shared_device import normalize_source_provenance

    _provenance = normalize_source_provenance(provenance)
    if _provenance is None and _connection is not None:
        _config = _connection.config or {}
        _provenance = normalize_source_provenance({
            "account_id": _config.get("account_id")
            or str(_connection.id),
            "account_label": _config.get("account_label")
            or _connection.name,
            **{k: _config.get(k) for k in (
                "shared_context", "shared_account",
                "shared_account_suspect", "shared_calendar",
                "family_calendar", "shared_device",
                "calendar_id", "device_id", "session_id")},
        })
        # A connection with no shared marking is not shared
        # provenance; keep only the identity when it is.
        if _provenance is not None and not any(
                _provenance.get(k) is True for k in (
                    "shared_context", "shared_account",
                    "shared_account_suspect", "shared_calendar",
                    "family_calendar", "shared_device")):
            _provenance = None
    if _provenance is not None:
        if device_id is not None:
            _provenance.setdefault("device_id", str(device_id))
        hints["source_provenance"] = _provenance
    received_at = _now()
    skew_flag, skew_seconds = _clock_skew(_normalize_dt(captured_at), received_at)
    if skew_flag and skew_seconds is not None and skew_seconds > 0:
        hints["clock_skew"] = {
            "seconds": skew_seconds,
            "received_at": received_at.isoformat(),
        }
    if subject_id is not None:
        from app.services.subjects import require_open_subject

        try:
            partition = await require_open_subject(session, user.id, subject_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if partition.kind != "self":
            subject_kind = "other"
            subject_label = partition.display_name
    # BX default-self hole: attribution source+confidence are always
    # recorded; account alone never attributes. DH (disease D1):
    # only a belonging cue (addressee/speaker is someone else)
    # quarantines. About-cues ("Call Maya"), cue-less items from a
    # shared-looking or unestablished source are the owner's --
    # connecting the source was the attribution -- tagged
    # attribution_weak (inference ceiling), never held. FO narrows
    # DH where provenance actually says the context is shared
    # (c34 cue-less absorption 14/13, never asked): a cue-less
    # external item through a shared account/calendar/device
    # context with no owner-name evidence is attribution-uncertain
    # -- held by default behind one generic ask, unless the owner
    # already claimed/trusted that context. No shared provenance
    # keeps DH exactly, so own typical/named-shared items (which
    # carry none) are untaxed. GD (panel c36 fatal): that last
    # sentence was the hole -- zero provenance absorbed whole
    # again (leak 13/13, held 0/0). Absence of provenance is not
    # ownership: external consequential content on a
    # shared-unknown channel (no provenance, no paired device,
    # no owner-connected source) is held by default behind one
    # generic ask, count-only elsewhere, unless the channel is
    # owner-established by repeated owner-named evidence.
    # Own-device / connected-source / provenanced-own-account /
    # owner-authored / owner-named items keep DH untaxed, and
    # non-consequential shared-unknown texture is weak-tagged
    # only. Deterministic -- no model call, cold egress intact.
    from app.services.shared_device import (
        CUELESS_SHARED_CONTEXT,
        UNPROVENANCED_EXTERNAL,
        capture_channel,
        capture_source_provenance,
        channel_owner_established,
        detect_shared_sources,
        load_owner_labels,
        provenance_shared_context,
        quarantine_proposal,
        shared_context_trusted,
        source_key,
        sweep_shared_sources,
        tag_attribution_weak,
        textual_cues,
        track_owner_obligation,
        unprovenanced_external_hold,
    )

    # CB: username + confirmed real-name aliases greet the owner.
    owner_labels = await load_owner_labels(session, user)

    explicit_attribution = actor_kind is not None or subject_kind is not None
    external = bool(source_connection_id) or hints.get("source") == "clip" \
        or bool(hints.get("source_app"))
    if explicit_attribution:
        attr_source, attr_confidence = "explicit", attribution_confidence or 1.0
    elif external:
        attr_source = "clip" if hints.get("source") == "clip" else "source"
        attr_confidence = attribution_confidence or 0.65
    elif device_id is not None:
        attr_source, attr_confidence = "device", attribution_confidence or 0.85
    else:
        attr_source, attr_confidence = "owner_authored", attribution_confidence or 1.0
    capture = Capture(
        user_id=user.id,
        subject_id=subject_id,
        device_id=device_id,
        kind=kind,
        captured_at=_normalize_dt(captured_at),
        timezone=timezone,
        intent=intent,
        context_hints=hints,
        privacy=privacy,
        idempotency_key=idempotency_key,
        source_connection_id=source_connection_id,
        text_content=text_content,
        actor_kind=actor_kind or "owner",
        actor_label=actor_label,
        subject_kind=subject_kind or "self",
        subject_label=subject_label,
        attribution_confidence=attr_confidence,
        attribution_source=attr_source,
    )
    session.add(capture)
    await session.flush()
    if not explicit_attribution and subject_id is None:
        cue_text = "\n".join(filter(None, [intent, text_content]))
        cues = textual_cues(cue_text, owner_labels=owner_labels,
                            external=external)
        proposal = None
        if cues["other"] and not (cues["owner_named"] and not external):
            proposal = quarantine_proposal(
                capture, guessed_label=cues["other"][0][0],
                evidence=[e for _, e in cues["other"]],
                reason="textual_cue")
        elif external and not cues["owner_named"] \
                and provenance_shared_context(
                    capture_source_provenance(capture)) \
                and not await shared_context_trusted(
                    session, user.id,
                    capture_source_provenance(capture)):
            # FO held-by-default: generic ask minted below via
            # ensure_attribution_review_cards; obligation held-
            # tracked, never briefed/pushed as the owner's.
            proposal = quarantine_proposal(
                capture, guessed_label=None,
                evidence=["arrived through a shared "
                          "account/device context with no name "
                          "attached"],
                reason=CUELESS_SHARED_CONTEXT)
        elif unprovenanced_external_hold(capture, cues):
            # GD held-by-default: generic ask minted below via
            # ensure_attribution_review_cards; obligation held-
            # tracked, count-only on non-owner surfaces, never
            # briefed/pushed as the owner's. A channel repeatedly
            # naming the owner is established as theirs and stays
            # DH-owner (weak-tagged below).
            recent = list((await session.execute(select(Capture).where(
                Capture.user_id == user.id).order_by(
                Capture.captured_at.desc()).limit(200))).scalars())
            if channel_owner_established(
                    recent, source_key(capture),
                    owner_labels=owner_labels):
                tag_attribution_weak(
                    capture, reason=UNPROVENANCED_EXTERNAL,
                    about_label=cues["about"][0][0]
                    if cues["about"] else None)
                session.add(capture)
                await session.flush()
            else:
                evidence = ["arrived with no source information "
                            "-- no account, device or connected "
                            "source asserted whose it is"]
                if cues["about"]:
                    evidence.append(
                        f"about a named person "
                        f"({cues['about'][0][0]})")
                proposal = quarantine_proposal(
                    capture, guessed_label=None,
                    evidence=evidence,
                    reason=UNPROVENANCED_EXTERNAL)
        elif external and not cues["owner_named"]:
            shared = False
            if source_key(capture):
                recent = list((await session.execute(select(Capture).where(
                    Capture.user_id == user.id).order_by(
                    Capture.captured_at.desc()).limit(200))).scalars())
                shared = source_key(capture) in detect_shared_sources(
                    recent, owner_labels=owner_labels)
            if shared or cues["about"] \
                    or capture_channel(capture) == "shared_unknown":
                tag_attribution_weak(
                    capture,
                    reason="shared_source" if shared
                    else "about_named_person" if cues["about"]
                    else UNPROVENANCED_EXTERNAL,
                    about_label=cues["about"][0][0]
                    if cues["about"] else None)
                session.add(capture)
                await session.flush()
        if proposal is not None:
            session.add(capture)
            await session.flush()
            # Held-tracked, brief/push-excluded until batched correction.
            await track_owner_obligation(session, capture, user.username)
            if proposal.get("reason") == "textual_cue" and external:
                # This cue may be the moment the source is first
                # known shared -- sweep now so earlier belonging-cue
                # items from it hold too. DH: cue-less/about items
                # and anything already surfaced are never retracted
                # by the sweep. Recent window only.
                await sweep_shared_sources(
                    session, user.id, owner_labels=owner_labels,
                    commit=False, advance_backfill=False)
            # DA: the held pile needs its one askable attribution
            # decision in the Inbox, or brief/push starve (smoke
            # c17). Coalesced per pile, ask-charged; the sweep
            # above already ensured cards when it ran.
            from app.services.shared_device import (
                ensure_attribution_review_cards,
            )

            await ensure_attribution_review_cards(session, user.id)
        else:
            # FW: treated as the owner's only because a confirmed
            # claim learned an alias / trusted this shared
            # context -- stamp the decision so undoing that
            # claim re-quarantines this item too.
            from app.services.shared_device import (
                ABSORBED_BY_HINT,
                claim_absorption_stamp,
            )

            stamp = await claim_absorption_stamp(
                session, user.id, capture, cues)
            if stamp is not None:
                capture.context_hints = {
                    **(capture.context_hints or {}),
                    ABSORBED_BY_HINT: stamp}
                session.add(capture)
                await session.flush()
    from app.services.memory_dependencies import invalidate_day
    from app.services.summarizer import _capture_logical_date

    await invalidate_day(session, user.id, _capture_logical_date(capture))
    if source_connection_id is not None:
        await copy_policy(session, user_id=user.id, from_type="source_connection", from_id=source_connection_id,
                          to_type="capture", to_id=capture.id)
    for observer in capture_hooks.observers:
        await observer.saved(session, capture)
    explicit_ids = set(life_area_ids or [])
    for area_id in explicit_ids:
        if await get_owned_area(session, area_id, user.id) is None:
            raise HTTPException(status_code=400, detail=f"Unknown Life Area: {area_id}")
        await link_target(session, area_id, "capture", capture.id, source="user")
    recognition_text = " ".join(filter(None, [intent, text_content, json.dumps(context_hints, default=str)]))
    for area, confidence in await recognize_areas(session, user.id, recognition_text):
        if area.id not in explicit_ids:
            await link_target(
                session,
                area.id,
                "capture",
                capture.id,
                source="recognition_rule",
                confidence=confidence,
            )
    visibility = privacy.get("visibility")
    if privacy.get("excluded") or privacy.get("process") is False:
        visibility = "private"
    if visibility in ("global", "selected_areas", "private"):
        allowed_area_ids: list[uuid.UUID] = []
        try:
            allowed_area_ids = [uuid.UUID(str(area_id)) for area_id in (privacy.get("allowed_area_ids") or [])]
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=400,
                detail="privacy.allowed_area_ids must contain UUIDs",
            ) from exc
        for area_id in allowed_area_ids:
            if await get_owned_area(session, area_id, user.id) is None:
                raise HTTPException(status_code=400, detail=f"Unknown Life Area: {area_id}")
        await set_policy(
            session,
            user.id,
            "capture",
            capture.id,
            visibility=visibility,
            allowed_area_ids=allowed_area_ids,
            sensitivity=privacy.get("sensitivity"),
            reason=privacy.get("reason"),
        )
        if visibility == "selected_areas":
            # Allowed areas are also relevance links: without them the
            # scoped reader/search cannot see the capture in its own scope
            # and a scoped obligation silently never surfaces.
            for area_id in allowed_area_ids:
                await link_target(session, area_id, "capture", capture.id,
                                  source="privacy_scope")
    return capture, True


@router.post("/input", response_model=CaptureDetail, status_code=status.HTTP_201_CREATED)
@router.post("/captures/notes", response_model=CaptureDetail, status_code=status.HTTP_201_CREATED)
async def create_note_capture(
    request: Request,
    body: NoteCaptureCreate,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    capture, created = await _new_capture(
        session,
        actor.user,
        kind="note",
        captured_at=body.captured_at or _now(),
        timezone=body.timezone,
        intent=body.intent,
        context_hints=body.context_hints,
        privacy=body.privacy,
        idempotency_key=body.idempotency_key,
        source_connection_id=body.source_connection_id,
        device_id=actor.device.id if actor.device else None,
        life_area_ids=body.life_area_ids,
        text_content=body.text,
        actor_kind=body.actor_kind,
        actor_label=body.actor_label,
        subject_kind=body.subject_kind,
        subject_label=body.subject_label,
        attribution_confidence=body.attribution_confidence,
        subject_id=body.subject_id,
        provenance=body.provenance,
    )
    from app.services.context import capture_processable

    if created and not capture_processable(capture):
        capture.status = "cancelled" if (capture.privacy or {}).get("excluded") else "preserved"
        session.add(capture)
        await session.commit()
        return await _detail(session, capture)
    if created:
        await _save_authored_text(request, session, capture, standalone=True)
    return await _detail(session, capture)


async def _save_authored_text(
    request: Request, session: AsyncSession, capture: Capture, *, standalone: bool,
) -> None:
    """Index and preserve typed text before interpretation. Captions share the file reading."""
    job = await start_job(
        session,
        target_type="capture",
        target_id=capture.id,
        capture_id=capture.id,
        stage="text_indexing",
        processor="core.note",
    )
    await upsert_search_document(
        session,
        source_type="capture",
        source_id=capture.id,
        title=capture.intent or ("Note" if standalone else "Caption"),
        content=capture.text_content,
        occurred_at=capture.captured_at,
        metadata={
            "kind": capture.kind,
            "context_hints": capture.context_hints,
            "owner_user_id": str(capture.user_id),
        },
    )
    await complete_job(session, job, output_refs={"search_document": str(capture.id)})
    if standalone:
        capture.status = "ready"
    capture.updated_at = _now()
    session.add(capture)
    intake_job = await start_job(
        session, target_type="capture", target_id=capture.id, capture_id=capture.id,
        stage="quick_intake", processor="core.quick_intake",
    )
    intake_job.status, intake_job.attempts = "pending", 0
    await queue_processing_job(session, intake_job)
    from app.services.note_reading import ensure_note_reading_job

    if standalone:
        await ensure_note_reading_job(session, capture)
    claimed = await claim_processing_job(session, intake_job.id)
    # The original, retry request and lease commit together. A crash at any
    # later point leaves recoverable work without requiring another input.
    await session.commit()
    from app.services.intake import interpret_quick_note

    if claimed is None:
        return
    intake_job, lease_token = claimed
    try:
        async with session.begin_nested():
            results = await interpret_quick_note(session, capture)
        await complete_job(session, intake_job, output_refs={"interpretations": results})
    except Exception:
        logger.exception("Quick-note interpretation failed for preserved capture %s", capture.id)
        await retry_processing_job(session, intake_job, lease_token,
                                   RuntimeError("Note saved; interpretation will retry"))
        await session.refresh(capture)
    await refresh_capture_status(session, capture.id)
    await session.commit()
    arq_pool = getattr(request.app.state, "arq_pool", None)
    if arq_pool is not None:
        try:
            await arq_pool.enqueue_job("task_dispatch_workflow_outbox")
        except Exception:
            pass


@router.post("/captures/drafts", response_model=CaptureDetail, status_code=status.HTTP_201_CREATED)
async def create_capture_draft(
    body: CaptureDraftCreate,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    capture, created = await _new_capture(
        session,
        actor.user,
        kind=body.kind,
        captured_at=body.captured_at,
        timezone=body.timezone,
        intent=body.intent,
        context_hints={**body.context_hints, **({"expected_artifacts": body.expected_artifacts}
                                              if body.expected_artifacts is not None else {})},
        privacy=body.privacy,
        idempotency_key=body.idempotency_key,
        source_connection_id=body.source_connection_id,
        device_id=actor.device.id if actor.device else None,
        life_area_ids=body.life_area_ids,
        actor_kind=body.actor_kind,
        actor_label=body.actor_label,
        subject_kind=body.subject_kind,
        subject_label=body.subject_label,
        attribution_confidence=body.attribution_confidence,
        subject_id=body.subject_id,
    )
    if created:
        await session.commit()
    return await _detail(session, capture)


async def _duplicate_capture(
    session: AsyncSession, user: User, kind: str, files: list[UploadFile],
) -> Capture | None:
    """An existing capture of exactly these photo/scan bytes, if any.

    Re-photographing (or re-uploading) the same board must not silently
    create a second capture that can duplicate obligations. Matching is by
    content hash over the whole uploaded bundle, scoped to the same owner.
    """
    if kind not in {"photo", "scan"}:
        return None
    hashes = [await calculate_hash(upload) for upload in files]
    rows = (await session.execute(
        select(Capture, FileAttachment.content_hash)
        .join(CaptureArtifact, CaptureArtifact.capture_id == Capture.id)
        .join(FileAttachment, FileAttachment.id == CaptureArtifact.file_id)
        .where(
            Capture.user_id == user.id,
            Capture.kind == kind,
            Capture.status != "cancelled",
            FileAttachment.owner_user_id == user.id,
            FileAttachment.content_hash.in_(hashes),
        )
    )).all()
    candidates: dict[uuid.UUID, Capture] = {}
    for capture, _hash in rows:
        candidates[capture.id] = capture
    for capture in candidates.values():
        existing_hashes = list((await session.execute(
            select(FileAttachment.content_hash)
            .join(CaptureArtifact, CaptureArtifact.file_id == FileAttachment.id)
            .where(CaptureArtifact.capture_id == capture.id)
            .order_by(CaptureArtifact.sequence)
        )).scalars().all())
        if sorted(existing_hashes) == sorted(hashes):
            return capture
    return None


@router.post("/captures", response_model=CaptureDetail, status_code=status.HTTP_201_CREATED)
async def create_capture(
    request: Request,
    response: Response,
    kind: Annotated[Literal["photo", "audio", "video", "file", "scan", "note"], Form()],
    captured_at: Annotated[datetime, Form()],
    files: Annotated[list[UploadFile], File()],
    timezone: Annotated[str | None, Form()] = None,
    intent: Annotated[str | None, Form()] = None,
    caption: Annotated[str | None, Form(max_length=1_000_000)] = None,
    context_hints: Annotated[str | None, Form()] = None,
    privacy: Annotated[str | None, Form()] = None,
    idempotency_key: Annotated[str | None, Form()] = None,
    source_connection_id: Annotated[uuid.UUID | None, Form()] = None,
    life_area_ids: Annotated[str | None, Form()] = None,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    if not files:
        raise HTTPException(status_code=400, detail="At least one file is required")
    hints = _parse_json_object(context_hints, "context_hints")
    privacy_data = _parse_json_object(privacy, "privacy")
    if caption and source_connection_id:
        raise HTTPException(status_code=422, detail="Source metadata cannot be submitted as a personal caption")
    try:
        area_ids = [uuid.UUID(value) for value in json.loads(life_area_ids or "[]")]
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="life_area_ids must be a JSON UUID list") from exc
    if not idempotency_key and not source_connection_id:
        duplicate = await _duplicate_capture(session, actor.user, kind, files)
        if duplicate is not None and actor.device is not None \
                and duplicate.device_id != actor.device.id:
            raise HTTPException(
                status_code=409,
                detail="This exact capture already exists; no duplicate was created.",
            )
        if duplicate is not None:
            response.status_code = status.HTTP_200_OK
            detail = await _detail(session, duplicate)
            detail.duplicate = True
            detail.duplicate_of_capture_id = duplicate.id
            detail.processing = {
                **detail.processing,
                "duplicate_message": (
                    "You already photographed this — showing the existing capture "
                    "instead of creating a duplicate."
                ),
            }
            return detail
    capture, created = await _new_capture(
        session,
        actor.user,
        kind=kind,
        captured_at=captured_at,
        timezone=timezone,
        intent=intent,
        context_hints=hints,
        privacy=privacy_data,
        idempotency_key=idempotency_key,
        source_connection_id=source_connection_id,
        device_id=actor.device.id if actor.device else None,
        life_area_ids=area_ids,
        text_content=caption if caption and caption.strip() else None,
    )
    if not created:
        return await _detail(session, capture)
    extension_id = None
    if source_connection_id:
        connection = await session.get(SourceConnection, source_connection_id)
        extension_id = connection.extension_id if connection else None
    try:
        for sequence, upload in enumerate(files):
            attachment = await create_attachment(
                session,
                upload,
                owner_user_id=actor.user.id,
                category=intent,
                source_extension_id=extension_id,
                user_metadata={"capture_id": str(capture.id), "context_hints": hints},
            )
            session.add(
                CaptureArtifact(
                    capture_id=capture.id,
                    file_id=attachment.id,
                    sequence=sequence,
                )
            )
            await copy_context(
                session,
                from_type="capture",
                from_id=capture.id,
                to_type="file_attachment",
                to_id=attachment.id,
            )
            await copy_policy(
                session,
                user_id=actor.user.id,
                from_type="capture",
                from_id=capture.id,
                to_type="file_attachment",
                to_id=attachment.id,
            )
            await _add_artifact_jobs(session, capture, attachment)
    except OSError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=503,
            detail="Capture storage is unavailable; nothing was marked preserved",
        ) from exc
    capture.status = "preserved"
    capture.updated_at = _now()
    session.add(capture)
    from app.services.context import capture_processable

    if capture.text_content and capture_processable(capture):
        await _save_authored_text(request, session, capture, standalone=False)
    else:
        await session.commit()
    detail = await _detail(session, capture)
    for attachment in detail.artifacts:
        await _enqueue_file(request, attachment.id)
    return detail


def processing_summary(
    capture: Capture, jobs: list[ProcessingJob], interpretation: dict | None = None, *,
    pending_review: bool = False, attention_reason: str | None = None,
) -> dict:
    """Original preservation is distinct from optional understanding and actions."""
    def stage(name: str) -> str:
        matching = [job for job in jobs if job.stage == name]
        if not matching:
            return "not_requested"
        return max(matching, key=lambda job: job.created_at).status

    reading = stage("note_reading")
    actions = stage("action_reconciliation")
    extraction = stage("content_extraction")
    enrichment = stage("memory_enrichment")
    classification = capture.classification or {}
    result = classification.get("actions", {})
    # Incremental interpretation reuses the same persisted reading/action records
    # without creating legacy per-note jobs. Present the actual completed work.
    if reading in {"not_requested", "skipped"}:
        reading = classification.get("reading", {}).get("status", reading)
    if reading in {"not_requested", "skipped"} and extraction != "not_requested":
        # Photos, PDFs, and audio are understood by the artifact workflow rather
        # than the note reader. Reporting "not requested" hid real OCR failures.
        reading = extraction
    if extraction in {"failed", "cancelled"}:
        reading = "failed"
    elif enrichment == "skipped" and reading == "completed":
        reading = "completed_partially"
    if interpretation and extraction not in {"failed", "cancelled"}:
        reading = interpretation["status"]
    if actions in {"not_requested", "skipped"}:
        actions = result.get("status", actions)
    if reading == "completed" and (capture.classification or {}).get("reading", {}).get("status") == "unavailable":
        reading = "unavailable"
    if reading in {"pending", "running", "deferred"}:
        actions = "waiting_for_understanding"
    elif reading == "failed":
        actions = "unavailable"
    if result.get("status") == "disabled":
        actions = "disabled"
    elif pending_review or result.get("review_required"):
        actions = "needs_review"
    if (capture.privacy or {}).get("process") is False or (capture.privacy or {}).get("excluded") \
            or (capture.privacy or {}).get("visibility") == "private":
        # Private means preservation only: say so instead of pending forever.
        reading, actions = "disabled", "disabled"
    return {"preservation": "saved", "indexing": stage("text_indexing"),
            **({"understanding_reason": "provider_billing"} if reading == "failed" and interpretation
               and interpretation.get("reason") == "provider_billing" else {}),
            # Explicit needs-attention state: a pending loud-failure Inbox
            # item exists for this capture (unreadable, config, stuck, ...).
            "needs_attention": attention_reason is not None,
            "attention_reason": attention_reason,
            "understanding": reading, "actions": actions,
            "extraction": extraction, "enrichment": enrichment,
            "action_result": (capture.classification or {}).get("actions", {})}


@router.get("/captures", response_model=list[dict[str, Any]])
async def list_captures(
    limit: int = 50,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> list[dict[str, Any]]:
    captures = list((await session.execute(select(Capture).where(Capture.user_id == actor.user.id)
        .order_by(col(Capture.created_at).desc()).limit(min(max(limit, 1), 500)))).scalars())
    jobs = list((await session.execute(select(ProcessingJob).where(
        ProcessingJob.capture_id.in_([capture.id for capture in captures]),
    ))).scalars()) if captures else []
    from app.services.capture_failures import pending_failures
    from app.services.capture_progress import interpretation_progress, pending_obligations

    progress = await interpretation_progress(session, captures)
    pending = await pending_obligations(session, captures)
    failures = await pending_failures(session, [capture.id for capture in captures])
    return [{**capture.model_dump(), "processing": processing_summary(
        capture, [job for job in jobs if job.capture_id == capture.id],
        progress.get(capture.id), pending_review=capture.id in pending,
        attention_reason=((failures[capture.id].payload or {}).get("reason")
                          if capture.id in failures else None),
    )} for capture in captures]


class ClipCaptureCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=200)
    text: str = Field(min_length=1, max_length=20000)
    url: str | None = Field(default=None, max_length=2000)
    source_app: str | None = Field(default=None, max_length=120)
    # FO: which account/calendar/device/session this clip arrived
    # through and whether that context is shared. Adapters that
    # know (household mailbox, family calendar, shared media
    # account) must send it; absence keeps DH cue-less-is-owner's.
    provenance: dict | None = None
    captured_at: datetime | None = None
    timezone: str = Field(default="UTC", max_length=100)
    life_area_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    privacy: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=200)


class BriefVisibilityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suppress_from_brief: bool


@router.post("/captures/clip", response_model=CaptureDetail, status_code=status.HTTP_201_CREATED)
async def create_clip_capture(
    request: Request,
    body: ClipCaptureCreate,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    """Save a clipped excerpt (e.g. from MS Teams, browser, or shortcut) with full attribution."""
    hints: dict[str, Any] = {"source": "clip"}
    if body.url:
        hints["source_url"] = body.url.strip()
    if body.source_app:
        hints["source_app"] = body.source_app.strip()
    if body.title:
        hints["source_title"] = body.title.strip()
    capture, created = await _new_capture(
        session,
        actor.user,
        kind="note",
        captured_at=body.captured_at or _now(),
        timezone=body.timezone,
        intent=(body.title.strip() if body.title else (body.source_app.strip() if body.source_app else "Clip")),
        context_hints={k: v for k, v in hints.items() if k != "source"},
        server_hints={"source": "clip"},
        privacy=body.privacy,
        idempotency_key=body.idempotency_key,
        source_connection_id=None,
        device_id=actor.device.id if actor.device else None,
        life_area_ids=body.life_area_ids,
        text_content=body.text,
        provenance=body.provenance,
    )
    from app.services.context import capture_processable

    if created and not capture_processable(capture):
        capture.status = "cancelled" if (capture.privacy or {}).get("excluded") else "preserved"
        session.add(capture)
        await session.commit()
        return await _detail(session, capture)
    if created:
        await _save_authored_text(request, session, capture, standalone=True)
    return await _detail(session, capture)


@router.patch("/captures/{capture_id}/brief-visibility", response_model=CaptureDetail)
async def update_capture_brief_visibility(
    capture_id: uuid.UUID,
    body: BriefVisibilityUpdate,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    """Mute or unmute a capture from ambient briefs without deleting or hiding it from search.

    A device key may only mute its own capture (tightening); unmuting
    is owner-only.
    """
    if actor.device is not None and not body.suppress_from_brief:
        raise HTTPException(status_code=403, detail="Device keys cannot unmute captures from briefs.")
    capture = await _capture_for_actor(
        session, capture_id, actor, device_may_continue=True)
    capture.privacy = {**(capture.privacy or {}), "suppress_from_brief": body.suppress_from_brief}
    capture.updated_at = _now()
    session.add(capture)
    await session.commit()
    return await _detail(session, capture)


class AttributionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_kind: Literal["owner", "other", "unknown"] | None = None
    actor_label: str | None = Field(default=None, max_length=200)
    subject_kind: Literal["self", "other", "unknown"] | None = None
    subject_label: str | None = Field(default=None, max_length=200)
    subject_id: uuid.UUID | None = None
    # FJ: type-the-name / consequence ack when claiming a capture
    # addressed to someone other than the account name.
    claim_confirmation: str | None = Field(default=None, max_length=500)
    learn_alias: bool = True


@router.patch("/captures/{capture_id}/attribution", response_model=CaptureDetail)
async def update_capture_attribution(
    capture_id: uuid.UUID,
    body: AttributionUpdate,
    session: AsyncSession = Depends(get_session),
    # Owner-only (impl-g capture-only split): attribution correction can
    # un-quarantine a capture, so a device key must never do it.
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> CaptureDetail:
    """Correct who a capture is from/about; the correction sticks.

    One-tap ratification for shared-device ambiguity ("these look like
    someone else — yours?"): explicit owner correction outranks any
    inferred attribution and re-scopes brief/inference quarantine.
    """
    capture = await _owned_capture(session, capture_id, actor.user)
    _proposal = (capture.context_hints or {}).get(
        "attribution_proposal") or {}
    guessed_label = str(_proposal.get("guessed_label") or "").strip() \
        if _proposal.get("reason") in {"textual_cue", "pre_bx_backfill"} \
        else ""
    updates = body.model_dump(exclude_unset=True)
    claim_confirmation = updates.pop("claim_confirmation", None)
    learn_alias = updates.pop("learn_alias", True)
    # GM: every update that would take a held capture out of
    # quarantine goes through the one gated door
    # (batch_correct: claim friction, resting hard-block,
    # scoped alias/trust, decision ledger, undo). Pre-GM only
    # textual-cue named and cue-less shared captures routed
    # there; an unprovenanced / shared_source / legacy pile,
    # or any pile with a subject_id partition move attached,
    # flipped actor_kind=owner by direct setattr with no ack
    # at all -- a completion door around resting. Safe exits
    # (other/unknown, still-quarantined states) stay direct.
    from app.services.shared_device import capture_quarantined

    _effective_actor = updates.get("actor_kind") or capture.actor_kind
    _effective_subject = updates.get("subject_kind") \
        or capture.subject_kind
    _effective_subject_id = updates.get(
        "subject_id", capture.subject_id)
    _held = bool(_proposal) or capture_quarantined(capture)
    _would_release = _effective_actor == "owner" and (
        (_effective_subject or "self") == "self"
        or _effective_subject_id is not None)
    if _held and _would_release:
        from app.services.shared_device import batch_correct

        try:
            await batch_correct(
                session, actor.user.id, [capture.id],
                actor_kind="owner",
                subject_kind=_effective_subject
                if _effective_subject in {"self", "other",
                                          "unknown"} else "self",
                subject_label=updates.get("subject_label"),
                claim_confirmation=claim_confirmation,
                learn_alias=learn_alias,
                releases_quarantine=True)
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail=str(exc)) from None
        if "subject_id" in updates:
            from app.services.subjects import assign_row

            try:
                await assign_row(
                    session, owner_user_id=actor.user.id,
                    target_type="capture", target_id=capture.id,
                    subject_id=updates["subject_id"])
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail=str(exc)) from exc
        await session.refresh(capture)
        return await _detail(session, capture)
    if "subject_id" in updates:
        # Moving partitions goes through the wall service so search
        # projections follow and consent is checked.
        from app.services.subjects import assign_row

        try:
            await assign_row(
                session, owner_user_id=actor.user.id, target_type="capture",
                target_id=capture.id, subject_id=updates.pop("subject_id"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await session.refresh(capture)
    for key, value in updates.items():
        if value is not None:
            setattr(capture, key, value)
    capture.attribution_source = "explicit"
    capture.attribution_confidence = 1.0
    capture.updated_at = _now()
    session.add(capture)
    # Integration-14: an explicit correction holds/restores linked
    # commitments (pushes cancelled) and pending digest cards to
    # match, so brief/push/digest never name quarantined work.
    from app.services.shared_device import (
        forget_owner_label,
        sync_capture_surfaces,
    )

    # Confirming it is someone else's forgets any alias learned for
    # that name. Derived rows follow either way.
    if capture.actor_kind == "other":
        await forget_owner_label(
            session, actor.user.id, capture.actor_label or guessed_label)
    await sync_capture_surfaces(session, capture, force_hold=True)
    from app.services.subjects import retag_derived_for_source

    await retag_derived_for_source(
        session, owner_user_id=actor.user.id,
        source_type="capture", source_id=capture.id)
    await session.commit()
    return await _detail(session, capture)


@router.get("/captures/{capture_id}", response_model=CaptureDetail)
async def get_capture(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> CaptureDetail:
    capture = await _owned_capture(session, capture_id, actor.user)
    await refresh_capture_status(session, capture.id)
    return await _detail(session, capture)


@router.get("/captures/{capture_id}/export")
async def export_capture(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> StreamingResponse:
    capture = await _owned_capture(session, capture_id, actor.user)
    detail = await _detail(session, capture)
    links = list(
        (
            await session.execute(
                select(CaptureArtifact)
                .where(CaptureArtifact.capture_id == capture.id)
                .order_by(CaptureArtifact.sequence)
            )
        ).scalars().all()
    )
    chunks = list(
        (
            await session.execute(
                select(ContentChunk)
                .where(ContentChunk.file_id.in_([item.id for item in detail.artifacts]))
                .order_by(ContentChunk.file_id, ContentChunk.sequence)
            )
        ).scalars().all()
    ) if detail.artifacts else []
    manifest = {
        "export_version": 1,
        "exported_at": _now(),
        "capture": detail.capture,
        "artifacts": detail.artifacts,
        "capture_artifact_links": links,
        "content_chunks": chunks,
        "processing_jobs": detail.jobs,
    }
    archive = BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr(
            "manifest.json",
            json.dumps(jsonable_encoder(manifest), indent=2, sort_keys=True),
        )
        for index, attachment in enumerate(detail.artifacts):
            source = (UPLOAD_DIR / attachment.stored_path).resolve()
            storage_root = UPLOAD_DIR.resolve()
            if source.is_file() and source.is_relative_to(storage_root):
                safe_name = Path(attachment.filename).name or f"artifact-{attachment.id}"
                output.write(source, f"originals/{index:03d}-{attachment.id}-{safe_name}")
    archive.seek(0)
    headers = {"Content-Disposition": f'attachment; filename="lifelog-capture-{capture.id}.zip"'}
    return StreamingResponse(archive, media_type="application/zip", headers=headers)


@router.patch("/captures/{capture_id}/privacy", response_model=CaptureDetail)
async def update_capture_privacy(
    capture_id: uuid.UUID,
    body: CapturePrivacyUpdate,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    from app.core.lifecycle_lock import lock_memory

    if actor.device is not None:
        # Capture-only device keys may tighten privacy on their own
        # captures (exclude / stop processing / make private) but can
        # never widen: no global/selected visibility, no re-enabling
        # processing, no un-excluding, no retention/area changes.
        widening = (
            body.visibility in {"global", "selected_areas"}
            or body.process is True or body.excluded is False
            or body.keep_local is False or body.retention_days is not None
            or body.allowed_area_ids is not None
        )
        tightening = (
            body.visibility == "private" or body.process is False
            or body.excluded is True or body.keep_local is True
        )
        if widening or not tightening:
            raise HTTPException(
                status_code=403,
                detail="Device keys can only tighten privacy on their own captures, never widen it.",
            )
    await lock_memory(session, actor.user.id)
    capture = await _capture_for_actor(
        session, capture_id, actor, device_may_continue=True)
    for area_id in body.allowed_area_ids or []:
        if await get_owned_area(session, area_id, actor.user.id) is None:
            raise HTTPException(status_code=400, detail=f"Unknown Life Area: {area_id}")
    changes = body.model_dump(exclude_unset=True, exclude_none=True, mode="json")
    capture.privacy = {**(capture.privacy or {}), **changes}
    capture.updated_at = _now()
    session.add(capture)
    stop_processing = body.process is False or body.excluded is True
    if body.visibility is not None or body.allowed_area_ids is not None or stop_processing:
        from app.services.memory_dependencies import rescope_privacy

        # A privacy change is not a source withdrawal: pending/accepted
        # obligations are preserved and re-scoped, never silently
        # dismissed, and an unread capture is re-queued in its new scope.
        visibility = "private" if stop_processing else capture.privacy.get("visibility") or "global"
        await rescope_privacy(
            session, actor.user.id, "capture", capture.id,
            visibility=visibility,
            allowed_area_ids=capture.privacy.get("allowed_area_ids") or [],
        )
        if capture.text_content and not stop_processing:
            await upsert_search_document(session, source_type="capture", source_id=capture.id,
                title=capture.intent or "Note", content=capture.text_content, occurred_at=capture.captured_at,
                metadata={"owner_user_id": str(actor.user.id)})
    if stop_processing:
        await session.execute(
            update(ProcessingJob)
            .where(
                ProcessingJob.capture_id == capture.id,
                ProcessingJob.status.in_(["pending", "running"]),
            )
            .values(status="cancelled", completed_at=_now(), updated_at=_now())
        )
    if body.excluded is True:
        from app.services.capture_privacy import exclude_capture_intake

        await exclude_capture_intake(session, capture)
        capture.status = "cancelled"
        file_ids = list(
            (
                await session.execute(
                    select(CaptureArtifact.file_id).where(CaptureArtifact.capture_id == capture.id)
                )
            ).scalars().all()
        )
        chunk_ids = list(
            (
                await session.execute(select(ContentChunk.id).where(ContentChunk.file_id.in_(file_ids)))
            ).scalars().all()
        ) if file_ids else []
        source_ids = [capture.id, *chunk_ids]
        await session.execute(
            update(SearchDocument)
            .where(SearchDocument.owner_user_id == actor.user.id, SearchDocument.source_id.in_(source_ids))
            .values(is_superseded=True)
        )
        for observer in capture_hooks.observers:
            await observer.changed(session, capture)
        await session.execute(
            update(ReviewItem)
            .where(
                ReviewItem.user_id == actor.user.id,
                ReviewItem.capture_id == capture.id,
                ReviewItem.status == "pending",
            )
            .values(status="dismissed", decided_at=_now(), updated_at=_now())
        )
        await set_policy(
            session,
            actor.user.id,
            "capture",
            capture.id,
            visibility="private",
            sensitivity="excluded",
            reason="User excluded this capture from processing and recall",
        )
    await session.commit()
    return await _detail(session, capture)


@router.delete("/captures/{capture_id}")
async def delete_capture_everywhere(
    capture_id: uuid.UUID,
    cascade_commitments: bool = False,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> dict:
    """Delete a capture and report exactly what happened to its work.

    Accepted commitments sourced from the capture are preserved/detached
    by default — deleting a photo must not silently delete accepted work.
    ``?cascade_commitments=true`` is the explicit full-forget route that
    deletes them too. Never a bare 204: counts and ids come back.
    """
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, actor.user.id)
    capture = await _owned_capture(session, capture_id, actor.user)
    from app.services.capture_privacy import erase_capture

    stored_paths, report = await erase_capture(
        session,
        capture=capture,
        owner_user_id=actor.user.id,
        cascade_commitments=cascade_commitments,
    )
    from app.services.workflows import cleanup_file, queue_file_cleanup

    events = [await queue_file_cleanup(session, path, UPLOAD_DIR, UPLOAD_SESSION_DIR) for path in stored_paths]
    await session.commit()
    # The committed outbox survives a crash or filesystem error here. No live
    # original is moved before the database transaction commits.
    for event in events:
        try:
            await cleanup_file(session, event)
            await session.commit()
        except OSError:
            await session.rollback()
            logger.exception("Physical erasure deferred to durable cleanup")
    return report


@router.post("/captures/{capture_id}/retry", response_model=CaptureDetail)
async def retry_capture_processing(
    capture_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> CaptureDetail:
    capture = await _owned_capture(session, capture_id, actor.user)
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, actor.user.id)
    detail = await _detail(session, capture)
    # A loud reading failure (unreadable, no model, stuck) needs the artifact
    # re-read, not a reinterpretation of the same unreadable evidence.
    reread = bool(detail.artifacts) and detail.processing.get("attention_reason") in {
        "unreadable", "low_quality", "model_not_configured", "stuck",
        "extraction_failed", "timeout", "provider_unavailable", "budget_reached",
        "enrichment_unavailable",
    }
    if not reread and detail.processing.get("understanding") in {"failed", "incomplete"} and not any(
        job.stage == "content_extraction" and job.status == "failed" for job in detail.jobs
    ):
        from app.core.config import settings
        from app.models.evidence import EvidenceDocument
        from app.services.context import capture_processable
        from app.services.incremental import queue_mature_scopes, request_reconsideration

        if settings.INCREMENTAL_INTELLIGENCE_ENABLED:
            if not capture_processable(capture):
                raise HTTPException(status_code=409, detail="This capture does not allow processing")
            sources = [("capture", capture.id)] if capture.text_content else []
            documents = (await session.execute(select(EvidenceDocument).join(
                CaptureArtifact, CaptureArtifact.file_id == EvidenceDocument.source_file_id,
            ).where(
                CaptureArtifact.capture_id == capture.id,
                EvidenceDocument.capture_id == capture.id,
                EvidenceDocument.owner_user_id == actor.user.id,
                EvidenceDocument.is_superseded == False,
                EvidenceDocument.parser != "core.document_context",
            ).order_by(CaptureArtifact.sequence))).scalars().unique().all()
            sources.extend(("evidence_document", document.id) for document in documents)
            if sources:
                try:
                    await request_reconsideration(session, owner=actor.user.id, area=None, sources=sources,
                        mode="incremental", request_key=f"capture-retry:{capture.id}:{uuid.uuid4()}")
                except ValueError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                await queue_mature_scopes(session)
                await session.commit()
                return await _detail(session, capture)
    # All retry paths record durable outbox intent in the transaction; a
    # live worker-pool connection is only a dispatch nudge, never a
    # precondition for accepting the retry.
    pool = getattr(request.app.state, "arq_pool", None)
    if capture.kind == "note":
        from app.services.context import capture_processable
        from app.services.note_reading import ensure_note_reading_job

        if not capture_processable(capture):
            raise HTTPException(status_code=409, detail="This note does not allow processing")
        failed = [job for job in detail.jobs if job.stage == "action_reconciliation" and job.status == "failed"]
        if failed:
            from app.services.workflows import queue_processing_job

            for job in failed:
                job = await start_job(session, target_type=job.target_type, target_id=job.target_id,
                                      capture_id=capture.id, stage=job.stage, processor=job.processor,
                                      input_version=job.input_version)
                await queue_processing_job(session, job)
        else:
            await ensure_note_reading_job(session, capture)
        await session.commit()
        return await _detail(session, capture)
    if not detail.artifacts:
        raise HTTPException(status_code=409, detail="Capture has no artifact processing to retry")
    from app.services.capture_failures import retry_artifact_processing

    try:
        await retry_artifact_processing(session, capture)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    if pool is not None:
        try:
            await pool.enqueue_job("task_dispatch_workflow_outbox")
        except Exception:
            pass  # durable outbox intent already committed
    return await _detail(session, capture)


@router.post("/captures/{capture_id}/manual-obligations")
async def add_manual_obligations(
    capture_id: uuid.UUID,
    body: ManualObligationsCreate,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> dict:
    """Type obligations in by hand for a capture LifeLog could not read."""
    capture = await _owned_capture(session, capture_id, actor.user)
    from app.core.lifecycle_lock import lock_memory
    from app.services.capture_failures import add_manual_obligations as add_obligations
    from app.services.capture_failures import resolve_capture_failure

    await lock_memory(session, actor.user.id)
    try:
        results = await add_obligations(
            session, capture, [entry.model_dump(exclude_none=True) for entry in body.obligations],
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if body.resolve_attention:
        await resolve_capture_failure(session, capture.id, resolved_by="manual_entry")
    await session.commit()
    return {
        "capture_id": str(capture.id),
        "obligations": [
            {
                "id": str(result["commitment"].id),
                "title": result["commitment"].title,
                "status": result["commitment"].status,
                "due_date": (result["commitment"].data or {}).get("due_date"),
                "due_at": result["commitment"].due_at.isoformat()
                if result["commitment"].due_at else None,
                "created": result["created"],
            }
            for result in results
        ],
    }


@router.post("/captures/{capture_id}/classification", response_model=CaptureDetail)
async def review_capture_classification(
    capture_id: uuid.UUID,
    body: ClassificationReview,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> CaptureDetail:
    capture = await _owned_capture(session, capture_id, actor.user)
    if not capture.classification:
        raise HTTPException(status_code=409, detail="Capture has not been classified")
    capture.classification = {
        **capture.classification,
        "label": body.label,
        "confidence": 1.0,
        "needs_review": False,
        "source": "user_confirmation",
    }
    capture.updated_at = _now()
    session.add(capture)
    review_item = (
        (
            await session.execute(
                select(ReviewItem).where(
                    ReviewItem.user_id == actor.user.id,
                    ReviewItem.source_type == "capture_classification",
                    ReviewItem.source_id == capture.id,
                    ReviewItem.status == "pending",
                )
            )
        )
        .scalars()
        .first()
    )
    if review_item is not None:
        review_item.status = "accepted"
        review_item.decided_at = _now()
        review_item.updated_at = _now()
        session.add(review_item)
    await refresh_capture_status(session, capture.id)
    await session.commit()
    return await _detail(session, capture)


@router.post("/captures/{capture_id}/cancel", response_model=CaptureDetail)
async def cancel_capture(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_owner_capture_actor),
) -> CaptureDetail:
    capture = await _owned_capture(session, capture_id, actor.user)
    capture.status = "cancelled"
    capture.updated_at = _now()
    session.add(capture)
    jobs = (
        (
            await session.execute(
                select(ProcessingJob).where(
                    ProcessingJob.capture_id == capture.id,
                    ProcessingJob.status.in_(("pending", "running")),
                )
            )
        )
        .scalars()
        .all()
    )
    for job in jobs:
        job.status = "cancelled"
        job.error_type = "UserCancelled"
        job.error_message = "Capture cancelled by user"
        job.completed_at = _now()
        job.updated_at = _now()
        session.add(job)
    uploads = (
        (
            await session.execute(
                select(UploadSession).where(
                    UploadSession.capture_id == capture.id,
                    UploadSession.status.in_(("pending", "uploading")),
                )
            )
        )
        .scalars()
        .all()
    )
    for upload in uploads:
        upload.status = "cancelled"
        upload.updated_at = _now()
        session.add(upload)
        Path(upload.temp_path).unlink(missing_ok=True)
    await session.commit()
    return await _detail(session, capture)


@router.post(
    "/captures/{capture_id}/uploads",
    response_model=UploadSessionOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_upload_session(
    capture_id: uuid.UUID,
    body: UploadSessionCreate,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> UploadSession:
    await _capture_for_actor(session, capture_id, actor, device_may_continue=True)
    max_bytes = settings.MAX_ARTIFACT_SIZE_MB * 1024 * 1024
    if body.total_bytes > max_bytes:
        raise HTTPException(status_code=413, detail=f"Upload exceeds {settings.MAX_ARTIFACT_SIZE_MB} MB")
    upload_id = uuid.uuid4()
    temp_path = UPLOAD_SESSION_DIR / f"{upload_id}.part"
    try:
        UPLOAD_SESSION_DIR.mkdir(parents=True, exist_ok=True)
        temp_path.touch(exist_ok=False)
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Upload staging storage is unavailable") from exc
    upload = UploadSession(
        id=upload_id,
        capture_id=capture_id,
        filename=body.filename,
        mime_type=body.mime_type,
        total_bytes=body.total_bytes,
        role=body.role,
        sequence=body.sequence,
        occurred_at=_normalize_dt(body.occurred_at) if body.occurred_at else None,
        offset_ms=body.offset_ms,
        metadata_=body.metadata,
        temp_path=str(temp_path),
        expires_at=_now() + timedelta(hours=settings.UPLOAD_SESSION_TTL_HOURS),
    )
    session.add(upload)
    await session.commit()
    await session.refresh(upload)
    return upload


@router.put("/captures/{capture_id}/uploads/{upload_id}", response_model=UploadSessionOut)
async def append_upload_chunk(
    capture_id: uuid.UUID,
    upload_id: uuid.UUID,
    request: Request,
    upload_offset: Annotated[int, Header(alias="Upload-Offset", ge=0)],
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> UploadSession:
    await _capture_for_actor(session, capture_id, actor, device_may_continue=True)
    upload = (
        (await session.execute(select(UploadSession).where(UploadSession.id == upload_id).with_for_update()))
        .scalars()
        .first()
    )
    if upload is None or upload.capture_id != capture_id:
        raise HTTPException(status_code=404, detail="Upload session not found")
    if upload.status in ("complete", "cancelled", "expired"):
        raise HTTPException(status_code=409, detail=f"Upload is {upload.status}")
    if upload.expires_at < _now():
        upload.status = "expired"
        session.add(upload)
        await session.commit()
        raise HTTPException(status_code=410, detail="Upload session expired")
    if upload_offset != upload.received_bytes:
        raise HTTPException(
            status_code=409,
            detail={"message": "Upload offset mismatch", "expected_offset": upload.received_bytes},
        )
    chunk = await request.body()
    if not chunk:
        raise HTTPException(status_code=400, detail="Chunk is empty")
    if upload.received_bytes + len(chunk) > upload.total_bytes:
        raise HTTPException(status_code=413, detail="Chunk exceeds declared upload size")
    try:
        with open(upload.temp_path, "ab") as stream:
            stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Upload staging storage is unavailable") from exc
    upload.received_bytes += len(chunk)
    upload.status = "uploading"
    upload.updated_at = _now()
    session.add(upload)
    await session.commit()
    await session.refresh(upload)
    return upload


@router.get("/captures/{capture_id}/uploads/{upload_id}", response_model=UploadSessionOut)
async def get_upload_session(
    capture_id: uuid.UUID,
    upload_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> UploadSession:
    await _capture_for_actor(session, capture_id, actor, device_may_continue=True)
    upload = await session.get(UploadSession, upload_id)
    if upload is None or upload.capture_id != capture_id:
        raise HTTPException(status_code=404, detail="Upload session not found")
    return upload


@router.delete("/captures/{capture_id}/uploads/{upload_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_upload_session(
    capture_id: uuid.UUID,
    upload_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> None:
    await _capture_for_actor(session, capture_id, actor, device_may_continue=True)
    upload = await session.get(UploadSession, upload_id)
    if upload is None or upload.capture_id != capture_id:
        raise HTTPException(status_code=404, detail="Upload session not found")
    if upload.status == "complete":
        raise HTTPException(status_code=409, detail="Completed uploads cannot be cancelled")
    upload.status = "cancelled"
    upload.updated_at = _now()
    session.add(upload)
    await session.commit()
    Path(upload.temp_path).unlink(missing_ok=True)


@router.post("/captures/{capture_id}/uploads/{upload_id}/complete", response_model=CaptureDetail)
async def complete_upload(
    capture_id: uuid.UUID,
    upload_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    capture = await _capture_for_actor(session, capture_id, actor, device_may_continue=True)
    capture = (await session.execute(select(Capture).where(Capture.id == capture.id).with_for_update())).scalar_one()
    upload = (
        (await session.execute(select(UploadSession).where(UploadSession.id == upload_id).with_for_update()))
        .scalars()
        .first()
    )
    if upload is None or upload.capture_id != capture_id:
        raise HTTPException(status_code=404, detail="Upload session not found")
    if upload.status == "complete":
        raise HTTPException(status_code=409, detail="Upload is already complete")
    if upload.status in ("cancelled", "expired", "failed"):
        raise HTTPException(status_code=409, detail=f"Upload is {upload.status}")
    if upload.received_bytes != upload.total_bytes:
        raise HTTPException(
            status_code=409,
            detail={"message": "Upload is incomplete", "received_bytes": upload.received_bytes},
        )
    connection = await _validate_connection(session, capture.source_connection_id, actor.user)
    try:
        with open(upload.temp_path, "rb") as stream:
            file = UploadFile(
                file=stream,
                filename=upload.filename,
                headers=Headers({"content-type": upload.mime_type}),
            )
            attachment = await create_attachment(
                session,
                file,
                owner_user_id=actor.user.id,
                source_extension_id=connection.extension_id if connection else None,
                user_metadata={
                    "capture_id": str(capture.id),
                    "context_hints": capture.context_hints,
                    "bundle_item": upload.metadata_,
                    "bundle_offset_ms": upload.offset_ms,
                    "bundle_role": upload.role,
                },
            )
    except OSError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=503,
            detail="Capture storage is unavailable; upload remains retryable",
        ) from exc
    upload.status = "complete"
    upload.content_hash = attachment.content_hash
    upload.updated_at = _now()
    session.add(upload)
    current_sequence = (
        await session.execute(
            select(func.max(CaptureArtifact.sequence)).where(CaptureArtifact.capture_id == capture.id)
        )
    ).scalar_one()
    next_sequence = (current_sequence if current_sequence is not None else -1) + 1
    session.add(
        CaptureArtifact(
            capture_id=capture.id,
            file_id=attachment.id,
            role=upload.role,
            sequence=upload.sequence if upload.sequence is not None else next_sequence,
            occurred_at=upload.occurred_at,
            offset_ms=upload.offset_ms,
            metadata_=upload.metadata_,
        )
    )
    await copy_context(
        session,
        from_type="capture",
        from_id=capture.id,
        to_type="file_attachment",
        to_id=attachment.id,
    )
    await copy_policy(
        session,
        user_id=actor.user.id,
        from_type="capture",
        from_id=capture.id,
        to_type="file_attachment",
        to_id=attachment.id,
    )
    await _add_artifact_jobs(session, capture, attachment)
    capture.status = "preserved"
    capture.updated_at = _now()
    session.add(capture)
    await session.commit()
    Path(upload.temp_path).unlink(missing_ok=True)
    await _enqueue_file(request, attachment.id)
    return await _detail(session, capture)
