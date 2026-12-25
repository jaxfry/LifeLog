"""Secret-safe operational and School capability readiness checks."""

import shutil
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.files import UPLOAD_DIR


def storage_readiness(path: Path = UPLOAD_DIR) -> dict[str, object]:
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=".lifelog-ready-", dir=path):
            pass
        usage = shutil.disk_usage(path)
        free_gb = round(usage.free / (1024**3), 2)
        return {
            "status": "ok" if free_gb >= 5 else "low_space",
            "writable": True,
            "free_gb": free_gb,
        }
    except OSError:
        return {"status": "unwritable", "writable": False, "free_gb": None}


def ai_provider_configured() -> bool:
    from app.core.config import settings

    return any(
        (
            settings.OPENCODE_ZEN_API_KEY,
            settings.OPENROUTER_API_KEY,
            settings.HACK_CLUB_AI_API_KEY,
            settings.GEMINI_API_KEY,
        )
    )


async def personal_readiness(session: AsyncSession, owner_user_id: uuid.UUID) -> dict:
    """Report usable core paths and partial processing without asserting complete life coverage."""
    from app.models.captures import Capture, ProcessingJob
    from app.models.sources import SourceConnection
    from app.services.model_router import model_router

    storage = storage_readiness()
    jobs = dict((await session.execute(select(ProcessingJob.status, func.count(ProcessingJob.id)).join(
        Capture, Capture.id == ProcessingJob.capture_id
    ).where(Capture.user_id == owner_user_id).group_by(ProcessingJob.status))).all())
    sources = (await session.execute(select(SourceConnection).where(
        SourceConnection.user_id == owner_user_id, SourceConnection.is_active == True,
    ).order_by(SourceConnection.created_at).limit(100))).scalars().all()
    pending = sum(jobs.get(status, 0) for status in ("pending", "running"))
    from app.services.capture_failures import processing_health

    health = await processing_health(session, owner_user_id)
    return {
        "generated_at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
        "status": "attention" if storage["status"] != "ok" or jobs.get("failed", 0) else (
            "processing" if pending else "ready"
        ),
        "capabilities": {
            "typed_input": {"status": "ready", "requires_ai_provider": False,
                            "requires_course_selection": False, "endpoint": "/api/v1/input"},
            "rewind": {"status": "ready", "endpoint": "/api/v1/history"},
            "current_work": {"status": "ready", "endpoint": "/api/v1/workload"},
            "multimodal_storage": storage,
            "models": model_router.readiness(),
        },
        "processing_jobs_by_status": jobs,
        "processing_health": health,
        "sources": [{"id": str(source.id), "name": source.name, "status": source.status,
                     "last_success_at": source.last_sync_completed_at.isoformat()
                     if source.last_sync_completed_at else None,
                     "has_sync_error": bool(source.last_sync_error)} for source in sources],
        "complete_coverage": False, "lesson_recording_required": False,
        "device_notification_permission": "requires_device_check",
        "coverage_warning": "Saved and connected observations only; uncaptured announcements remain unknown",
    }
