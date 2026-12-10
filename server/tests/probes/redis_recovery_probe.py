"""Exercise durable ingestion through real PostgreSQL, Redis, and an ARQ worker.

Requires a dedicated migrated *_test database and disposable Redis on port 56389.
Only source normalization is stubbed; queue transport and worker execution are real.
"""

import asyncio
import os
import uuid
from datetime import UTC, datetime
from unittest.mock import patch

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.worker import Worker
from sqlmodel import select


async def main() -> None:
    if not os.environ["DATABASE_URL"].rsplit("/", 1)[-1].endswith("_test"):
        raise RuntimeError("Dedicated *_test database required")
    if os.environ["REDIS_URL"] != "redis://127.0.0.1:56389/0":
        raise RuntimeError("Disposable Redis on port 56389 required")

    from app.core.database import async_session_factory, engine
    from app.models.auth import Device, User
    from app.models.captures import ProcessingJob, WorkflowOutbox
    from app.models.ingest import Event, RawLog
    from app.services.ingestion import ingest_log
    from app.workers.files import task_dispatch_workflow_outbox, task_process_file
    from scripts.purge_legacy_ai_cache import purge

    queue = f"lifelog-probe:{uuid.uuid4()}"
    redis = await create_pool(RedisSettings(host="127.0.0.1", port=56389), default_queue_name=queue)
    unavailable = ArqRedis(host="127.0.0.1", port=56390, socket_connect_timeout=1)
    worker: Worker | None = None
    try:
        async with async_session_factory() as session:
            assert await session.scalar(select(WorkflowOutbox.id).limit(1)) is None, "Database must be empty"
            user = User(username=f"transport-{uuid.uuid4()}", hashed_password="synthetic")
            session.add(user)
            await session.flush()
            device = Device(id=f"transport-{uuid.uuid4()}", user_id=user.id, api_key_hash="synthetic")
            session.add(device)
            await session.commit()
            raw, created = await ingest_log(session, device.id, "probe.adapter", {"probe": "durable"})
            assert created
            raw_id, device_id = raw.id, device.id
        assert await task_dispatch_workflow_outbox({"redis": unavailable}) == 0
        async with async_session_factory() as session:
            event = await session.scalar(select(WorkflowOutbox))
            assert event.status == "pending" and event.last_error
            assert (await session.get(RawLog, raw_id)).processing_status == "pending"
            # Advance the retry's due time rather than waiting for the backoff.
            event.available_at = datetime.now(UTC).replace(tzinfo=None)
            session.add(event)
            await session.commit()
        assert await task_dispatch_workflow_outbox({"redis": redis}) == 1
        worker = Worker([task_process_file], redis_pool=redis, queue_name=queue, burst=True,
                        max_burst_jobs=1, handle_signals=False, keep_result=0)
        with patch("app.workers.process.run_normalization", return_value=[{
            "type": "probe_observation", "data": {"timestamp": "2026-10-23T12:00:00Z"},
        }]):
            await worker.async_run()
        assert worker.jobs_complete == 1 and worker.jobs_failed == 0
        async with async_session_factory() as session:
            assert (await session.get(RawLog, raw_id)).processing_status == "done"
            jobs = list((await session.execute(select(ProcessingJob))).scalars())
            assert jobs and all(job.status == "completed" for job in jobs)
            events = list((await session.execute(select(Event))).scalars())
            assert len(events) == 1
            duplicate, created = await ingest_log(session, device_id, "probe.adapter", {"probe": "durable"})
            assert not created and duplicate.id == raw_id
        await redis.set("llm:probe:legacy", "synthetic disposable response")
        assert await purge() >= 1
        assert not await redis.exists("llm:probe:legacy")
        print("Real Redis outage → retry → ARQ worker → PostgreSQL event; duplicate retry; cache purge: passed")
    finally:
        await unavailable.aclose()
        if worker is not None:
            await worker.close()
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
