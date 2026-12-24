"""A wake client can see one possible answer to one chosen question note."""

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.security import hash_api_key
from app.models.auth import User
from app.models.brief import BriefGrant
from app.models.captures import Capture
from app.models.context import LifeArea
from app.services.attention import AttentionLevel, get_attention_settings
from app.services.context import target_visible
from app.services.question_recall import explicit_notes, pending_note_pair

MAX_BYTES = 512
GRANT_LIFETIME = timedelta(days=7)
ANSWER_LIFETIME = timedelta(hours=24)


class PossibleAnswer(BaseModel):
    question: str
    question_id: uuid.UUID
    quote: str
    answer_id: uuid.UUID
    captured_at: datetime


class WakeBrief(BaseModel):
    moment: Literal["wake"] = "wake"
    possible_answer: PossibleAnswer | None = None


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def issue(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID, question: uuid.UUID,
) -> tuple[BriefGrant, str] | None:
    if not await session.scalar(explicit_notes(owner, area).where(Capture.id == question)):
        return None
    if not await target_visible(session, user_id=owner, area_id=area, target_type="capture", target_id=question):
        return None
    token = "wake_" + secrets.token_urlsafe(32)
    grant = BriefGrant(owner_user_id=owner, area_id=area, question_id=question,
                       token_hash=hash_api_key(token), expires_at=_utcnow() + GRANT_LIFETIME)
    session.add(grant)
    await session.commit()
    return grant, token


async def authenticate(session: AsyncSession, token: str | None) -> BriefGrant | None:
    if not token or not token.startswith("wake_"):
        return None
    return await session.scalar(select(BriefGrant).join(
        User, User.id == BriefGrant.owner_user_id,
    ).join(LifeArea, LifeArea.id == BriefGrant.area_id).join(Capture, Capture.id == BriefGrant.question_id).where(
        BriefGrant.token_hash == hash_api_key(token), BriefGrant.expires_at > _utcnow(),
        User.is_active == True, LifeArea.is_active == True, LifeArea.user_id == User.id, Capture.user_id == User.id,
    ))


async def compile_wake(session: AsyncSession, grant: BriefGrant) -> WakeBrief:
    owner = grant.owner_user_id
    if (await get_attention_settings(session, owner)).level == AttentionLevel.OFF:
        return WakeBrief()
    item = await pending_note_pair(session, owner=owner, area=grant.area_id, question_id=grant.question_id)
    now = _utcnow()
    if not item or not (item["asked_at"] < item["occurred_at"] <= now
                        and now - item["occurred_at"] < ANSWER_LIFETIME):
        return WakeBrief()
    result = WakeBrief(possible_answer=PossibleAnswer(
        question=item["question"], question_id=grant.question_id, quote=item["quote"],
        answer_id=item["capture_id"], captured_at=item["occurred_at"].replace(tzinfo=UTC),
    ))
    # UTF-8 bytes upper-bound byte BPE tokens, including escaping and citations.
    # Never truncate a quote, which could reverse its meaning.
    if len(result.model_dump_json().encode()) > MAX_BYTES:
        return WakeBrief()
    return result
