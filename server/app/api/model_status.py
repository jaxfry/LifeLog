"""CC+DI: model enablement/status + ratification surface.

GET status makes no model call. POST ratification/switch records the
owner's decision in the audit ledger (the same ledger egress rows
land in) and returns fresh status; neither endpoint calls a model,
egresses, or fakes a success -- ratified with no key reads
``enabled_no_key`` until a key exists and a scheduled run completes.
Deliberately no "test connection" endpoint (CC): a ping would either
fake success (config-only) or spend/egress on a synthetic call.
"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
from app.models.auth import User
from app.services.model_lanes import LANE_FLAGS, set_lane_switch, set_ratification
from app.services.model_status import model_status

router = APIRouter()


class RatificationRequest(BaseModel):
    ratified: bool


class LaneSwitchRequest(BaseModel):
    enabled: bool


@router.get("/model/status")
@limiter.limit("60/minute")
async def get_model_status(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    return await model_status(session, user.id)


@router.post("/model/ratification")
@limiter.limit("30/minute")
async def post_model_ratification(
    request: Request,
    body: RatificationRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """One owner decision: model lanes on by default, or revoked."""
    await set_ratification(session, user.id, ratified=body.ratified)
    await session.commit()
    return await model_status(session, user.id)


@router.post("/model/lanes/{lane}/switch")
@limiter.limit("30/minute")
async def post_model_lane_switch(
    request: Request,
    lane: str,
    body: LaneSwitchRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Per-lane kill switch; env overrides still win and say so."""
    if lane not in LANE_FLAGS:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"unknown model lane: {lane}")
    await set_lane_switch(
        session, user.id, lane=lane, enabled=body.enabled)
    await session.commit()
    return await model_status(session, user.id)
