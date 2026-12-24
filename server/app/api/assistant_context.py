import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.assistant_context import Conversation, ConversationTurn, UserContext
from app.models.auth import User
from app.services.assistant_context import (
    conversation_history,
    current_user_context,
    declare_user_context,
    delete_conversation,
    owned_conversation,
    render_life_markdown,
    retire_user_context,
)
from app.services.conversation_memory import (
    retract_conversation_turn,
    set_conversation_memory_mode,
)

router = APIRouter()


class ConversationMemoryMode(BaseModel):
    mode: Literal["contribute", "private"]


ContextKind = Literal["background", "goal", "instruction", "preference", "decision"]


class ContextDeclaration(BaseModel):
    kind: ContextKind
    key: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=8000)
    area_id: uuid.UUID | None = None
    visibility: Literal["global", "private"] = "global"
    source_capture_id: uuid.UUID | None = None
    expected_revision: int | None = Field(default=None, ge=0)


@router.get("/assistant/context/markdown")
async def export_life_markdown(
    area_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> PlainTextResponse:
    try:
        markdown = await render_life_markdown(session, user.id, area_id=area_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return PlainTextResponse(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/assistant/context", response_model=list[UserContext])
async def list_context(
    area_id: uuid.UUID | None = None, include_history: bool = False,
    kind: ContextKind | None = None, key: str | None = None,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> list[UserContext]:
    try:
        return await current_user_context(
            session, user.id, area_id=area_id, include_history=include_history, kind=kind, key=key
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assistant/context", response_model=UserContext, status_code=201)
async def save_context(
    body: ContextDeclaration, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> UserContext:
    try:
        record = await declare_user_context(session, owner_user_id=user.id, **body.model_dump())
        await session.commit()
        return record
    except ValueError as exc:
        raise HTTPException(status_code=409 if "revision" in str(exc) else 400, detail=str(exc)) from exc


@router.delete("/assistant/context/{context_id}", status_code=204)
async def remove_context(
    context_id: uuid.UUID, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> Response:
    record = await session.get(UserContext, context_id)
    if record is None or record.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="Context not found")
    await retire_user_context(session, record)
    await session.commit()
    return Response(status_code=204)


@router.get("/assistant/conversations", response_model=list[Conversation])
async def list_conversations(
    limit: int = Query(default=30, ge=1, le=100), session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[Conversation]:
    return list((await session.execute(select(Conversation).where(
        Conversation.owner_user_id == user.id,
    ).order_by(Conversation.updated_at.desc(), Conversation.id).limit(limit))).scalars())


@router.get("/assistant/conversations/{conversation_id}", response_model=list[ConversationTurn])
async def read_conversation(
    conversation_id: uuid.UUID, limit: int = Query(default=100, ge=1, le=100),
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> list[ConversationTurn]:
    record = await owned_conversation(session, conversation_id, user.id)
    if record is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return await conversation_history(session, record, limit=limit, include_retracted=True)


@router.patch("/assistant/conversations/{conversation_id}/memory", response_model=Conversation)
async def update_conversation_memory(
    conversation_id: uuid.UUID,
    body: ConversationMemoryMode,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> Conversation:
    record = await owned_conversation(session, conversation_id, user.id)
    if record is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    await set_conversation_memory_mode(session, record, body.mode)
    await session.commit()
    await session.refresh(record)
    return record


@router.post("/assistant/conversations/{conversation_id}/turns/{turn_id}/retract", status_code=204)
async def retract_turn(
    conversation_id: uuid.UUID,
    turn_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> Response:
    record = await owned_conversation(session, conversation_id, user.id)
    if record is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    turn = await session.get(ConversationTurn, turn_id)
    if turn is None or turn.conversation_id != record.id:
        raise HTTPException(status_code=404, detail="Conversation turn not found")
    await retract_conversation_turn(session, record, turn)
    await session.commit()
    return Response(status_code=204)


@router.delete("/assistant/conversations/{conversation_id}", status_code=204)
async def remove_conversation(
    conversation_id: uuid.UUID, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> Response:
    record = await owned_conversation(session, conversation_id, user.id)
    if record is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    await delete_conversation(session, record)
    await session.commit()
    return Response(status_code=204)
