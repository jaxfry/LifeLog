from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from central_server.api_service import schemas
from central_server.api_service.auth import require_auth
from central_server.api_service.core.database import get_db
from central_server.api_service.core.processing import processing_manager
from central_server.api_service.core.settings import settings
from central_server.db.models import Event, TimelineSourceEvent

router = APIRouter()


@router.get("/status", response_model=schemas.SystemStatus)
async def get_system_status(
    _: str = Depends(require_auth), db: AsyncSession = Depends(get_db)
):
    """
    Get the current status of the unified LifeLog server, including database
    connectivity, pending unprocessed event count, and scheduler state.
    """
    database_connected = True
    events_pending = 0
    try:
        await db.execute(text("SELECT 1"))
        linked_event_ids = select(TimelineSourceEvent.event_id).distinct()
        pending_result = await db.execute(
            select(func.count(Event.id)).where(Event.id.not_in(linked_event_ids))
        )
        events_pending = int(pending_result.scalar_one() or 0)
    except Exception:
        database_connected = False

    running_days = [d.isoformat() for d in processing_manager.running_days]
    return schemas.SystemStatus(
        status="ok" if database_connected else "degraded",
        version=settings.VERSION,
        database_connected=database_connected,
        last_processed_time=processing_manager.last_processed_time,
        events_pending=events_pending,
        scheduler_running=processing_manager.is_scheduler_running,
        processing_in_progress=len(running_days) > 0,
        running_days=running_days,
    )


@router.post("/process-now", response_model=schemas.ProcessNowResponse)
async def trigger_processing(
    target_date: Optional[date] = Query(
        None,
        description="Optional local date (YYYY-MM-DD) to process. Defaults to today in LOCAL_TZ.",
    ),
    _: str = Depends(require_auth),
):
    """
    Trigger on-demand batch processing in the background with per-day overlap protection.
    """
    run_status, resolved_day, message = processing_manager.trigger_background_processing(
        target_day=target_date
    )
    return schemas.ProcessNowResponse(
        status=run_status,
        message=message,
        target_date=resolved_day,
    )
