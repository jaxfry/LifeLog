"""Interactive LifeLog assistant API."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from pydantic_ai.exceptions import AgentRunError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.logger import get_logger
from app.models.assistant_context import ConversationTurn
from app.models.auth import User
from app.services.assistant_context import begin_turn, conversation_history, finish_turn
from app.services.context import get_owned_area
from app.services.experience import OriginalKind
from app.services.intelligence import UnavailableAnchor, run_interactive_assistant
from app.services.model_router import ModelRole, model_router
from app.services.retrieval import semantic_recall_available

logger = get_logger(__name__)
router = APIRouter()


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=20_000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)
    life_area_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    anchor_id: uuid.UUID | None = None
    anchor_type: OriginalKind | Literal["memory_claim"] = "memory_claim"
    request_id: str | None = Field(default=None, min_length=1, max_length=200)
    history: list[HistoryMessage] = Field(default_factory=list, max_length=20)
    timezone: str = Field(default="UTC", min_length=1, max_length=100)
    memory_mode: Literal["contribute", "private"] = "contribute"
    # Compatibility only. The assistant deliberately has no fixed context window.
    context_days: int | None = Field(default=None, ge=1, le=3650, deprecated=True)


class ChatResponse(BaseModel):
    response: str
    context_used: bool
    citations: list[dict] = Field(default_factory=list)
    retrieval: dict = Field(default_factory=dict)
    proposed_actions: list[dict] = Field(default_factory=list)
    conversation_id: uuid.UUID | None = None
    conversation_memory_mode: Literal["contribute", "private"] | None = None


@router.post("/chat", response_model=ChatResponse)
async def chat_with_ai(
    request: ChatRequest,
    db_session: AsyncSession = Depends(get_session),
    current_user: User = Depends(get_current_user),
) -> ChatResponse:
    try:
        area = None
        if request.life_area_id is not None:
            area = await get_owned_area(db_session, request.life_area_id, current_user.id)
            if area is None:
                raise HTTPException(status_code=404, detail="Life Area not found")

        try:
            conversation, turn, cached = await begin_turn(
                db_session, owner_user_id=current_user.id, area_id=request.life_area_id,
                conversation_id=request.conversation_id, request_id=request.request_id or uuid.uuid4().hex,
                message=request.message, timezone=request.timezone, memory_mode=request.memory_mode,
                anchor_id=request.anchor_id, anchor_type=request.anchor_type,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if cached is not None:
            return ChatResponse(**cached)
        stored_history = await conversation_history(db_session, conversation)
        history = [(item.role, item.content) for item in stored_history] if request.conversation_id else [
            (item.role, item.content) for item in request.history
        ]
        turn_id, conversation_id = turn.id, conversation.id
        attempt_token = turn.result.get("attempt_token")
        await db_session.commit()
        from app.services.usage_accounting import capture_usage, restore_usage

        usage_records = []
        try:
            with capture_usage() as usage_records:
                result = await run_interactive_assistant(
                    session=db_session,
                    user_id=current_user.id,
                    area_id=request.life_area_id,
                    scope_name=area.name if area else "Whole life",
                    timezone=request.timezone,
                    history=history,
                    message=request.message, anchor_id=request.anchor_id, anchor_type=request.anchor_type,
                    assemble_context=True,
                )
        except Exception as exc:
            await db_session.rollback()
            await restore_usage(db_session, usage_records)
            stored_turn = await db_session.get(ConversationTurn, turn_id)
            if stored_turn is not None and stored_turn.result.get("attempt_token") == attempt_token:
                stored_turn.status = "failed"
                stored_turn.result = {"error_type": type(exc).__name__,
                                      "anchor_id": stored_turn.result.get("anchor_id"),
                                      "anchor_type": stored_turn.result.get("anchor_type")}
                db_session.add(stored_turn)
                await db_session.commit()
            raise
        semantic_enabled = await semantic_recall_available(db_session)
        response = ChatResponse(
            response=result.response,
            context_used=bool(result.citations),
            citations=result.citations,
            proposed_actions=result.proposed_actions,
            conversation_id=conversation_id,
            conversation_memory_mode=conversation.memory_mode,
            retrieval={
                "scope": area.name if area else "Whole life",
                "time_scope": "chosen by assistant from the question",
                "mode": "agentic hybrid" if semantic_enabled else "agentic lexical",
                "evidence_count": len(result.citations),
                "incomplete": result.incomplete,
                "limitation": result.limitation,
                "tools_used": result.tools_used,
                "usage": result.usage,
            },
        )
        try:
            await finish_turn(db_session, conversation, turn, jsonable_encoder(response), attempt_token=attempt_token)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await db_session.commit()
        return response
    except HTTPException:
        raise
    except UnavailableAnchor as exc:
        raise HTTPException(status_code=404, detail="The selected memory is unavailable in this scope") from exc
    except TimeoutError as exc:
        raise HTTPException(
            status_code=503, detail="The assistant timed out; your question is saved and can retry"
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=f"AI service unavailable: {exc}") from exc
    except AgentRunError as exc:
        logger.warning("Assistant provider rejected or could not complete the run: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="The configured AI provider could not complete this request",
        ) from exc
    except Exception as exc:
        logger.exception("Chat error")
        raise HTTPException(
            status_code=500, detail="The assistant could not complete this request"
        ) from exc


@router.get("/chat/health")
async def check_ai_health() -> dict:
    roles = model_router.readiness()
    assistant = roles[ModelRole.ASSISTANT.value]
    return {
        "configured": assistant["configured"],
        "provider": assistant["providers"][0] if assistant["providers"] else None,
        "model": assistant["models"][0] if assistant["models"] else None,
        "providers": assistant["providers"],
        "models": assistant["models"],
        "mode": "interactive_agent",
        "roles": roles,
    }
