"""Onboarding API: draft life map + QR pairing (megaloop K).

``GET /lifemap`` is the system-written draft that replaces the About Me
form and authored Life Areas. Pairing endpoints implement spec section
5: create on a signed-in surface, claim from the new device with the
single-use code, approve by comparing the short authentication string,
redeem exactly once for the device key. Claim/redeem are unauthenticated
by necessity (the device has no credential yet) and are rate-limited,
expiring, and hash-only at rest.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
from app.models.auth import User
from app.services.onboarding import (
    approve_pairing_session,
    build_life_map,
    claim_pairing_session,
    create_pairing_session,
    normalize_device_kind,
    pairing_status,
    redeem_pairing_session,
)

router = APIRouter()


class PairingCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str = Field(min_length=1, max_length=300)
    device_kind: str = Field(default="phone", max_length=40)


class PairingClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=200)
    device_name: str = Field(min_length=1, max_length=120)
    device_public_key: str | None = Field(default=None, max_length=2000)


class PairingApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sas: str = Field(min_length=1, max_length=20)


class PairingRedeem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_token: str = Field(min_length=1, max_length=200)


@router.get("/lifemap")
async def get_life_map(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    return await build_life_map(session, user.id)


@router.post("/pairing/sessions", status_code=status.HTTP_201_CREATED)
@limiter.limit("10/minute")
async def create_pairing(
    request: Request,
    body: PairingCreate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        result = await create_pairing_session(
            session, owner_user_id=user.id, origin=body.origin,
            device_kind=normalize_device_kind(body.device_kind),
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    await session.commit()
    return result


@router.get("/pairing/sessions/{session_id}")
async def get_pairing(
    session_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        return await pairing_status(
            session, owner_user_id=user.id, session_id=session_id
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/pairing/sessions/{session_id}/claim")
@limiter.limit("10/minute")
async def claim_pairing(
    request: Request,
    session_id: uuid.UUID,
    body: PairingClaim,
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        result = await claim_pairing_session(
            session, session_id=session_id, code=body.code,
            device_name=body.device_name,
            device_public_key=body.device_public_key,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.commit()  # persist attempt/expiry bookkeeping
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return result


@router.post("/pairing/sessions/{session_id}/approve")
@limiter.limit("10/minute")
async def approve_pairing(
    request: Request,
    session_id: uuid.UUID,
    body: PairingApprove,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        result = await approve_pairing_session(
            session, owner_user_id=user.id, session_id=session_id, sas=body.sas
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return result


@router.post("/pairing/sessions/{session_id}/redeem")
@limiter.limit("10/minute")
async def redeem_pairing(
    request: Request,
    session_id: uuid.UUID,
    body: PairingRedeem,
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        result = await redeem_pairing_session(
            session, session_id=session_id, claim_token=body.claim_token
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        await session.commit()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return result
