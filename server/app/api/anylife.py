"""Any-life surface API (cycle 4 impl V): owner view + shape proposals.

Read aggregator over personal day / shapes / open loops / attribution /
subject walls / voice-ratify status. Mutations for those stay on their
original endpoints; the only new write is ratifying an extracted shape
proposal, which re-extracts server-side (see services.anylife_surface).
"""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
from app.models.auth import User
from app.services.anylife_surface import (
    accept_shape_proposal,
    anylife_surface,
    dismiss_shape_proposal,
    scan_shape_proposals,
)

router = APIRouter()
NO_STORE = {"Cache-Control": "private, no-store"}


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: uuid.UUID | None = None


class AcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    capture_id: uuid.UUID
    proposal_key: str = Field(min_length=8, max_length=64)


@router.get("/anylife/surface")
@limiter.limit("60/minute")
async def get_surface(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(NO_STORE)
    return await anylife_surface(session, user.id)


@router.post("/anylife/shape-proposals/scan")
@limiter.limit("30/minute")
async def scan_proposals(
    request: Request,
    response: Response,
    body: ScanRequest | None = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Propose shapes from capture text. Creates nothing.

    Capture processing already surfaces these as Inbox cards
    (megaloop AA); scan remains the on-demand view and hides
    accepted/dismissed proposals.
    """
    response.headers.update(NO_STORE)
    proposals = await scan_shape_proposals(
        session, user.id, body.capture_id if body else None)
    return {"proposals": proposals, "created": 0}


@router.post("/anylife/shape-proposals/accept")
@limiter.limit("30/minute")
async def accept_proposal(
    request: Request,
    response: Response,
    body: AcceptRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Ratify one proposal into a planned shaped commitment (idempotent)."""
    response.headers.update(NO_STORE)
    try:
        commitment, created = await accept_shape_proposal(
            session, user.id, capture_id=body.capture_id,
            proposal_key_value=body.proposal_key)
    except LookupError:
        raise HTTPException(status_code=404, detail="Capture not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {
        "commitment_id": str(commitment.id),
        "title": commitment.title,
        "status": commitment.status,
        "shape": (commitment.data or {}).get("shape"),
        "created": created,
    }


@router.post("/anylife/shape-proposals/dismiss")
@limiter.limit("30/minute")
async def dismiss_proposal(
    request: Request,
    response: Response,
    body: AcceptRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Dismiss one proposal; the tombstone stops it reappearing."""
    response.headers.update(NO_STORE)
    try:
        item = await dismiss_shape_proposal(
            session, user.id, capture_id=body.capture_id,
            proposal_key_value=body.proposal_key)
    except LookupError:
        raise HTTPException(status_code=404, detail="Capture not found") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    await session.commit()
    return {
        "review_item_id": str(item.id),
        "status": item.status,
        "proposal_key": body.proposal_key,
        "tombstone": True,
    }
