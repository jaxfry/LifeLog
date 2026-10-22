import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.services.workload import current_workload

router = APIRouter()


@router.get("/workload")
async def get_current_work(
    area_id: uuid.UUID | None = None, now: datetime | None = None,
    available_minutes: int = Query(default=15, ge=1, le=240), session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        return await current_workload(session, owner_user_id=user.id, area_id=area_id,
                                      now=now, available_minutes=available_minutes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
