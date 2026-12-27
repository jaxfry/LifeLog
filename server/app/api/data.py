import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select
from starlette.background import BackgroundTask

from app.core.database import get_session
from app.core.dependencies import STEP_UP_PASSWORD_HEADER, Pagination, get_current_user, require_step_up
from app.core.rate_limit import limiter
from app.models.auth import User
from app.models.ingest import Event, RawLog
from app.models.processing import Session

router = APIRouter()


def _normalize_dt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(UTC).replace(tzinfo=None)
    return dt


@router.get("/sessions")
async def get_sessions(
    pagination: Pagination = Depends(),
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    status: str | None = None,
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    start_date = _normalize_dt(start_date)
    end_date = _normalize_dt(end_date)

    stmt = (
        select(Session)
        .where(Session.owner_user_id == current_user.id)
        .order_by(col(Session.start_time).desc())
    )

    if start_date:
        stmt = stmt.where(Session.start_time >= start_date)
    if end_date:
        stmt = stmt.where(Session.end_time <= end_date)
    if status:
        stmt = stmt.where(Session.status == status)

    stmt = stmt.offset(pagination.offset).limit(pagination.limit)
    result = await db_session.execute(stmt)
    return result.scalars().all()


@router.get("/logs")
async def get_logs(
    pagination: Pagination = Depends(),
    extension_id: str | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    start_date = _normalize_dt(start_date)
    end_date = _normalize_dt(end_date)

    stmt = (
        select(RawLog)
        .where(RawLog.owner_user_id == current_user.id)
        .order_by(col(RawLog.received_at).desc())
    )

    if extension_id:
        stmt = stmt.where(RawLog.extension_id == extension_id)
    if start_date:
        stmt = stmt.where(RawLog.received_at >= start_date)
    if end_date:
        stmt = stmt.where(RawLog.received_at <= end_date)

    stmt = stmt.offset(pagination.offset).limit(pagination.limit)
    result = await db_session.execute(stmt)
    return result.scalars().all()


@router.get("/events")
async def get_events(
    pagination: Pagination = Depends(),
    extension_id: str | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
):
    start_date = _normalize_dt(start_date)
    end_date = _normalize_dt(end_date)

    if extension_id:
        stmt = (
            select(Event)
            .join(RawLog)
            .where(
                Event.owner_user_id == current_user.id,
                RawLog.extension_id == extension_id,
            )
        )
    else:
        stmt = select(Event).where(Event.owner_user_id == current_user.id)

    stmt = stmt.where(Event.is_superseded == False)
    stmt = stmt.order_by(col(Event.created_at).desc())

    if start_date:
        stmt = stmt.where(Event.created_at >= start_date)
    if end_date:
        stmt = stmt.where(Event.created_at <= end_date)

    stmt = stmt.offset(pagination.offset).limit(pagination.limit)
    result = await db_session.execute(stmt)
    return result.scalars().all()


def _cleanup_export(path: Path) -> None:
    path.unlink(missing_ok=True)


EXPORT_PASSPHRASE_HEADER = "X-LifeLog-Export-Passphrase"


@router.get("/account/export")
@limiter.limit("3/minute")
async def export_account_archive(
    request: Request,
    encrypted: bool | None = None,
    confirm_plaintext: bool = False,
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
    step_up_password: str | None = Header(default=None, alias=STEP_UP_PASSWORD_HEADER),
    export_passphrase: str | None = Header(
        default=None, alias=EXPORT_PASSPHRASE_HEADER),
) -> FileResponse:
    """Stream a full portable open-format ZIP of the owner's LifeLog from disk.

    Step-up: the whole life in one ZIP requires password confirmation,
    not just a (possibly stolen) session token.

    Encrypted by default (CE/R06): omitting ``encrypted`` requires a
    passphrase in the ``X-LifeLog-Export-Passphrase`` header and returns
    a scrypt + AES-256-GCM ``.llenc`` container (passphrase never
    stored). Plaintext ZIP is an explicit anti-lock-in opt-in only:
    ``?encrypted=false&confirm_plaintext=true``. The plain ZIP temp
    file is deleted as soon as encryption finishes, so the readable
    life never sits on disk longer than the build itself. Import
    accepts either form. Every export is audit-logged (content-free).
    """
    require_step_up(current_user, step_up_password,
                    action="export your full LifeLog archive")
    from app.services.account_export import build_account_export_file
    from app.services.encrypted_export import (
        EncryptedExportError as _EncErr,
    )
    from app.services.encrypted_export import resolve_export_encryption

    try:
        use_encryption = resolve_export_encryption(
            encrypted, confirm_plaintext=confirm_plaintext,
            passphrase_present=bool(export_passphrase))
    except _EncErr as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    from app.services.audit import record_audit

    await record_audit(
        db_session, owner_user_id=current_user.id, actor_type="owner",
        action="account_exported", target_type="account",
        detail={"encrypted": use_encryption,
                "plaintext_confirmed": bool(
                    confirm_plaintext and not use_encryption)})
    await db_session.commit()
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    if not use_encryption:
        zip_path = await build_account_export_file(db_session, current_user)
        return FileResponse(
            path=zip_path,
            media_type="application/zip",
            filename=f"lifelog-export-{stamp}.zip",
            headers={"Cache-Control": "private, no-store"},
            background=BackgroundTask(_cleanup_export, zip_path),
        )
    from app.services.encrypted_export import (
        EncryptedExportError,
        encrypt_export_file,
    )

    zip_path = await build_account_export_file(db_session, current_user)
    import asyncio
    import os
    import tempfile
    from pathlib import Path as _Path

    fd, tmp_name = tempfile.mkstemp(prefix="lifelog-export-", suffix=".llenc")
    os.close(fd)
    enc_path = _Path(tmp_name)
    try:
        await asyncio.to_thread(
            encrypt_export_file, zip_path, enc_path, export_passphrase)
    except EncryptedExportError as exc:
        enc_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        zip_path.unlink(missing_ok=True)
    return FileResponse(
        path=enc_path,
        media_type="application/octet-stream",
        filename=f"lifelog-export-{stamp}.zip.llenc",
        headers={
            "Cache-Control": "private, no-store",
            "X-LifeLog-Export-Encryption": "scrypt-aes-256-gcm",
        },
        background=BackgroundTask(_cleanup_export, enc_path),
    )


_MAX_IMPORT_BYTES = 256 * 1024 * 1024


@router.post("/account/import")
@limiter.limit("3/hour")
async def import_account_archive(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
    export_passphrase: str | None = Header(
        default=None, alias=EXPORT_PASSPHRASE_HEADER),
) -> dict:
    """Restore an export ZIP (or encrypted ``.llenc``) into this account.

    Grants/secrets are never restored; connected apps must re-grant.
    Importing over a non-empty account is refused (409), not merged.
    Encrypted archives need the passphrase in the
    ``X-LifeLog-Export-Passphrase`` header; a wrong passphrase is a
    loud 400, never a partial restore.
    """
    from app.services.account_import import (
        ImportConflict,
        ImportRejected,
        import_account_export,
    )

    content = await file.read(_MAX_IMPORT_BYTES + 1)
    if len(content) > _MAX_IMPORT_BYTES:
        raise HTTPException(status_code=413, detail="Export archive exceeds the 256 MiB upload limit")
    from app.services.encrypted_export import (
        EncryptedExportError,
        decrypt_export_bytes,
        is_encrypted_export,
    )

    if is_encrypted_export(content):
        import asyncio

        try:
            content = await asyncio.to_thread(
                decrypt_export_bytes, content, export_passphrase)
        except EncryptedExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        summary = await import_account_export(db_session, current_user, content)
    except ImportConflict as exc:
        await db_session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ImportRejected as exc:
        await db_session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        await db_session.rollback()
        raise HTTPException(
            status_code=400, detail=f"Malformed export archive: {exc}") from exc
    await db_session.commit()
    return summary


@router.get("/account/audit")
async def list_account_audit(
    action: str | None = None,
    limit: int = 100,
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """Owner-visible audit: proactive actions, agent writes, forgets, imports.

    Content-free by design (who/what/when + evidence ids, never note text).
    """
    from app.services.audit import audit_payload, list_audit

    events = await list_audit(db_session, current_user.id, action=action, limit=limit)
    return [audit_payload(event) for event in events]


@router.get("/account/egress")
async def get_account_egress(
    limit: int = 50,
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
) -> dict:
    """Owner-visible egress ledger (CE/R10): what left, to whom, why.

    Aggregates the content-free ``model_egress`` audit rows written
    BEFORE each model call (purpose/provider/model/remote/bytes/items/
    exclusions/hashes -- never payload text), plus withheld/queued
    counts and AIUsage operation totals. Legacy interpretation/
    embedding/transcription and agent model requests are packet-
    ledgered at their choke points (CN); ``coverage`` names what is
    ledgered, what is usage-accounted only (pre-ledgering rows,
    ownerless/sessionless calls), and what is out of scope.
    """
    from app.services.egress_ledger import egress_summary

    return await egress_summary(db_session, current_user.id, limit=limit)


@router.post("/account/audit/{event_id}/revoke")
async def revoke_account_audit_event(
    event_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
) -> dict:
    """Revoke a proactive action / agent proposal the audit recorded.

    Proactive: cancels + scrubs its pending notification. Agent proposal:
    dismisses the pending review item. Agent captures are revoked by deleting
    the capture (DELETE /captures/{id}); grants by revoking the grant.
    """
    from app.models.context import ReviewItem
    from app.models.files import Notification
    from app.models.ownership import AgentAuditEvent
    from app.services.audit import audit_payload, record_audit

    event = (await db_session.execute(
        select(AgentAuditEvent).where(
            AgentAuditEvent.id == event_id,
            AgentAuditEvent.owner_user_id == current_user.id,
        )
    )).scalars().first()
    if event is None:
        raise HTTPException(status_code=404, detail="Audit event not found")
    if event.revoked_at is not None:
        raise HTTPException(status_code=409, detail="Already revoked")
    revoked = False
    try:
        target_uuid = uuid.UUID(event.target_id) if event.target_id else None
    except (ValueError, TypeError):
        target_uuid = None
    if event.target_type == "notification" and target_uuid:
        notification = await db_session.get(Notification, target_uuid)
        if notification is not None and notification.owner_user_id == current_user.id:
            if notification.status == "pending":
                notification.status = "cancelled"
            notification.title = "Cancelled memory notification"
            notification.body = None
            notification.payload = {}
            db_session.add(notification)
            revoked = True
    elif event.target_type == "review_item" and target_uuid:
        item = await db_session.get(ReviewItem, target_uuid)
        if item is not None and item.user_id == current_user.id and item.status == "pending":
            item.status = "dismissed"
            db_session.add(item)
            revoked = True
    if not revoked:
        raise HTTPException(
            status_code=409,
            detail="This action is not revocable here (already delivered, or revoke "
                   "via capture delete / grant revoke)",
        )
    event.revoked_at = datetime.now(UTC).replace(tzinfo=None)
    db_session.add(event)
    await record_audit(
        db_session, owner_user_id=current_user.id, actor_type="owner",
        action="audit_action_revoked", target_type=event.target_type,
        target_id=event.target_id, evidence_type="agent_audit_event",
        evidence_id=event.id,
    )
    await db_session.commit()
    return {"revoked": True, "event": audit_payload(event)}
