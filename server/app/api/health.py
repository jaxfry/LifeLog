import os

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import text

from app.core.database import get_session
from app.core.dependencies import get_current_user
from app.models.auth import User
from app.services.readiness import personal_readiness, storage_readiness

router = APIRouter()


@router.get("/readiness")
async def personal_capabilities(
    session: AsyncSession = Depends(get_session), user: User = Depends(get_current_user),
) -> dict:
    return await personal_readiness(session, user.id)


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.get("/health/live")
async def liveness():
    return {"status": "alive"}


@router.get("/health/ready")
async def readiness(session: AsyncSession = Depends(get_session)):
    try:
        await session.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    redis_ok = True
    try:
        import redis.asyncio as aioredis

        r = aioredis.from_url(
            os.environ.get("REDIS_URL", "redis://localhost:6379")
        )
        await r.ping()
        await r.aclose()
    except Exception:
        redis_ok = False

    storage = storage_readiness()
    storage_ok = storage["status"] == "ok"

    return {
        "status": "ready" if db_ok and redis_ok and storage_ok else "degraded",
        "database": "ok" if db_ok else "unreachable",
        "redis": "ok" if redis_ok else "unreachable",
        "storage": storage,
    }
