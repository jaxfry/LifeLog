"""Owner-scoped attention policy for passive memory discoveries."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.services.attention import (
    get_attention_settings,
    set_attention_settings,
    weekly_cap_for,
)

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
        "proactive_weekly_cap": weekly_cap_for(settings.proactive_daily_cap),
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
        "proactive_weekly_cap": weekly_cap_for(record.proactive_daily_cap),
        "explicit_reminders": EXPLICIT_REMINDERS_NOTE,
    }


class ProactiveFeedbackBody(BaseModel):
    label: Literal[
        "accepted", "corrected", "wrong", "should_have_stayed_silent",
        "deferred", "dismissed", "ignored", "expired",
    ]


class ProactiveDeferBody(BaseModel):
    when: Literal["tonight", "tomorrow_morning"] = "tomorrow_morning"


async def _owned_proactive(session: AsyncSession, notification_id, user: User):
    from sqlmodel import select

    from app.models.files import Notification
    from app.services.attention import PROACTIVE_KINDS

    notification = await session.scalar(select(Notification).where(
        Notification.id == notification_id,
        Notification.owner_user_id == user.id,
    ))
    if notification is None or notification.kind not in PROACTIVE_KINDS:
        raise HTTPException(status_code=404, detail="Proactive notification not found")
    return notification


@router.post("/notifications/{notification_id}/proactive-feedback")
async def proactive_feedback(
    notification_id: str,
    body: ProactiveFeedbackBody,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Terminal feedback label (§9), incl. "true, but don't push this"."""
    import uuid as _uuid

    from app.services.attention import apply_proactive_label

    try:
        nid = _uuid.UUID(notification_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Proactive notification not found") from exc
    notification = await _owned_proactive(session, nid, user)
    await apply_proactive_label(session, notification, body.label)
    await session.commit()
    return {"id": str(notification.id), "status": notification.status,
            "label": (notification.payload or {}).get("label")}


@router.post("/notifications/{notification_id}/proactive-defer")
async def proactive_defer(
    notification_id: str,
    body: ProactiveDeferBody,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Defer once (tonight / tomorrow morning); a second defer suppresses."""
    import uuid as _uuid

    from app.services.attention import defer_proactive, proactive_defer_time

    try:
        nid = _uuid.UUID(notification_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Proactive notification not found") from exc
    notification = await _owned_proactive(session, nid, user)
    until = await proactive_defer_time(session, user.id, body.when)
    notification, suppressed = await defer_proactive(session, notification, until=until)
    await session.commit()
    return {"id": str(notification.id), "status": notification.status,
            "suppressed": suppressed,
            "scheduled_for": notification.scheduled_for.isoformat(),
            "label": (notification.payload or {}).get("label")}
