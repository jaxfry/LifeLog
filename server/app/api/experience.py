"""The source-independent daily experience over LifeLog's shared services."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.services import experience
from app.services.context import get_owned_area

router = APIRouter(prefix="/experience")


async def _validate_area(session: AsyncSession, user: User, area_id: uuid.UUID | None) -> None:
    if area_id is not None and await get_owned_area(session, area_id, user.id) is None:
        raise HTTPException(status_code=404, detail="Life Area not found")


@router.get("/threads")
async def threads(
    q: str = Query(default="", max_length=500), offset: int = Query(default=0, ge=0),
    area_id: uuid.UUID | None = None, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    await _validate_area(session, user, area_id)
    return await experience.list_threads(session, owner=user.id, area=area_id, query=q, offset=offset)


@router.get("/threads/{identifier}")
async def thread(
    identifier: str, area_id: uuid.UUID | None = None, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    await _validate_area(session, user, area_id)
    result = await experience.read_thread(session, owner=user.id, identifier=identifier, area=area_id)
    if result is None:
        raise HTTPException(status_code=404, detail="This subject is not available in this view")
    return result


@router.get("/captures/{capture_id}/understanding")
async def understanding(
    capture_id: uuid.UUID, area_id: uuid.UUID | None = None, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    await _validate_area(session, user, area_id)
    result = await experience.capture_understanding(session, owner=user.id, capture_id=capture_id, area=area_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Capture not found")
    return result


@router.get("/conversations")
async def conversations(
    offset: int = Query(default=0, ge=0), session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return await experience.conversation_summaries(session, owner=user.id, offset=offset)


@router.get("/conversations/{identifier}")
async def conversation(
    identifier: uuid.UUID, before: uuid.UUID | None = None, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        result = await experience.conversation_page(session, owner=user.id, identifier=identifier, before=before)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return result
