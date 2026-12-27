from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.api import (
    admin,
    ai_chat,
    analytics,
    anylife,
    assistant_context,
    attention,
    auth,
    brief,
    captures,
    client,
    commitments,
    data,
    devices,
    experience,
    extensions,
    files,
    health,
    history,
    inbox,
    inference,
    ingest,
    kernel,
    life_areas,
    mcp,
    model_status,
    onboarding,
    open_loops,
    proposals,
    ratification,
    search,
    sources,
    subjects,
    summaries,
    timeline,
    voice,
    workload,
)
from app.composition import configure_life_areas
from app.core.config import school_module_composed, settings
from app.core.database import async_session_factory, close_db, init_db
from app.core.logger import get_logger, setup_logging
from app.core.rate_limit import limiter

configure_life_areas()

setup_logging(log_level=settings.LOG_LEVEL, log_file=settings.LOG_FILE)
logger = get_logger(__name__)


async def _run_scheduled_sessionizer():
    """APScheduler job: run the processing pipeline."""
    async with async_session_factory() as session:
        from app.services.processing import run_processing_pipeline

        result = await run_processing_pipeline(session)
        if result["sessions_created"] or result["sessions_marked_dirty"]:
            logger.info("Scheduled processing: %s", result)


async def _run_shared_source_sweep() -> None:
    """APScheduler job (CB): shared-source quarantine + pre-BX backfill.

    Bounded per user, quarantine-only, explicit corrections never
    overridden; held obligations stay tracked, never briefed/pushed.
    """
    if not settings.SHARED_SOURCE_SWEEP_ENABLED:
        return
    from app.services.shared_device import run_scheduled_sweep

    async with async_session_factory() as session:
        result = await run_scheduled_sweep(session)
    if result["quarantined"] or result["released"] or result["errors"]:
        logger.info("Shared-source sweep: %s", result)


async def _run_push_plan_scheduler() -> None:
    """APScheduler job (CM): apply the CA whole-cap push plan.

    Bounded per owner, idempotent, failure-isolated; materializes
    through ensure_due_reminder / escalation sweep so quiet/night,
    cap-0 and quarantine guards re-check at minting. Counts only
    in the log -- never titles.
    """
    if not settings.PUSH_PLAN_SCHEDULER_ENABLED:
        return
    from app.services.push_plan_scheduler import run_push_plan_sweep

    async with async_session_factory() as session:
        result = await run_push_plan_sweep(
            session,
            owner_limit=settings.PUSH_PLAN_OWNER_LIMIT,
            per_owner_plan_limit=settings.PUSH_PLAN_PER_OWNER_LIMIT,
        )
    if result["materialized"] or result["displaced"] or result["errors"]:
        logger.info("Push-plan scheduler: %s", result)


async def _run_scheduled_timeline():
    """APScheduler job: generate timeline entries for pending sessions."""
    if settings.INCREMENTAL_INTELLIGENCE_ENABLED:
        # The incremental agent owns semantic activities in this mode. Recorded
        # history and mechanical sessions remain usable independently of AI.
        return
    async with async_session_factory() as session:
        from app.services.timeline import process_pending_sessions

        count = await process_pending_sessions(session)
        if count:
            logger.info("Timeline: generated %d entries", count)


async def _run_scheduled_summary():
    """APScheduler job: generate an isolated daily summary for each owner."""
    async with async_session_factory() as session:
        from sqlmodel import select

        from app.models.captures import Capture
        from app.models.processing import DailySummary, TimelineEntry
        from app.services.summarizer import _capture_logical_date, generate_daily_summary

        today = datetime.now(UTC).strftime("%Y-%m-%d")
        days = set((await session.execute(select(TimelineEntry.owner_user_id, TimelineEntry.logical_date).where(
            TimelineEntry.owner_user_id.is_not(None), TimelineEntry.logical_date.is_not(None),
            TimelineEntry.is_summarized == False,
        ).distinct().limit(100))).all())
        # Include note/photo/audio days without activity entries, and local dates
        # outside UTC today. Late ingestion uses capture time, not arrival time.
        captures = (await session.execute(select(Capture).where(
            Capture.updated_at >= datetime.now(UTC).replace(tzinfo=None) - timedelta(days=2),
            Capture.status.in_(["ready", "partially_ready", "awaiting_review"]),
        ).order_by(Capture.updated_at.desc()).limit(500))).scalars().all()
        days.update((capture.user_id, _capture_logical_date(capture)) for capture in captures)
        for owner_user_id, day in sorted(days, key=lambda pair: (pair[1], str(pair[0])))[:20]:
            await generate_daily_summary(
                session,
                day,
                owner_user_id=owner_user_id,
            )
        pending = list((await session.execute(select(DailySummary).where(
            DailySummary.status.in_(["ready", "failed"]), DailySummary.owner_user_id.is_not(None),
        ).order_by(DailySummary.logical_date).limit(20))).scalars())
        for summary in pending:
            await generate_daily_summary(session, summary.logical_date, owner_user_id=summary.owner_user_id)
        logger.info("Daily summary sweep for %s (%d candidate days)", today, len(days))


async def _run_pending_day_stories() -> None:
    from sqlalchemy import or_
    from sqlmodel import select

    from app.models.processing import DailySummary
    from app.services.summarizer import generate_daily_summary

    now = datetime.now(UTC).replace(tzinfo=None)
    async with async_session_factory() as session:
        pending = (await session.execute(select(DailySummary).where(
            DailySummary.status.in_(["ready", "failed"]), DailySummary.owner_user_id.is_not(None),
            or_(
                DailySummary.summary_text == "",
                DailySummary.last_touched_at <= now - timedelta(minutes=2),
                DailySummary.updated_at <= now - timedelta(minutes=10),
            ),
        ).order_by(DailySummary.last_touched_at).limit(10))).scalars().all()
        for summary in pending:
            await generate_daily_summary(session, summary.logical_date, owner_user_id=summary.owner_user_id)


async def _run_scheduled_embeddings():
    """Enrich lexical recall documents without blocking ingestion."""
    async with async_session_factory() as session:
        from app.services.retrieval import embed_pending_documents

        count = await embed_pending_documents(session, limit=100)
        await session.commit()
        if count:
            logger.info("Generated embeddings for %d recall documents", count)


async def _run_upload_cleanup():
    """Expire abandoned resumable uploads and reclaim temporary storage."""
    async with async_session_factory() as session:
        from app.services.uploads import expire_upload_sessions

        count = await expire_upload_sessions(session)
        if count:
            logger.info("Expired %d abandoned upload sessions", count)


async def _run_workflow_outbox() -> None:
    """Nudge the worker to deliver work persisted during request transactions."""
    pool = getattr(app.state, "arq_pool", None)
    if pool is not None:
        await pool.enqueue_job("task_dispatch_workflow_outbox", _job_id="workflow-outbox-dispatch")


async def _run_consolidation() -> None:
    """Run scheduled gap checks and optional LLM memory synthesis when enabled."""
    async with async_session_factory() as session:
        from app.services.consolidation import consolidate_dirty_scopes

        count = await consolidate_dirty_scopes(
            session, allow_llm_synthesis=settings.AUTOMATIC_MEMORY_SYNTHESIS_ENABLED
        )
        await session.commit()
        from app.services.investigation import investigate_pending_gaps

        await investigate_pending_gaps(session)
        if count:
            logger.info("Consolidated %d dirty memory scope(s)", count)


async def _run_inference_triggers() -> None:
    """Consume mature inference:* dirty scopes (corrections, claims)."""
    if not settings.INFERENCE_ENABLED:
        return
    async with async_session_factory() as session:
        from app.services.inference_wiring import consume_inference_dirty_scopes

        result = await consume_inference_dirty_scopes(session)
        await session.commit()
        if result["owners_run"] or result["owners_failed"]:
            logger.info("Inference dirty-scope triggers: %s", result)


async def _run_nightly_inference() -> None:
    """Nightly structure inference; real reference time drives dormancy."""
    if not settings.INFERENCE_ENABLED:
        return
    async with async_session_factory() as session:
        from app.services.inference_wiring import run_nightly_inference

        result = await run_nightly_inference(session)
        if result["owners"]:
            logger.info(
                "Nightly inference: %d owner(s), %d failed",
                result["owners"], result["failed"],
            )


async def _run_model_nightly() -> None:
    """Nightly model lanes (BO adjudication + BU stakes/brief/asks).

    Runs after deterministic inference so the seed is fresh. Each lane
    obeys its own default-off MODEL_*_ENABLED flag inside
    run_model_nightly_lanes; model-down queues durably (stale banner)
    and T0 surfaces are untouched.
    """
    from app.services.model_wiring import any_nightly_enabled

    if not any_nightly_enabled():
        return
    async with async_session_factory() as session:
        from app.services.model_wiring import run_model_nightly_lanes

        result = await run_model_nightly_lanes(session)
        logger.info("Nightly model lanes: %s", {
            lane: (value.get("owners") if isinstance(value, dict) else None)
            for lane, value in result.items() if lane != "enabled"
        })


async def _run_capture_extraction() -> None:
    """BU: recent self note captures -> BN obligation extraction.

    Default off (MODEL_EXTRACTION_ENABLED); egress-ledgered per call
    inside the sweep, uncertain dates card, nothing auto-plans.
    """
    if not settings.MODEL_EXTRACTION_ENABLED:
        return
    async with async_session_factory() as session:
        from app.services.model_wiring import run_extraction_sweep

        result = await run_extraction_sweep(session)
        if result["captures"]:
            logger.info(
                "Capture extraction sweep: %d capture(s), %d failed",
                result["captures"], result["failed"],
            )


async def _run_school_notifications() -> None:
    async with async_session_factory() as session:
        from app.services.notifications import schedule_school_notifications

        count = await schedule_school_notifications(session)
        await session.commit()
        if count:
            logger.info("Scheduled %d School notification(s)", count)


async def _run_apns_push_sweep() -> None:
    # CH2: no-op unless APNs env-configured; wakes routed phones so a
    # reminder created elsewhere reaches a phone that stays closed.
    async with async_session_factory() as session:
        from app.services.apns import sweep_due_pushes

        attempted = await sweep_due_pushes(session)
        await session.commit()
        if attempted:
            logger.info("APNs sweep attempted %d push(es)", attempted)


async def _run_school_timetables() -> None:
    async with async_session_factory() as session:
        from app.services.school import materialize_upcoming_meetings

        count = await materialize_upcoming_meetings(session)
        await session.commit()
        if count:
            logger.info("Materialized %d upcoming class meeting(s)", count)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting LifeLog server...")

    await init_db()
    logger.info("Database initialized")

    async with async_session_factory() as session:
        from app.core.extension_utils import sync_extensions_db
        from app.services.prompts import seed_default_prompts

        await sync_extensions_db(session)
        await seed_default_prompts(session)
    logger.info("Default prompts seeded")

    arq_pool = None
    try:
        from arq import create_pool
        from arq.connections import RedisSettings

        arq_pool = await create_pool(
            RedisSettings.from_dsn(settings.REDIS_URL),
            retry=0,
        )
        app.state.arq_pool = arq_pool
        logger.info("Connected to Redis")
    except Exception:
        logger.exception("Redis unavailable — background workers disabled")

    scheduler = None
    try:
        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        scheduler = AsyncIOScheduler()
        scheduler.add_job(
            _run_scheduled_sessionizer,
            "interval",
            minutes=settings.SESSIONIZER_INTERVAL_MINUTES,
            id="sessionizer",
            replace_existing=True,
        )
        scheduler.add_job(
            _run_scheduled_timeline,
            "interval",
            minutes=settings.SESSIONIZER_INTERVAL_MINUTES,
            id="timeline",
            replace_existing=True,
        )
        scheduler.add_job(
            _run_scheduled_summary,
            "cron",
            hour=settings.SUMMARY_CRON_HOUR,
            minute=settings.SUMMARY_CRON_MINUTE,
            id="daily_summary",
            replace_existing=True,
        )
        scheduler.add_job(
            _run_pending_day_stories,
            "interval",
            minutes=2,
            id="pending_day_stories",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _run_scheduled_embeddings,
            "interval",
            minutes=5,
            id="retrieval_embeddings",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _run_upload_cleanup,
            "interval",
            hours=1,
            id="upload_cleanup",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _run_workflow_outbox,
            "interval",
            seconds=15,
            id="workflow_outbox",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _run_consolidation,
            "interval",
            minutes=15,
            id="memory_consolidation",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _run_inference_triggers,
            "interval",
            minutes=settings.INFERENCE_TRIGGER_INTERVAL_MINUTES,
            id="inference_triggers",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _run_nightly_inference,
            "cron",
            hour=settings.INFERENCE_CRON_HOUR,
            minute=settings.INFERENCE_CRON_MINUTE,
            id="inference_nightly",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _run_model_nightly,
            "cron",
            hour=settings.MODEL_NIGHTLY_CRON_HOUR,
            minute=settings.MODEL_NIGHTLY_CRON_MINUTE,
            id="model_nightly_adjudication",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _run_capture_extraction,
            "interval",
            minutes=settings.MODEL_EXTRACTION_INTERVAL_MINUTES,
            id="capture_extraction",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        if school_module_composed():
            scheduler.add_job(
                _run_school_notifications,
                "interval",
                minutes=5,
                id="school_notifications",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
            scheduler.add_job(
                _run_school_timetables,
                "interval",
                hours=12,
                id="school_timetables",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
            )
        from app.services.shared_device import register_shared_source_sweep

        register_shared_source_sweep(
            scheduler,
            enabled=settings.SHARED_SOURCE_SWEEP_ENABLED,
            interval_minutes=settings.SHARED_SOURCE_SWEEP_INTERVAL_MINUTES,
            runner=_run_shared_source_sweep,
        )
        from app.services.push_plan_scheduler import (
            register_push_plan_scheduler,
        )

        register_push_plan_scheduler(
            scheduler,
            enabled=settings.PUSH_PLAN_SCHEDULER_ENABLED,
            interval_minutes=settings.PUSH_PLAN_INTERVAL_MINUTES,
            runner=_run_push_plan_scheduler,
        )
        scheduler.add_job(
            _run_apns_push_sweep,
            "interval",
            minutes=5,
            id="apns_push_sweep",
            replace_existing=True,
            max_instances=1,
            coalesce=True
        )
        from app.services.extension_runtime import configure_extension_pollers

        poller_count = await configure_extension_pollers(scheduler, arq_pool)
        scheduler.start()
        app.state.scheduler = scheduler
        logger.info(
            "Scheduler started (sessionizer every %d min)",
            settings.SESSIONIZER_INTERVAL_MINUTES,
        )
        logger.info("Configured %d extension pollers", poller_count)
    except Exception:
        logger.warning("Scheduler unavailable")

    yield

    if scheduler is not None:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler stopped")
    if arq_pool is not None:
        await arq_pool.close()
        logger.info("Redis connection closed")
    await close_db()
    logger.info("Shutdown complete")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=settings.ALLOWED_HOSTS.split(","),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router, prefix="/api/v1", tags=["health"])
app.include_router(inbox.router, prefix="/api/v1", tags=["inbox"])
app.include_router(inference.router, prefix="/api/v1", tags=["inference"])
app.include_router(attention.router, prefix="/api/v1", tags=["attention"])
app.include_router(auth.router, prefix="/api/v1", tags=["auth"])
app.include_router(brief.router, prefix="/api/v1", tags=["brief"])
app.include_router(open_loops.router, prefix="/api/v1", tags=["open-loops"])
app.include_router(anylife.router, prefix="/api/v1", tags=["anylife"])
app.include_router(mcp.router, prefix="/api/v1", tags=["mcp"])
app.include_router(model_status.router, prefix="/api/v1", tags=["model"])
app.include_router(proposals.router, prefix="/api/v1", tags=["proposals"])
app.include_router(ratification.router, prefix="/api/v1", tags=["ratification"])
app.include_router(voice.router, prefix="/api/v1", tags=["voice"])
app.include_router(onboarding.router, prefix="/api/v1", tags=["onboarding"])
app.include_router(devices.router, prefix="/api/v1", tags=["devices"])
app.include_router(ingest.router, prefix="/api/v1", tags=["ingestion"])
app.include_router(timeline.router, prefix="/api/v1", tags=["timeline"])
app.include_router(summaries.router, prefix="/api/v1", tags=["summaries"])
app.include_router(admin.router, prefix="/api/v1", tags=["admin"])
app.include_router(data.router, prefix="/api/v1", tags=["data"])
app.include_router(assistant_context.router, prefix="/api/v1", tags=["assistant context"])
app.include_router(experience.router, prefix="/api/v1", tags=["experience"])
app.include_router(history.router, prefix="/api/v1", tags=["history"])
app.include_router(workload.router, prefix="/api/v1", tags=["workload"])
app.include_router(search.router, prefix="/api/v1/search", tags=["search"])
app.include_router(ai_chat.router, prefix="/api/v1/ai", tags=["ai"])
app.include_router(analytics.router, prefix="/api/v1/analytics", tags=["analytics"])
app.include_router(extensions.router, prefix="/api/v1", tags=["extensions"])
app.include_router(files.router, prefix="/api/v1/files", tags=["files"])
app.include_router(client.router, prefix="/api/v1", tags=["client"])
app.include_router(commitments.router, prefix="/api/v1", tags=["commitments"])
app.include_router(kernel.router, prefix="/api/v1/kernel", tags=["kernel"])
app.include_router(life_areas.router, prefix="/api/v1", tags=["life-areas"])
app.include_router(captures.router, prefix="/api/v1", tags=["captures"])
app.include_router(sources.router, prefix="/api/v1", tags=["sources"])
app.include_router(subjects.router, prefix="/api/v1", tags=["subjects"])
if school_module_composed():
    from app.api import school

    app.include_router(school.router, prefix="/api/v1", tags=["school"])

if not settings.SECRET_KEY or settings.SECRET_KEY == "change-this-to-a-random-secret-key":
    if not settings.DEBUG:
        raise RuntimeError(
            "SECRET_KEY must be set in production. "
            "Generate one with: python -c 'import secrets; print(secrets.token_hex(32))'"
        )
    logger.warning("Using default SECRET_KEY — not suitable for production")


@app.get("/")
async def root():
    return {
        "message": "LifeLog API",
        "version": settings.APP_VERSION,
    }
