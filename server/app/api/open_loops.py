"""OpenLoops API: ratification queue, labels, and draft-never-send."""

import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
from app.models.auth import User
from app.models.open_loops import OpenLoop
from app.services import open_loops as svc

router = APIRouter()
NO_STORE = {"Cache-Control": "private, no-store"}


class LoopOut(BaseModel):
    id: uuid.UUID
    kind: str
    state: str
    origin: str
    title: str
    counterparty: str
    why_now: str | None
    evidence: list[dict[str, Any]]
    confidence: float
    opened_at: datetime
    due_at: datetime | None
    closure_state: str
    resolution_label: str | None
    draft_state: str
    draft_text: str | None
    # explicit = owner verdict; auto_applied_mechanical /
    # structured_confirmed are never labeled user-ratified.
    ratification: str = "proposed"


class LabelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Literal["not_a_loop", "wrong_time", "done", "handled_elsewhere"] | None = None


class SnoozeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    until: datetime


def _out(loop: OpenLoop) -> LoopOut:
    return LoopOut(
        id=loop.id,
        kind=loop.kind,
        state=loop.state,
        origin=loop.origin,
        title=loop.title,
        counterparty=loop.counterparty_label or loop.counterparty_key,
        why_now=loop.why_now,
        evidence=loop.evidence or [],
        confidence=loop.confidence,
        opened_at=loop.opened_at.replace(tzinfo=UTC),
        due_at=loop.due_at.replace(tzinfo=UTC) if loop.due_at else None,
        closure_state=loop.closure_state,
        resolution_label=loop.resolution_label,
        draft_state=loop.draft_state,
        draft_text=loop.draft_text,
        ratification=svc.ratification_provenance(loop),
    )


async def _call(coro) -> LoopOut:
    try:
        return _out(await coro)
    except LookupError:
        raise HTTPException(status_code=404, detail="Open loop not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.get("/open-loops")
@limiter.limit("60/minute")
async def list_open_loops(
    request: Request,
    response: Response,
    state: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[LoopOut]:
    response.headers.update(NO_STORE)
    query = select(OpenLoop).where(OpenLoop.owner_user_id == user.id)
    if state:
        query = query.where(OpenLoop.state == state)
    else:
        query = query.where(col(OpenLoop.state).in_(svc.OPEN_STATES))
    loops = list(await session.scalars(query.order_by(col(OpenLoop.opened_at))))
    # The ratification queue is an ask surface: proposed loops charge the
    # one AskLedger before visibility (due-soon proposals are logged but
    # never budget-denied); tracked loops are statements, always shown.
    from datetime import UTC as _UTC
    from datetime import datetime as _datetime

    from app.services.amendments import (
        DUE_ESCALATION_WINDOW,
        charge_subject_ask,
        record_existing_ask,
    )

    now = _datetime.now(_UTC).replace(tzinfo=None)
    visible = []
    for loop in loops:
        if loop.state != "proposed":
            visible.append(loop)
            continue
        if loop.due_at is not None and loop.due_at <= now + DUE_ESCALATION_WINDOW:
            await record_existing_ask(
                session, user.id, ask_class="commitment",
                subject_type="open_loop", subject_id=loop.id,
                surface="inbox", surfaced_at=now,
                value_score=float(loop.confidence or 0.0),
            )
            visible.append(loop)
            continue
        _entry, reason = await charge_subject_ask(
            session, user.id, ask_class="commitment",
            subject_type="open_loop", subject_id=loop.id, surface="inbox",
            value_score=float(loop.confidence or 0.0), now=now,
        )
        if reason is None:
            visible.append(loop)
    await session.commit()
    return [_out(loop) for loop in visible]


@router.post("/open-loops/{loop_id}/ratify")
@limiter.limit("60/minute")
async def ratify_loop(
    request: Request, loop_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> LoopOut:
    return await _call(svc.ratify(session, user.id, loop_id))


@router.post("/open-loops/{loop_id}/drop")
@limiter.limit("60/minute")
async def drop_loop(
    request: Request, loop_id: uuid.UUID, body: LabelRequest | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> LoopOut:
    label = (body.label if body and body.label else "not_a_loop")
    return await _call(svc.drop(session, user.id, loop_id, label=label))


@router.post("/open-loops/{loop_id}/done")
@limiter.limit("60/minute")
async def done_loop(
    request: Request, loop_id: uuid.UUID, body: LabelRequest | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> LoopOut:
    label = (body.label if body and body.label else "done")
    return await _call(svc.mark_done(session, user.id, loop_id, label=label))


@router.post("/open-loops/{loop_id}/snooze")
@limiter.limit("60/minute")
async def snooze_loop(
    request: Request, loop_id: uuid.UUID, body: SnoozeRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> LoopOut:
    return await _call(svc.snooze(session, user.id, loop_id, until=body.until))


@router.post("/open-loops/{loop_id}/draft")
@limiter.limit("30/minute")
async def stage_draft(
    request: Request, loop_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> LoopOut:
    """Stage a follow-up draft. There is deliberately no send endpoint."""
    return await _call(svc.stage_followup_draft(session, user.id, loop_id))


@router.post("/open-loops/{loop_id}/draft/approve")
@limiter.limit("30/minute")
async def approve_draft(
    request: Request, loop_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await svc.approve_draft(session, user.id, loop_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Open loop not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
