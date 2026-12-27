"""Ratification cards API (CI): one surface, existing proposals only.

Owner JWT only — a grant/voice client keeps using the proposals
transport; these cards carry snippets and roster rows that must not
cross a subject partition, so they never ride a scoped grant.
"""

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
from app.models.auth import User
from app.services.ratification import (
    decide_ratification,
    list_ratification_proposals,
)

router = APIRouter()
NO_STORE = {"Cache-Control": "private, no-store"}


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["school_activation", "timetable", "roster",
                  "attribution", "structure"]
    proposal_id: str = Field(min_length=1, max_length=200)
    decision: Literal["right", "wrong", "not_now", "not_sure"]
    value: dict[str, Any] = Field(default_factory=dict)


@router.get("/ratification/proposals")
@limiter.limit("60/minute")
async def get_proposals(
    request: Request, response: Response,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Pending Right/Wrong/Not now cards. Listing applies nothing."""
    response.headers.update(NO_STORE)
    result = await list_ratification_proposals(session, user)
    await session.commit()
    return result


@router.post("/ratification/proposals/decision")
@limiter.limit("60/minute")
async def post_decision(
    request: Request, response: Response, body: DecisionRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    response.headers.update(NO_STORE)
    try:
        result = await decide_ratification(
            session, user, kind=body.kind, proposal_id=body.proposal_id,
            decision=body.decision, value=body.value)
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from None
    await session.commit()
    return result
