from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select
from starlette.background import BackgroundTask

from app.core.database import get_session
from app.core.dependencies import Pagination, get_current_user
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


@router.get("/account/export")
@limiter.limit("3/minute")
async def export_account_archive(
    request: Request,
    current_user: User = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_session),
) -> FileResponse:
    """Stream a full portable open-format ZIP of the owner's LifeLog from disk."""
    from app.services.account_export import build_account_export_file

    zip_path = await build_account_export_file(db_session, current_user)
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    filename = f"lifelog-export-{stamp}.zip"
    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=filename,
        headers={"Cache-Control": "private, no-store"},
        background=BackgroundTask(_cleanup_export, zip_path),
    )
