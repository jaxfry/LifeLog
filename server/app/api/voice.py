"""Voice Ask surface (megaloop cycle 5, impl AA): ask out loud, hear cited.

Owner-authenticated push-to-talk endpoint. The client sends a transcript;
the response is one short speakable line quoting saved evidence (or a
plain abstention) plus citations the app can show. Read-only and
user-initiated: no ask-ledger charge, no chained question. Spoken
ratification of LifeLog's own proposals stays on
``/clients/proposals/*`` (grant-authenticated, one question/day).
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
from app.services.context import get_owned_area
from app.services.voice_ask import voice_ask

router = APIRouter()
NO_STORE = {"Cache-Control": "private, no-store"}


class VoiceAskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Push-to-talk transcript (or typed question from the same surface).
    question: str = Field(min_length=1, max_length=1000)
    life_area_id: uuid.UUID | None = None


@router.post("/voice/ask")
@limiter.limit("60/minute")
async def post_voice_ask(
    request: Request,
    response: Response,
    body: VoiceAskRequest,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """One spoken question -> one cited spoken answer, or an abstention."""
    if body.life_area_id is not None and await get_owned_area(
            session, body.life_area_id, user.id) is None:
        raise HTTPException(status_code=404, detail="Life Area not found")
    result = await voice_ask(
        session, user.id, question=body.question,
        area_id=body.life_area_id)
    await session.commit()  # content-free audit row only
    response.headers.update(NO_STORE)
    return result
