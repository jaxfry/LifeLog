"""Agent-first API: brief, client tokens, homework loop, general tools,
proactive, export/forget.

GET /brief accepts either the owner's JWT (full scope) or an
X-Client-Token header (scoped to granted Life Areas + data classes).
Revoking the token makes the client a stranger again.
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.agent_first import ClientToken, SuppressedFact
from app.models.auth import User
from app.services.agent_tools import TOOL_CATALOG, execute_general_tool
from app.services.brief import compile_brief
from app.services.client_tokens import (
    authenticate_client_token,
    create_client_token,
    granted_area_ids,
    revoke_client_token,
)
from app.services.homework import deliver_due_notifications, ingest_homework_ocr
from app.services.portability import export_user_data, forget_target
from app.services.proactive import run_daily_proactive

router = APIRouter()


class ClientTokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    area_slugs: list[str] = Field(default_factory=list)
    data_classes: list[str] = Field(default_factory=lambda: ["commitments"])
    expires_at: datetime | None = None


class HomeworkIngest(BaseModel):
    ocr_text: str = Field(min_length=1)
    capture_id: uuid.UUID | None = None
    area_slug: str | None = "school"


class ToolCall(BaseModel):
    args: dict = Field(default_factory=dict)


class SuppressFactCreate(BaseModel):
    pattern: str = Field(min_length=1, max_length=200)
    reason: str | None = None


class ForgetRequest(BaseModel):
    target_type: str
    target_id: uuid.UUID


@router.post("/client-tokens", status_code=201)
async def create_token(
    body: ClientTokenCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        token, raw = await create_client_token(
            session, user_id=user.id, name=body.name, area_slugs=body.area_slugs,
            data_classes=body.data_classes, expires_at=body.expires_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await session.commit()
    return {
        "id": str(token.id), "name": token.name, "token": raw,
        "area_slugs": token.area_slugs, "data_classes": token.data_classes,
        "note": "token shown once; store it on the client",
    }


@router.get("/client-tokens")
async def list_tokens(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[dict]:
    rows = (
        await session.execute(
            select(ClientToken).where(ClientToken.user_id == user.id)
        )
    ).scalars().all()
    return [
        {"id": str(t.id), "name": t.name, "area_slugs": t.area_slugs,
         "data_classes": t.data_classes, "is_active": t.is_active,
         "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None}
        for t in rows
    ]


@router.delete("/client-tokens/{token_id}")
async def revoke_token(
    token_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    token = await revoke_client_token(session, user_id=user.id, token_id=token_id)
    if token is None:
        raise HTTPException(status_code=404, detail="token not found")
    await session.commit()
    return {"id": str(token.id), "revoked": True}


@router.get("/brief")
async def get_brief(
    moment: str = Query(default="wake"),
    token_budget: int = Query(default=800, ge=100, le=4000),
    x_client_token: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    # Client-token path (Solace, agents). Owner JWT path is /brief/owner.
    token = await authenticate_client_token(session, x_client_token)
    if token is None:
        raise HTTPException(status_code=401, detail="valid X-Client-Token required")
    try:
        brief = await compile_brief(
            session, user_id=token.user_id, moment=moment,
            area_ids=await granted_area_ids(session, token),
            data_classes=list(token.data_classes), token_budget=token_budget,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await session.commit()
    return brief


@router.get("/brief/owner")
async def get_owner_brief(
    moment: str = Query(default="wake"),
    token_budget: int = Query(default=800, ge=100, le=4000),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        return await compile_brief(
            session, user_id=user.id, moment=moment, token_budget=token_budget
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/homework/ingest", status_code=201)
async def homework_ingest(
    body: HomeworkIngest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        created = await ingest_homework_ocr(
            session, user_id=user.id, ocr_text=body.ocr_text,
            capture_id=body.capture_id, area_slug=body.area_slug,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session.commit()
    return {
        "created": [
            {"id": str(c.id), "title": c.title,
             "due_at": c.due_at.isoformat() if c.due_at else None,
             "status": c.status, "citation": f"[C:{c.id}]"}
            for c in created
        ],
        "next": "confirm or correct each in GET /inbox",
    }


@router.get("/agent/tools")
async def list_tools(user: User = Depends(get_current_user)) -> dict:
    return {"tools": TOOL_CATALOG}


@router.post("/agent/tools/{name}")
async def call_tool(
    name: str,
    body: ToolCall,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        result = await execute_general_tool(
            session, user_id=user.id, actor="agent", name=name, args=body.args
        )
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await session.commit()
    return result


@router.post("/suppressed-facts", status_code=201)
async def suppress_fact(
    body: SuppressFactCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    fact = SuppressedFact(user_id=user.id, pattern=body.pattern, reason=body.reason)
    session.add(fact)
    await session.commit()
    return {"id": str(fact.id), "pattern": fact.pattern}


@router.post("/notifications/deliver-due")
async def deliver_due(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    delivered = await deliver_due_notifications(session, user_id=user.id)
    await session.commit()
    return {"delivered": [{"id": str(n.id), "title": n.title} for n in delivered]}


@router.post("/proactive/run")
async def proactive_run(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    result = await run_daily_proactive(session, user_id=user.id)
    await session.commit()
    return result


@router.get("/export")
async def export_data(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return await export_user_data(session, user_id=user.id)


@router.post("/forget")
async def forget(
    body: ForgetRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        result = await forget_target(
            session, user_id=user.id, target_type=body.target_type,
            target_id=body.target_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await session.commit()
    return result
