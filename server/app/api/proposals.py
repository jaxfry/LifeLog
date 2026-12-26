"""Voice ratification transport (§6.4): fetch one proposal, answer it.

Requires an ``llg_`` client grant with the ``ratify`` capability — a
read-only grant (including the narrow ``wake_`` brief grant, which is not
accepted here at all) gets 403/401. Revoking the grant kills ratify with
read, instantly, via the shared grant authentication.
"""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.rate_limit import limiter
from app.models.client_grants import ClientAccessGrant
from app.services.client_grants import (
    authenticate_grant,
    authorize_grant_request,
    record_grant_usage,
    resolve_grant_areas,
)
from app.services.proposals import answer_proposal, next_proposal

router = APIRouter()
NO_STORE = {"Cache-Control": "private, no-store"}


def _bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].casefold() != "bearer":
        return None
    return parts[1].strip() or None


async def _ratify_grant(
    session: AsyncSession, authorization: str | None, purpose: str | None = None,
) -> tuple[ClientAccessGrant, list[uuid.UUID] | None]:
    grant = await authenticate_grant(session, _bearer_token(authorization))
    if grant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid, expired, or revoked LifeLog token",
        )
    # F grant-broker enforcement on the C transport: liveness, ratify
    # capability, foreground tier, proposals stream scope, exact purpose.
    error = authorize_grant_request(
        grant, capability="ratify", stream="proposals", purpose=purpose,
    )
    if error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=error)
    area_ids, error = await resolve_grant_areas(session, grant)
    if error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=error)
    # Subject walls (megaloop Y): review items carry no subject tag yet,
    # so a spoken proposal cannot be proven to sit in this grant's
    # partition. Fail closed while walls hold content, unless the grant
    # explicitly spans all subjects.
    from app.services.subjects import resolve_grant_subjects, walls_active

    _scope, subject_error = await resolve_grant_subjects(session, grant)
    if subject_error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=subject_error)
    if not grant.scope_all_subjects and await walls_active(session, grant.owner_user_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Spoken proposals are unavailable while subject partitions "
                   "hold content (proposals are not subject-tagged yet).")
    return grant, area_ids


class ProposalAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answer: Literal[
        "yes", "no", "correct", "later", "never", "skip",
        "should_have_stayed_silent",
    ]
    correction_text: str | None = Field(default=None, max_length=500)
    correction: dict | None = None
    defer_when: Literal["tonight", "tomorrow_morning"] = "tomorrow_morning"
    topic: str | None = Field(default=None, max_length=200)
    idempotency_key: str | None = Field(default=None, max_length=200)
    purpose: str | None = Field(default=None, max_length=200)


@router.get("/clients/proposals/next")
@limiter.limit("60/minute")
async def get_next_proposal(
    request: Request,
    moment: str = Query(default="wake", min_length=1, max_length=60),
    purpose: str | None = Query(default=None, max_length=200),
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """At most one spoken proposal within grant scope, or null (pull, free)."""
    grant, area_ids = await _ratify_grant(session, authorization, purpose)
    proposal, reason = await next_proposal(
        session, grant, moment=moment, area_ids=area_ids,
    )
    await record_grant_usage(session, grant)
    return JSONResponse(
        content={"proposal": proposal, "reason": reason}, headers=NO_STORE,
    )


@router.post("/clients/proposals/{proposal_id}/answer")
@limiter.limit("60/minute")
async def post_proposal_answer(
    request: Request,
    proposal_id: uuid.UUID,
    body: ProposalAnswer,
    authorization: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    """Apply a spoken answer via decide_review_item; never chains a question."""
    grant, area_ids = await _ratify_grant(session, authorization, body.purpose)
    try:
        result = await answer_proposal(
            session, grant, proposal_id,
            answer=body.answer,
            correction_text=body.correction_text,
            correction=body.correction,
            defer_when=body.defer_when,
            topic=body.topic,
            idempotency_key=body.idempotency_key,
            area_ids=area_ids,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    await record_grant_usage(session, grant)
    return JSONResponse(content=result, headers=NO_STORE)
