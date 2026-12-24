"""Typed read contracts for future MCP and existing application clients."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.services.history import recorded_history, recorded_time

router = APIRouter()


@router.get("/history")
async def rewind_history(
    start_at: datetime, end_at: datetime, area_id: uuid.UUID | None = None,
    event_types: list[str] | None = Query(default=None), limit: int = Query(default=100, ge=1, le=500),
    moments_only: bool = False, cursor: str | None = None, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        return await recorded_history(
            session, owner_user_id=user.id, start_at=start_at, end_at=end_at,
            area_id=area_id, event_types=event_types, limit=limit, cursor=cursor, moments_only=moments_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/history/time")
async def measure_recorded_time(
    start_at: datetime, end_at: datetime, area_id: uuid.UUID | None = None,
    event_types: list[str] | None = Query(default=None), group_by: str = "app",
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    try:
        return await recorded_time(
            session, owner_user_id=user.id, start_at=start_at, end_at=end_at,
            area_id=area_id, event_types=event_types, group_by=group_by,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
