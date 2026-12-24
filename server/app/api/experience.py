"""The source-independent daily experience over LifeLog's shared services."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.services import experience, question_recall
from app.services.context import get_owned_area

router = APIRouter(prefix="/experience")


async def _validate_area(session: AsyncSession, user: User, area_id: uuid.UUID | None) -> None:
    if area_id is not None and await get_owned_area(session, area_id, user.id) is None:
        raise HTTPException(status_code=404, detail="Life Area not found")


@router.get("/selection/{kind}/{identifier}")
async def selection(
    kind: experience.OriginalKind, identifier: uuid.UUID, area_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    await _validate_area(session, user, area_id)
    result = await experience.selected_original(
        session, owner=user.id, area=area_id, kind=kind, identifier=identifier,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="No readable evidence is available in this scope")
    return result


@router.get("/question-links")
async def question_links(
    capture_id: uuid.UUID | None = None, area_id: uuid.UUID | None = None, kept: bool = False,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    await _validate_area(session, user, area_id)
    return await question_recall.question_links(session, owner=user.id, area=area_id, capture_id=capture_id, kept=kept)


class QuestionDecision(BaseModel):
    source_id: uuid.UUID
    kind: question_recall.Kind
    token: str = Field(pattern="^[a-f0-9]{64}$")
    choice: question_recall.Choice


@router.post("/question-links/{question_id}")
async def decide_question_link(
    question_id: uuid.UUID, decision: QuestionDecision, area_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    await _validate_area(session, user, area_id)
    if not await question_recall.decide_link(
        session, owner=user.id, area=area_id, question_id=question_id,
        source=(decision.kind, decision.source_id), token=decision.token, choice=decision.choice,
    ):
        raise HTTPException(status_code=404, detail="These originals are no longer available together")
    await session.commit()
    return {"choice": decision.choice}


@router.get("/threads")
async def threads(
    highlights: bool = False, q: str = Query(default="", max_length=500), offset: int = Query(default=0, ge=0),
    area_id: uuid.UUID | None = None, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    await _validate_area(session, user, area_id)
    return await experience.list_threads(session, owner=user.id, area=area_id, query=q, offset=offset,
                                         highlights=highlights)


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


@router.post("/observations/{claim_id}/separate")
async def separate_observation(
    claim_id: uuid.UUID, area_id: uuid.UUID | None = None, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    await _validate_area(session, user, area_id)
    if not await experience.separate_observation(session, owner=user.id, claim_id=claim_id, area=area_id):
        raise HTTPException(status_code=404, detail="This connection is no longer available")
    await session.commit()
    return {"thread_id": f"claim:{claim_id}"}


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
    home: bool = False, offset: int = Query(default=0, ge=0), session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return await experience.conversation_summaries(session, owner=user.id, offset=offset, home=home)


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
