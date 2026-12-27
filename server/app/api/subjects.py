"""Owner API for subject partitions (megaloop Y).

All owner-authenticated. Export and erase are step-up gated (a whole
partition in one ZIP / irreversible deletion must not ride a stolen
session token alone), matching account export.
"""

import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import STEP_UP_PASSWORD_HEADER, get_current_user, require_step_up
from app.core.rate_limit import limiter
from app.models.auth import User
from app.models.subjects import Subject
from app.services import subjects as subject_service

router = APIRouter()
NO_STORE = {"Cache-Control": "private, no-store"}


class SubjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(min_length=1, max_length=200)
    kind: Literal["self", "household", "proxy", "client"] = "proxy"
    slug: str | None = Field(default=None, max_length=80)
    consent_basis: Literal["subject_direct", "guardian", "legal_proxy", "contract"] | None = None
    consent_note: str | None = Field(default=None, max_length=1000)


class ConsentRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    basis: Literal["subject_direct", "guardian", "legal_proxy", "contract"]
    note: str | None = Field(default=None, max_length=1000)


class EndSubject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str | None = Field(default=None, max_length=500)


class AssignRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_type: Literal["capture", "event", "commitment"]
    target_id: uuid.UUID
    subject_id: uuid.UUID | None = None


class SubjectView(BaseModel):
    id: uuid.UUID
    slug: str
    display_name: str
    kind: str
    consent_status: str
    consent_basis: str | None
    consent_recorded_at: datetime | None
    ended_at: datetime | None
    counts: dict[str, int] | None = None


def _view(subject: Subject, counts: dict[str, int] | None = None) -> SubjectView:
    def aware(value: datetime | None) -> datetime | None:
        return value.replace(tzinfo=UTC) if value else None

    return SubjectView(
        id=subject.id, slug=subject.slug, display_name=subject.display_name,
        kind=subject.kind, consent_status=subject.consent_status,
        consent_basis=subject.consent_basis,
        consent_recorded_at=aware(subject.consent_recorded_at),
        ended_at=aware(subject.ended_at), counts=counts)


@router.get("/subjects", response_model=list[SubjectView])
async def list_subjects(
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[SubjectView]:
    response.headers.update(NO_STORE)
    rows = await subject_service.list_subjects(session, user.id)
    return [_view(row, await subject_service.partition_counts(session, user.id, row))
            for row in rows]


@router.post("/subjects", response_model=SubjectView, status_code=201)
@limiter.limit("20/minute")
async def create_subject(
    request: Request, response: Response, body: SubjectCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SubjectView:
    try:
        subject = await subject_service.create_subject(
            session, owner_user_id=user.id, display_name=body.display_name,
            kind=body.kind, slug=body.slug, consent_basis=body.consent_basis,
            consent_note=body.consent_note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response.headers.update(NO_STORE)
    return _view(subject)


@router.post("/subjects/{subject_id}/consent", response_model=SubjectView)
async def record_consent(
    subject_id: uuid.UUID, body: ConsentRecord,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> SubjectView:
    try:
        subject = await subject_service.record_consent(
            session, owner_user_id=user.id, subject_id=subject_id,
            basis=body.basis, note=body.note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _view(subject)


@router.post("/subjects/{subject_id}/revoke-consent")
async def revoke_consent(
    subject_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        subject, sealed = await subject_service.revoke_consent(
            session, owner_user_id=user.id, subject_id=subject_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"subject": _view(subject).model_dump(mode="json"), **sealed}


@router.post("/subjects/{subject_id}/end")
async def end_subject(
    subject_id: uuid.UUID, body: EndSubject,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        subject, sealed = await subject_service.end_subject(
            session, owner_user_id=user.id, subject_id=subject_id,
            reason=body.reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"subject": _view(subject).model_dump(mode="json"), **sealed}


@router.post("/subjects/assign")
async def assign_row(
    body: AssignRow,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        return await subject_service.assign_row(
            session, owner_user_id=user.id, target_type=body.target_type,
            target_id=body.target_id, subject_id=body.subject_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/subjects/{subject_id}/export")
@limiter.limit("3/minute")
async def export_subject(
    request: Request, subject_id: uuid.UUID,
    encrypted: bool | None = None,
    confirm_plaintext: bool = False,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
    export_passphrase: str | None = Header(
        default=None, alias="X-LifeLog-Export-Passphrase"),
    step_up_password: str | None = Header(default=None, alias=STEP_UP_PASSWORD_HEADER),
) -> Response:
    require_step_up(user, step_up_password,
                    action="export a subject partition")
    # Encrypted by default (CE/R06), same contract as account export:
    # plaintext only via ?encrypted=false&confirm_plaintext=true.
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
    try:
        payload = await subject_service.build_subject_export_zip(
            session, owner_user_id=user.id, subject_id=subject_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    if use_encryption:
        # Same .llenc container as account export (finding 9).
        import asyncio

        from app.services.encrypted_export import (
            EncryptedExportError,
            encrypt_export_bytes,
        )

        try:
            payload = await asyncio.to_thread(
                encrypt_export_bytes, payload, export_passphrase)
        except EncryptedExportError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(
            content=payload, media_type="application/octet-stream",
            headers={**NO_STORE,
                     "X-LifeLog-Export-Encryption": "scrypt-aes-256-gcm",
                     "Content-Disposition":
                         f'attachment; filename="lifelog-subject-{stamp}.zip.llenc"'})
    return Response(
        content=payload, media_type="application/zip",
        headers={**NO_STORE,
                 "Content-Disposition":
                     f'attachment; filename="lifelog-subject-{stamp}.zip"'})


@router.delete("/subjects/{subject_id}/partition")
@limiter.limit("3/minute")
async def erase_partition(
    request: Request, subject_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
    step_up_password: str | None = Header(default=None, alias=STEP_UP_PASSWORD_HEADER),
) -> dict:
    require_step_up(user, step_up_password,
                    action="erase a subject partition")
    try:
        counts = await subject_service.erase_subject_partition(
            session, owner_user_id=user.id, subject_id=subject_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"erased": counts}
