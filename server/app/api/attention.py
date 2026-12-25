"""Owner-scoped attention policy for passive memory discoveries."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.services.attention import get_attention_settings, set_attention_settings

router = APIRouter()

EXPLICIT_REMINDERS_NOTE = (
    "Use their own commitment/reminder settings; this policy only governs "
    "passive memory discoveries."
)


class AttentionPolicyBody(BaseModel):
    level: Literal["off", "digest", "interrupt_for_consequences"]
    digest_hour: int = Field(default=18, ge=0, le=23)
    proactive_daily_cap: int = Field(default=1, ge=0, le=50)


@router.get("/attention/policy")
async def read_attention_policy(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    settings = await get_attention_settings(session, user.id)
    return {
        "level": settings.level,
        "digest_hour": settings.digest_hour,
        "proactive_daily_cap": settings.proactive_daily_cap,
        "explicit_reminders": EXPLICIT_REMINDERS_NOTE,
    }


@router.put("/attention/policy")
async def update_attention_policy(
    body: AttentionPolicyBody,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    try:
        record = await set_attention_settings(
            session,
            user.id,
            level=body.level,
            digest_hour=body.digest_hour,
            proactive_daily_cap=body.proactive_daily_cap,
        )
        await session.commit()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "level": record.level,
        "digest_hour": record.digest_hour,
        "proactive_daily_cap": record.proactive_daily_cap,
        "explicit_reminders": EXPLICIT_REMINDERS_NOTE,
    }
