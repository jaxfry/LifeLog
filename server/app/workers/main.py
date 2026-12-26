import os
import traceback
from uuid import UUID

from arq.connections import RedisSettings
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.database import engine
from app.core.logger import get_logger
from app.services.extension_runtime import poll_extension, poll_source_connection
from app.workers.files import task_dispatch_workflow_outbox, task_process_file, task_process_file_batch
from app.workers.process import process_log

REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379")

logger = get_logger(__name__)


async def startup(ctx: dict) -> None:
    from app.composition import configure_life_areas

    configure_life_areas()
    logger.info("Worker starting...")


async def shutdown(ctx: dict) -> None:
    logger.info("Worker shutting down...")


async def task_normalize_log(ctx, log_id_str: str):
    log_id = UUID(log_id_str)
    logger.info("Worker: Processing log %s", log_id)

    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with async_session() as session:
        try:
            events = await process_log(session, log_id)
            logger.info("Worker: Created %d events for log %s", len(events), log_id)
        except Exception as e:
            logger.error("Worker: Error processing log %s: %s", log_id, e)
            logger.error(traceback.format_exc())


async def task_poll_source(ctx, connection_id_str: str):
    connection_id = UUID(connection_id_str)
    logger.info("Worker: Polling source connection %s", connection_id)
    return await poll_source_connection(connection_id)


async def task_poll_extension(ctx, extension_id: str):
    logger.info("Worker: Polling legacy extension %s", extension_id)
    return await poll_extension(extension_id)


async def task_infer_structures(ctx, owner_id_str: str):
    """Deterministic structure inference for one owner (impl J)."""
    from app.services.inference import run_inference

    owner_id = UUID(owner_id_str)
    logger.info("Worker: Inferring structures for owner %s", owner_id)
    async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with async_session() as session:
        result = await run_inference(session, owner_user_id=owner_id)
        await session.commit()
        return result


class WorkerSettings:
    # A full page OCR plus its memory pass can legitimately exceed ARQ's 300s
    # default. The durable ProcessingJob row still records retries and leases.
    job_timeout = settings.WORKER_JOB_TIMEOUT_SECONDS
    # These jobs persist their outcomes in PostgreSQL. Keeping Redis results
    # suppresses the scheduler's fixed job IDs for an hour after the first run.
    keep_result = 0
    on_startup = startup
    on_shutdown = shutdown
    functions = [
        task_normalize_log,
        task_poll_source,
        task_poll_extension,
        task_infer_structures,
        task_process_file,
        task_process_file_batch,
        task_dispatch_workflow_outbox,
    ]
    redis_settings = RedisSettings.from_dsn(REDIS_URL)
