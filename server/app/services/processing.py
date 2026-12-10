from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.logger import get_logger
from app.models.ingest import Event
from app.models.processing import Session
from app.services.sessionizer import run_sessionizer

logger = get_logger(__name__)


async def run_processing_pipeline(session: AsyncSession) -> dict:
    """
    Orchestrate the full processing pipeline:
    1. Sessionize un-grouped events
    2. Mark dirty sessions for reprocessing
    """
    result = {
        "sessions_created": 0,
        "sessions_marked_dirty": 0,
    }

    result["sessions_created"] = await run_sessionizer(session)

    result["sessions_marked_dirty"] = await _mark_dirty_sessions(session)

    if result["sessions_created"] or result["sessions_marked_dirty"]:
        await session.commit()

    return result


async def _mark_dirty_sessions(session: AsyncSession) -> int:
    """
    If any events have been superseded, mark their sessions as needing
    reprocessing (status = pending).
    """
    from app.models.processing import TimelineEntry
    from app.models.retrieval import SearchDocument
    from app.services.timeline import event_fingerprint

    statement = select(Session).where(Session.status.in_(["completed", "failed"]), Session.kind == "activity")
    result = await session.execute(statement)
    dirty_sessions = result.scalars().all()

    count = 0
    for ses in dirty_sessions:
        events = list((await session.execute(select(Event).where(
            Event.session_id == ses.id, Event.is_superseded == False,
        ))).scalars())
        document = (await session.execute(select(SearchDocument).join(
            TimelineEntry, TimelineEntry.id == SearchDocument.source_id,
        ).where(TimelineEntry.session_id == ses.id, SearchDocument.source_type == "timeline",
                SearchDocument.is_superseded == False))).scalars().first()
        if document is not None and document.metadata_.get("input_fingerprint") == event_fingerprint(events):
            continue
        if not events and ses.status == "completed":
            continue
        if document is not None and ses.owner_user_id:
            from app.services.memory_dependencies import invalidate

            await invalidate(session, ses.owner_user_id, {("timeline", document.source_id)})
        ses.status = "pending"
        ses.processing_status = "ready"
        ses.retry_count = 0
        session.add(ses)
        count += 1

    return count


async def get_sessions_ready_for_ai(
    session: AsyncSession, limit: int = 10
) -> list[Session]:
    """
    Fetch sessions that are ready for AI enrichment.
    """
    statement = (
        select(Session)
        .where(Session.status == "pending")
        .where(Session.processing_status == "ready")
        .where(Session.owner_user_id.is_not(None))
        .order_by(Session.start_time.asc())
        .limit(limit)
    )
    result = await session.execute(statement)
    return list(result.scalars().all())
