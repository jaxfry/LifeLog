"""In-process APScheduler and overlap-protected batch processing manager."""

import asyncio
from datetime import date, datetime, timedelta, timezone
import logging
from typing import Callable, Coroutine, Dict, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import text

from central_server.api_service.core.database import engine
from central_server.api_service.core.settings import settings

logger = logging.getLogger(__name__)


async def _default_batch_runner(
    target_day: date, process_at_utc: Optional[datetime] = None
) -> None:
    """Lazily imports and runs the processing_service batch processor."""
    from central_server.processing_service.batch_processor import run_batch_processing

    await run_batch_processing(target_day, process_at_utc=process_at_utc)


def _advisory_lock_key(target_day: date) -> int:
    """Derives a stable 32-bit integer key for PostgreSQL advisory locking per day."""
    return int(target_day.strftime("%Y%m%d"))


class BatchProcessingManager:
    """
    Coordinates scheduled daily timeline generation via APScheduler and
    on-demand background runs with per-day overlap protection.
    """

    def __init__(
        self,
        batch_runner: Callable[
            [date, Optional[datetime]], Coroutine[None, None, None]
        ] = _default_batch_runner,
    ):
        self._batch_runner = batch_runner
        self._day_locks: Dict[date, asyncio.Lock] = {}
        self._running_days: Set[date] = set()
        self._active_tasks: Set[asyncio.Task] = set()
        self._last_processed_time: Optional[datetime] = None
        self._last_error: Optional[str] = None
        self._scheduler: Optional[AsyncIOScheduler] = None

    @property
    def is_scheduler_running(self) -> bool:
        return bool(self._scheduler and self._scheduler.running)

    @property
    def running_days(self) -> List[date]:
        return sorted(self._running_days)

    @property
    def last_processed_time(self) -> Optional[datetime]:
        return self._last_processed_time

    def _get_local_tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(settings.LOCAL_TZ)
        except Exception:
            logger.warning(
                f"Invalid LOCAL_TZ '{settings.LOCAL_TZ}', falling back to UTC."
            )
            return ZoneInfo("UTC")

    def get_default_on_demand_day(self) -> date:
        """Returns today's date in the configured local timezone."""
        return datetime.now(self._get_local_tz()).date()

    def get_scheduled_target_day(self) -> date:
        """Returns yesterday's date in the configured local timezone."""
        return (datetime.now(self._get_local_tz()) - timedelta(days=1)).date()

    def _get_day_lock(self, target_day: date) -> asyncio.Lock:
        lock = self._day_locks.get(target_day)
        if lock is None:
            lock = asyncio.Lock()
            self._day_locks[target_day] = lock
        return lock

    async def _run_with_lock(
        self, target_day: date, process_at_utc: Optional[datetime]
    ) -> bool:
        """
        Executes batch processing for `target_day` while holding an in-process
        asyncio.Lock and (when connected to PostgreSQL) a session advisory lock.
        Returns True if the run executed, False if skipped due to overlap.
        """
        lock = self._get_day_lock(target_day)
        if lock.locked():
            logger.info(
                f"Batch processing already running for {target_day}; skipping overlapping run."
            )
            return False

        async with lock:
            self._running_days.add(target_day)
            advisory_conn = None
            lock_key = _advisory_lock_key(target_day)
            try:
                # Best-effort cross-process PostgreSQL advisory lock
                try:
                    advisory_conn = await engine.connect()
                    acquired = await advisory_conn.scalar(
                        text("SELECT pg_try_advisory_lock(:key)"), {"key": lock_key}
                    )
                    if not acquired:
                        logger.info(
                            f"PostgreSQL advisory lock already held for {target_day}; skipping."
                        )
                        return False
                except Exception as lock_exc:
                    logger.debug(
                        f"Skipping PostgreSQL advisory lock (non-PG or unavailable): {lock_exc}"
                    )
                    if advisory_conn is not None:
                        await advisory_conn.close()
                        advisory_conn = None

                await self._batch_runner(target_day, process_at_utc)
                self._last_processed_time = datetime.now(timezone.utc)
                self._last_error = None
                return True
            except Exception as exc:
                self._last_error = str(exc)
                logger.error(
                    f"Batch processing failed for {target_day}: {exc}", exc_info=True
                )
                return False
            finally:
                if advisory_conn is not None:
                    try:
                        await advisory_conn.execute(
                            text("SELECT pg_advisory_unlock(:key)"), {"key": lock_key}
                        )
                    except Exception:
                        pass
                    await advisory_conn.close()
                self._running_days.discard(target_day)

    async def run_scheduled_daily_job(self) -> None:
        """APScheduler callback that processes yesterday's raw events."""
        target_day = self.get_scheduled_target_day()
        logger.info(f"Running scheduled daily batch processing for {target_day}.")
        await self._run_with_lock(target_day, process_at_utc=None)

    def trigger_background_processing(
        self, target_day: Optional[date] = None
    ) -> Tuple[str, date, str]:
        """
        Starts on-demand batch processing for `target_day` as an async background task.
        Returns (status, resolved_target_day, message).
        """
        resolved_day = target_day or self.get_default_on_demand_day()
        lock = self._get_day_lock(resolved_day)

        if lock.locked() or resolved_day in self._running_days:
            return (
                "already_running",
                resolved_day,
                f"Batch processing for {resolved_day.isoformat()} is already in progress.",
            )

        self._running_days.add(resolved_day)
        task = asyncio.create_task(
            self._run_with_lock(resolved_day, process_at_utc=datetime.now(timezone.utc)),
            name=f"batch-processing-{resolved_day.isoformat()}",
        )
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

        return (
            "started",
            resolved_day,
            f"Batch processing started in the background for {resolved_day.isoformat()}.",
        )

    def start_scheduler(self) -> None:
        """Starts the in-process APScheduler daily timeline generation job."""
        if self._scheduler and self._scheduler.running:
            return

        local_tz = self._get_local_tz()
        try:
            hour_str, minute_str = settings.DAILY_PROCESSING_TIME.split(":", 1)
            run_hour, run_minute = int(hour_str), int(minute_str)
        except Exception:
            logger.warning(
                f"Invalid DAILY_PROCESSING_TIME '{settings.DAILY_PROCESSING_TIME}', defaulting to 03:00."
            )
            run_hour, run_minute = 3, 0

        self._scheduler = AsyncIOScheduler(timezone=local_tz)
        self._scheduler.add_job(
            self.run_scheduled_daily_job,
            trigger=CronTrigger(hour=run_hour, minute=run_minute, timezone=local_tz),
            id="daily_timeline_batch_processing",
            name="Daily Timeline Batch Processing",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
        self._scheduler.start()
        logger.info(
            f"APScheduler started: daily batch processing scheduled at "
            f"{run_hour:02d}:{run_minute:02d} ({local_tz})."
        )

    def shutdown_scheduler(self) -> None:
        """Shuts down APScheduler cleanly."""
        if self._scheduler and self._scheduler.running:
            self._scheduler.shutdown(wait=False)
            logger.info("APScheduler shut down cleanly.")
        self._scheduler = None


processing_manager = BatchProcessingManager()
