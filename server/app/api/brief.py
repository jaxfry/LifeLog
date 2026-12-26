import uuid
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.core.rate_limit import limiter
from app.models.auth import User
from app.models.brief import BriefGrant, SuppressedTopic
from app.services import brief

router = APIRouter()
bearer = HTTPBearer(auto_error=False, scheme_name="WakeBrief")
NO_STORE = {"Cache-Control": "private, no-store"}


class GrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    area_id: uuid.UUID
    question_id: uuid.UUID
    subject_id: uuid.UUID | None = None


class GrantInfo(GrantRequest):
    id: uuid.UUID
    expires_at: datetime


class IssuedGrant(GrantInfo):
    token: str


def _info(grant: BriefGrant) -> GrantInfo:
    return GrantInfo(id=grant.id, area_id=grant.area_id, question_id=grant.question_id,
                     subject_id=grant.subject_id,
                     expires_at=grant.expires_at.replace(tzinfo=UTC))


@router.post("/brief/grants", status_code=201)
@limiter.limit("20/minute")
async def issue_grant(
    request: Request, response: Response, body: GrantRequest,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> IssuedGrant:
    issued = await brief.issue(session, owner=user.id, area=body.area_id,
                               question=body.question_id, subject=body.subject_id)
    if issued is None:
        raise HTTPException(status_code=404, detail="No shareable question note in this area")
    grant, token = issued
    response.headers.update(NO_STORE)
    return IssuedGrant(**_info(grant).model_dump(), token=token)


@router.get("/brief/grants")
async def list_grants(
    response: Response, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> list[GrantInfo]:
    response.headers.update(NO_STORE)
    grants = await session.scalars(select(BriefGrant).where(
        BriefGrant.owner_user_id == user.id, BriefGrant.expires_at > datetime.now(UTC).replace(tzinfo=None),
    ).order_by(BriefGrant.created_at.desc()))
    return [_info(grant) for grant in grants]


@router.delete("/brief/grants/{grant_id}", status_code=204)
async def revoke_grant(
    grant_id: uuid.UUID, session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> None:
    grant = await session.get(BriefGrant, grant_id)
    if grant is None or grant.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="Grant not found")
    await session.delete(grant)
    await session.commit()


@router.get("/brief", response_model=brief.WakeBrief)
@limiter.limit("60/minute")
async def wake_brief(
    request: Request, moment: Literal["wake"], credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: AsyncSession = Depends(get_session),
) -> Response:
    grant = await brief.authenticate(session, credentials.credentials if credentials else None)
    if not grant:
        raise HTTPException(status_code=401, detail="Invalid or expired brief grant",
                            headers={**NO_STORE, "WWW-Authenticate": "Bearer"})
    result = await brief.compile_wake(session, grant)
    return Response(result.model_dump_json(), media_type="application/json", headers=NO_STORE)


class SuppressionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: str = Field(min_length=2, max_length=200)
    reason: str | None = Field(default=None, max_length=500)


class SuppressionInfo(BaseModel):
    id: uuid.UUID
    pattern: str
    reason: str | None
    created_at: datetime


def _suppression_info(row: SuppressedTopic) -> SuppressionInfo:
    return SuppressionInfo(
        id=row.id, pattern=row.pattern, reason=row.reason,
        created_at=row.created_at.replace(tzinfo=UTC),
    )


@router.post("/brief/suppressions", status_code=201)
@limiter.limit("60/minute")
async def create_suppression(
    request: Request, response: Response, body: SuppressionRequest,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> SuppressionInfo:
    """'Stop mentioning X': hide a topic from briefs and agent recall.

    Owner-scoped, listed below, and revocable by deleting the rule; the
    underlying memory is never touched.
    """
    pattern = " ".join(body.pattern.split())
    from app.services.brief_quality import folded_pattern_length

    if folded_pattern_length(pattern) < 2:
        raise HTTPException(
            status_code=422,
            detail="Pattern needs at least two letters or digits to match on")
    from sqlalchemy import func

    count = await session.scalar(select(func.count()).select_from(SuppressedTopic).where(
        SuppressedTopic.owner_user_id == user.id))
    if count is not None and count >= 200:
        raise HTTPException(status_code=409, detail="Suppression limit reached (200)")
    existing = await session.scalar(select(SuppressedTopic).where(
        SuppressedTopic.owner_user_id == user.id, SuppressedTopic.pattern == pattern,
    ))
    if existing is not None:
        response.headers.update(NO_STORE)
        return _suppression_info(existing)
    row = SuppressedTopic(owner_user_id=user.id, pattern=pattern, reason=body.reason)
    session.add(row)
    await session.flush()
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=user.id, actor_type="owner",
        action="suppression_created", target_type="suppressed_topic",
        target_id=row.id,
        # No pattern hash/length: unsalted hashes of short topics are
        # dictionary-reversible, so they would not be content-free.
        detail={},
    )
    await session.commit()
    response.headers.update(NO_STORE)
    return _suppression_info(row)


@router.get("/brief/suppressions")
async def list_suppressions(
    response: Response, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> list[SuppressionInfo]:
    response.headers.update(NO_STORE)
    rows = await session.scalars(select(SuppressedTopic).where(
        SuppressedTopic.owner_user_id == user.id,
    ).order_by(SuppressedTopic.created_at))
    return [_suppression_info(row) for row in rows]


@router.delete("/brief/suppressions/{suppression_id}", status_code=204)
async def delete_suppression(
    suppression_id: uuid.UUID, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> None:
    row = await session.get(SuppressedTopic, suppression_id)
    if row is None or row.owner_user_id != user.id:
        raise HTTPException(status_code=404, detail="Suppression not found")
    from app.services.audit import record_audit

    await record_audit(
        session, owner_user_id=user.id, actor_type="owner",
        action="suppression_deleted", target_type="suppressed_topic",
        target_id=row.id,
        detail={},
    )
    await session.delete(row)
    await session.commit()
