import hashlib
import json
import os
import shutil
import tempfile
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile, status
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select
from starlette.datastructures import Headers
from starlette.responses import StreamingResponse

from app.core.config import settings
from app.core.database import get_session
from app.core.dependencies import CaptureActor, get_capture_actor
from app.core.files import UPLOAD_DIR, create_attachment
from app.core.logger import get_logger
from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact, CaptureTombstone, ProcessingJob, UploadSession
from app.models.context import ReviewItem
from app.models.files import ContentChunk, FileAttachment
from app.models.retrieval import SearchDocument
from app.models.school import ClassMeeting
from app.models.sources import SourceConnection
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


class CaptureDetail(BaseModel):
    capture: Capture
    artifacts: list[FileAttachment]
    jobs: list[ProcessingJob]


async def _owned_capture(session: AsyncSession, capture_id: uuid.UUID, user: User) -> Capture:
    capture = await session.get(Capture, capture_id)
    if capture is None or capture.user_id != user.id:
        raise HTTPException(status_code=404, detail="Capture not found")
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
    return CaptureDetail(capture=capture, artifacts=files, jobs=list(jobs))


async def _enqueue_file(request: Request, file_id: uuid.UUID) -> None:
    """Compatibility nudge; durable dispatch is recorded in the transaction."""
    pool = getattr(request.app.state, "arq_pool", None)
    if pool is not None:
        await pool.enqueue_job("task_dispatch_workflow_outbox")


async def _add_artifact_jobs(
    session: AsyncSession,
    capture: Capture,
    attachment: FileAttachment,
) -> None:
    extraction = ProcessingJob(
        capture_id=capture.id,
        target_type="file_attachment",
        target_id=attachment.id,
        stage="content_extraction",
        processor="core.artifact",
        input_version=attachment.processing_version,
    )
    session.add(extraction)
    await session.flush()
    classification = ProcessingJob(
        capture_id=capture.id,
        target_type="file_attachment",
        target_id=attachment.id,
        stage="classification",
        processor="core.artifact_classifier",
        input_version=attachment.processing_version,
        dependency_job_ids=[str(extraction.id)],
    )
    session.add(classification)
    await session.flush()
    enrichment = ProcessingJob(
        capture_id=capture.id,
        target_type="file_attachment",
        target_id=attachment.id,
        stage="memory_enrichment",
        processor="core.artifact_memory",
        input_version=attachment.processing_version,
        dependency_job_ids=[str(classification.id)],
    )
    session.add(enrichment)
    await session.flush()
    await queue_processing_job(session, extraction)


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
) -> tuple[Capture, bool]:
    await _validate_connection(session, source_connection_id, user)
    school_course = None
    school_meeting = None
    course_id_value = context_hints.get("course_section_id")
    meeting_id_value = context_hints.get("class_meeting_id")
    try:
        if course_id_value:
            from app.services.school import owned_course

            school_course = await owned_course(session, uuid.UUID(str(course_id_value)), user.id)
            if school_course is None:
                raise HTTPException(status_code=400, detail="Unknown School course")
        if meeting_id_value:
            from app.models.school import ClassMeeting

            school_meeting = await session.get(ClassMeeting, uuid.UUID(str(meeting_id_value)))
            if school_meeting is None or school_meeting.owner_user_id != user.id:
                raise HTTPException(status_code=400, detail="Unknown School class meeting")
            if school_course is not None and school_meeting.course_section_id != school_course.id:
                raise HTTPException(status_code=400, detail="School class meeting does not match the course")
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="School context IDs must be UUIDs") from exc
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
            if text_content is not None and existing.text_content != text_content:
                raise HTTPException(status_code=409, detail="Idempotency key belongs to different original text")
            return existing, False
    capture = Capture(
        user_id=user.id,
        device_id=device_id,
        kind=kind,
        captured_at=_normalize_dt(captured_at),
        timezone=timezone,
        intent=intent,
        context_hints=context_hints,
        privacy=privacy,
        idempotency_key=idempotency_key,
        source_connection_id=source_connection_id,
        text_content=text_content,
    )
    session.add(capture)
    await session.flush()
    if school_meeting is not None:
        if school_meeting.capture_id is not None and school_meeting.capture_id != capture.id:
            raise HTTPException(status_code=409, detail="School class meeting already has a capture")
        school_meeting.capture_id = capture.id
        school_meeting.actual_start_at = school_meeting.actual_start_at or capture.captured_at
        if school_meeting.status == "scheduled":
            school_meeting.status = "recording"
        school_meeting.updated_at = _now()
        session.add(school_meeting)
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
    return capture, True


@router.post("/input", response_model=CaptureDetail, status_code=status.HTTP_201_CREATED)
@router.post("/captures/notes", response_model=CaptureDetail, status_code=status.HTTP_201_CREATED)
async def create_note_capture(
    body: NoteCaptureCreate,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    capture, created = await _new_capture(
        session,
        actor.user,
        kind="note",
        captured_at=body.captured_at,
        timezone=body.timezone,
        intent=body.intent,
        context_hints=body.context_hints,
        privacy=body.privacy,
        idempotency_key=body.idempotency_key,
        source_connection_id=body.source_connection_id,
        device_id=actor.device.id if actor.device else None,
        life_area_ids=body.life_area_ids,
        text_content=body.text,
    )
    if created and (
        (capture.privacy or {}).get("excluded") or (capture.privacy or {}).get("process") is False
    ):
        capture.status = "cancelled" if (capture.privacy or {}).get("excluded") else "preserved"
        session.add(capture)
        await session.commit()
        return await _detail(session, capture)
    if created:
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
            title=body.intent or "Note",
            content=body.text,
            occurred_at=capture.captured_at,
            metadata={
                "kind": "note",
                "context_hints": body.context_hints,
                "owner_user_id": str(actor.user.id),
            },
        )
        await complete_job(session, job, output_refs={"search_document": str(capture.id)})
        capture.status = "ready"
        capture.updated_at = _now()
        session.add(capture)
        intake_job = await start_job(
            session, target_type="capture", target_id=capture.id, capture_id=capture.id,
            stage="quick_intake", processor="core.quick_intake",
        )
        intake_job.status, intake_job.attempts = "pending", 0
        await queue_processing_job(session, intake_job)
        claimed = await claim_processing_job(session, intake_job.id)
        # The original, retry request and lease commit together. A crash at any
        # later point leaves recoverable work without requiring another input.
        await session.commit()
        from app.services.intake import interpret_quick_note

        if claimed is None:
            return await _detail(session, capture)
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
    return await _detail(session, capture)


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
        context_hints=body.context_hints,
        privacy=body.privacy,
        idempotency_key=body.idempotency_key,
        source_connection_id=body.source_connection_id,
        device_id=actor.device.id if actor.device else None,
        life_area_ids=body.life_area_ids,
    )
    if created:
        await session.commit()
    return await _detail(session, capture)


@router.post("/captures", response_model=CaptureDetail, status_code=status.HTTP_201_CREATED)
async def create_capture(
    request: Request,
    kind: Annotated[Literal["photo", "audio", "video", "file", "scan", "note"], Form()],
    captured_at: Annotated[datetime, Form()],
    files: Annotated[list[UploadFile], File()],
    timezone: Annotated[str | None, Form()] = None,
    intent: Annotated[str | None, Form()] = None,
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
    try:
        area_ids = [uuid.UUID(value) for value in json.loads(life_area_ids or "[]")]
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="life_area_ids must be a JSON UUID list") from exc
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
    await session.commit()
    detail = await _detail(session, capture)
    for attachment in detail.artifacts:
        await _enqueue_file(request, attachment.id)
    return detail


@router.get("/captures", response_model=list[Capture])
async def list_captures(
    limit: int = 50,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> list[Capture]:
    return list(
        (
            await session.execute(
                select(Capture)
                .where(Capture.user_id == actor.user.id)
                .order_by(col(Capture.created_at).desc())
                .limit(min(max(limit, 1), 500))
            )
        )
        .scalars()
        .all()
    )


@router.get("/captures/{capture_id}", response_model=CaptureDetail)
async def get_capture(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    capture = await _owned_capture(session, capture_id, actor.user)
    await refresh_capture_status(session, capture.id)
    return await _detail(session, capture)


@router.get("/captures/{capture_id}/export")
async def export_capture(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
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
    capture = await _owned_capture(session, capture_id, actor.user)
    changes = body.model_dump(exclude_unset=True)
    capture.privacy = {**(capture.privacy or {}), **changes}
    capture.updated_at = _now()
    session.add(capture)
    stop_processing = body.process is False or body.excluded is True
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
        meeting = (
            await session.execute(
                select(ClassMeeting).where(
                    ClassMeeting.owner_user_id == actor.user.id,
                    ClassMeeting.capture_id == capture.id,
                )
            )
        ).scalars().first()
        if meeting is not None and meeting.summary_id is not None:
            await session.execute(
                update(SearchDocument)
                .where(
                    SearchDocument.owner_user_id == actor.user.id,
                    SearchDocument.source_type == "memory_summary",
                    SearchDocument.source_id == meeting.summary_id,
                )
                .values(is_superseded=True)
            )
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


@router.delete("/captures/{capture_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_capture_everywhere(
    capture_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> None:
    capture = await _owned_capture(session, capture_id, actor.user)
    from app.services.capture_privacy import erase_capture

    stored_paths = await erase_capture(
        session,
        capture=capture,
        owner_user_id=actor.user.id,
    )
    staging = Path(tempfile.mkdtemp(prefix=f"lifelog-delete-{capture.id}-"))
    moved: list[tuple[Path, Path]] = []
    try:
        roots = (UPLOAD_DIR.resolve(), UPLOAD_SESSION_DIR.resolve())
        for index, relative in enumerate(stored_paths):
            candidates = [relative] if relative.is_absolute() else [root / relative for root in roots]
            source = next((item.resolve() for item in candidates if item.exists()), None)
            if source is None or not any(source.is_relative_to(root) for root in roots):
                continue
            destination = staging / f"{index:04d}-{source.name}"
            source.replace(destination)
            moved.append((source, destination))
        await session.commit()
    except Exception:
        await session.rollback()
        for source, staged in reversed(moved):
            source.parent.mkdir(parents=True, exist_ok=True)
            if staged.exists():
                staged.replace(source)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(staging, ignore_errors=True)


@router.post("/captures/{capture_id}/retry", response_model=CaptureDetail)
async def retry_capture_processing(
    capture_id: uuid.UUID,
    request: Request,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
) -> CaptureDetail:
    capture = await _owned_capture(session, capture_id, actor.user)
    pool = getattr(request.app.state, "arq_pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="Background worker queue is unavailable")
    detail = await _detail(session, capture)
    if not detail.artifacts:
        raise HTTPException(status_code=409, detail="Capture has no artifact processing to retry")
    for attachment in detail.artifacts:
        attachment.processing_status = "failed"
        attachment.processing_error = None
        attachment.updated_at = _now()
        session.add(attachment)
    capture.status = "processing"
    capture.processing_error = None
    capture.updated_at = _now()
    session.add(capture)
    await session.commit()
    for attachment in detail.artifacts:
        await pool.enqueue_job("task_process_file", str(attachment.id))
    return await _detail(session, capture)


@router.post("/captures/{capture_id}/classification", response_model=CaptureDetail)
async def review_capture_classification(
    capture_id: uuid.UUID,
    body: ClassificationReview,
    session: AsyncSession = Depends(get_session),
    actor: CaptureActor = Depends(get_capture_actor),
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
    actor: CaptureActor = Depends(get_capture_actor),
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
    await _owned_capture(session, capture_id, actor.user)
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
    await _owned_capture(session, capture_id, actor.user)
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
    await _owned_capture(session, capture_id, actor.user)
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
    await _owned_capture(session, capture_id, actor.user)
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
    capture = await _owned_capture(session, capture_id, actor.user)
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
