"""Recover owner-attributed iOS notes dropped by the earlier normalizer.

Dry-run by default. Originals retain their occurrence time; erased requests stay
suppressed. This operator command never runs as an assistant tool.
"""

import argparse
import asyncio
import uuid

from sqlmodel import select


async def recover(owner_id: uuid.UUID, *, apply: bool, limit: int) -> int:
    from app.core.database import async_session_factory
    from app.models.ingest import RawLog
    from app.workers.process import process_log

    async with async_session_factory() as session:
        rows = (await session.execute(select(RawLog).where(
            RawLog.owner_user_id == owner_id, RawLog.extension_id == "com.lifelog.ios",
            RawLog.processing_status == "done",
        ).order_by(RawLog.received_at, RawLog.id).limit(limit))).scalars().all()
        ids = [log.id for log in rows if any(
            isinstance(record, dict) and record.get("type") == "note"
            for record in (log.payload or {}).get("events", [])
        )]
        print(f"{'Recovering' if apply else 'Dry run:'} {len(ids)} owner-attributed note batches (scan limit {limit})")
    if apply:
        for log_id in ids:
            async with async_session_factory() as session:
                await process_log(session, log_id)
    return len(ids)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", required=True, type=uuid.UUID)
    parser.add_argument("--apply", action="store_true", help="Recover notes; otherwise print only the batch count")
    parser.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args()
    if not 1 <= args.limit <= 100_000:
        parser.error("--limit must be between 1 and 100000")
    asyncio.run(recover(args.owner, apply=args.apply, limit=args.limit))


if __name__ == "__main__":
    main()
