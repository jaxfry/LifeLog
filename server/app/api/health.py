import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select, text

from app.core.config import settings
from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.services.readiness import personal_readiness, storage_readiness

router = APIRouter()


class InterpretationSource(BaseModel):
    type: Literal["event", "capture", "evidence_document"]
    id: uuid.UUID


class ReconsiderationRequest(BaseModel):
    sources: list[InterpretationSource] = Field(min_length=1, max_length=100)
    mode: Literal["incremental", "consolidation", "reflection"] = "consolidation"
    life_area_id: uuid.UUID | None = None
    idempotency_key: str = Field(min_length=1, max_length=200)


@router.post("/intelligence/reconsider", status_code=202)
async def reconsider_evidence(
    body: ReconsiderationRequest, session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.context import get_owned_area
    from app.services.incremental import queue_mature_scopes, request_reconsideration

    if body.life_area_id and not await get_owned_area(session, body.life_area_id, user.id):
        raise HTTPException(status_code=404, detail="Life Area unavailable")
    try:
        scope = await request_reconsideration(session, owner=user.id, area=body.life_area_id,
            sources=[(source.type, source.id) for source in body.sources], mode=body.mode,
            request_key=body.idempotency_key)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await queue_mature_scopes(session)
    await session.commit()
    return {"scope_id": str(scope.id), "status": scope.status}


@router.get("/intelligence/status")
async def intelligence_status(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    from app.models.captures import ProcessingJob
    from app.models.intelligence import DirtyScope
    from app.services.context import target_visible
    from app.services.usage_accounting import monthly_usage

    rows = (await session.execute(select(ProcessingJob).join(
        DirtyScope, DirtyScope.id == ProcessingJob.target_id,
    ).where(DirtyScope.owner_user_id == user.id, ProcessingJob.stage == "incremental_interpretation")
        .order_by(ProcessingJob.created_at.desc()).limit(100))).scalars().all()
    rows = [row for row in rows if await target_visible(
        session, user_id=user.id, target_type="dirty_scope", target_id=row.target_id, area_id=None,
    )]
    pending = (await session.execute(select(DirtyScope).where(
        DirtyScope.owner_user_id == user.id, DirtyScope.reason.startswith("incremental:"),
        DirtyScope.status == "pending",
    ).order_by(DirtyScope.created_at).limit(100))).scalars().all()
    pending = [scope for scope in pending if await target_visible(
        session, user_id=user.id, target_type="dirty_scope", target_id=scope.id, area_id=None,
    )]
    return {"enabled": settings.INCREMENTAL_INTELLIGENCE_ENABLED,
            "usage": await monthly_usage(session, user.id), "complete_coverage": False,
            "waiting_scopes": [{"id": str(scope.id), "source_count": len(scope.source_refs),
                                "quiet_until": scope.quiet_until} for scope in pending],
            "recent_jobs": [{"id": str(row.id), "status": row.status, "attempts": row.attempts,
                             "available_at": row.available_at, "result": row.output_refs,
                             "error_type": row.error_type} for row in rows]}


@router.get("/intelligence/runs/{run_id}")
async def intelligence_run(
    run_id: uuid.UUID, life_area_id: uuid.UUID | None = None,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    from app.models.intelligence import DerivationRun
    from app.services.context import target_visible

    run = await session.get(DerivationRun, run_id)
    if run is None or run.owner_user_id != user.id or not await target_visible(
        session, user_id=user.id, target_type="derivation_run", target_id=run_id, area_id=life_area_id,
    ):
        raise HTTPException(status_code=404, detail="Run unavailable")
    return {"id": str(run.id), "purpose": run.purpose, "status": run.status,
            "provider": run.provider, "model": run.model, "result": run.output_refs}


@router.get("/intelligence/meter")
async def intelligence_meter(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    """Per-purpose cost meter: charged vs shadow, caps, degradation rung."""
    from app.services.cost_controls import meter

    return await meter(session, user.id)


@router.get("/features")
async def ui_features(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    """Per-owner: School nav only for ratified/legacy/force-enabled owners.

    Default (auto) mode is off for a non-school life; a merely proposed
    school does not earn nav until ratified.
    """
    if settings.SCHOOL_ENABLED is False:
        return {"school": False}
    if settings.SCHOOL_ENABLED is True:
        return {"school": True}
    from app.services.school_activation import school_visible

    return {"school": await school_visible(session, user.id)}


@router.get("/readiness")
async def personal_capabilities(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    return await personal_readiness(session, user.id)


class StuckSweepRequest(BaseModel):
    threshold_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 7)


@router.get("/health/processing")
async def processing_health(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    """Secret-free setup + stuck-capture visibility for the signed-in owner.

    Reports whether a vision model deployment exists, whether tesseract is
    available, whether an LLM is configured, and how many of the owner's
    captures are stuck pending beyond the threshold — so a blank env var is
    visible before homework photos vanish into limbo. Booleans and counts
    only; never keys, URLs, or model credentials.
    """
    from app.services.capture_failures import processing_health as health_report

    return await health_report(session, user.id)


@router.post("/health/processing/sweep")
async def sweep_stuck(
    body: StuckSweepRequest | None = None,
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    """Surface stuck captures loudly and reclaim the owner's stuck jobs."""
    from datetime import timedelta

    from app.services.capture_failures import sweep_stuck_captures
    from app.services.workflows import recover_interrupted_jobs

    threshold = timedelta(minutes=body.threshold_minutes) if body and body.threshold_minutes else None
    # Reclaim first: a lease-less/expired running job goes back to pending
    # with a fresh dispatch (or fails loudly), so the capture sweep below
    # only surfaces captures that still have no live work coming.
    reclaimed = await recover_interrupted_jobs(
        session, threshold=threshold, user_id=user.id,
    )
    surfaced = await sweep_stuck_captures(session, user_id=user.id, threshold=threshold)
    await session.commit()
    return {"surfaced_capture_ids": [str(capture_id) for capture_id in surfaced],
            "surfaced_count": len(surfaced),
            "reclaimed_job_count": reclaimed}


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.get("/health/live")
async def liveness():
    return {"status": "alive"}


@router.get("/health/ready")
async def readiness(response: Response, session: AsyncSession = Depends(get_session)) -> dict:
    try:
        await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    redis_ok = True
    try:
        import redis.asyncio as aioredis

        r = aioredis.from_url(
            settings.REDIS_URL, socket_connect_timeout=2, socket_timeout=2,
        )
        try:
            await r.ping()
        finally:
            await r.aclose()
    except Exception:
        redis_ok = False

    storage = storage_readiness()
    storage_ok = storage["status"] == "ok"
    if not (db_ok and redis_ok and storage_ok):
        response.status_code = 503

    from app.services.capture_failures import config_health

    return {
        "status": "ready" if db_ok and redis_ok and storage_ok else "degraded",
        "database": "ok" if db_ok else "unreachable",
        "redis": "ok" if redis_ok else "unreachable",
        "storage": storage,
        # Config booleans only (no secrets): a missing vision model or
        # tesseract binary is a setup problem operators should see here,
        # even though it does not make the API itself unready.
        "processing": config_health(),
    }


@router.get("/intelligence/day")
async def intelligence_day(
    day: date, timezone: str = "UTC", session: AsyncSession = Depends(get_session),
    user: User = Depends(get_current_user),
) -> dict:
    from app.services.processing_coverage import day_report

    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Unknown timezone") from exc
    start = datetime.combine(day, time(), zone).astimezone(UTC).replace(tzinfo=None)
    end = datetime.combine(day + timedelta(days=1), time(), zone).astimezone(UTC).replace(tzinfo=None)
    return await day_report(session, user.id, start, end)
