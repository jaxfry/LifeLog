"""Synthetic drain benchmark: reading i depends on capture i + previous 20 readings
(the known-context edges note_reading/incremental write). One 'scope job' =
lineage check for the latest 20 readings, as _known_context does per job."""
import asyncio
import os
import sys
import time
import uuid
from datetime import UTC, datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("SECRET_KEY", "bench")
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

import sqlalchemy.dialects.sqlite as _sq

_sq.base.SQLiteTypeCompiler.visit_JSONB = _sq.base.SQLiteTypeCompiler.visit_JSON

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from app.models.captures import Capture
from app.models.context import MemoryPolicy
from app.models.intelligence import MemoryDependency
from app.services import context as ctx

OWNER = uuid.uuid4()
NOW = datetime.now(UTC).replace(tzinfo=None)

async def build(session, n):
    caps = [uuid.uuid4() for _ in range(n)]
    readings = [uuid.uuid4() for _ in range(n)]
    session.add_all([Capture(id=c, user_id=OWNER, kind="note", captured_at=NOW,
                             status="ready", privacy={}) for c in caps])
    deps = []
    for i in range(n):
        deps.append(MemoryDependency(owner_user_id=OWNER, source_type="capture",
                                     source_id=caps[i], target_type="memory_reading",
                                     target_id=readings[i]))
        for j in range(max(0, i - 20), i):
            deps.append(MemoryDependency(owner_user_id=OWNER, source_type="memory_reading",
                                         source_id=readings[j], target_type="memory_reading",
                                         target_id=readings[i]))
    session.add_all(deps)
    await session.commit()
    return caps, readings

async def job_old(session, readings):
    return [await ctx.lineage_permits(session, OWNER, "memory_reading", r, None)
            for r in readings[-20:]]

async def job_new(session, readings):
    out = await ctx.lineage_permits_many(
        session, OWNER, [("memory_reading", r) for r in readings[-20:]], areas=[None])
    return [out[("memory_reading", r)] for r in readings[-20:]]

async def main():
    for n in (250, 500, 1000, 2000, 4000):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            caps, readings = await build(session, n)
            for label, fn in ((("old per-reading", job_old),) if n <= 1000 else ()) + (("new bulk", job_new),):
                if label.startswith("new") and not hasattr(ctx, "lineage_permits_many"):
                    print(f"N={n} {label}: (not implemented yet)")
                    continue
                t0 = time.perf_counter()
                res = await fn(session, readings)
                dt = time.perf_counter() - t0
                print(f"N={n} {label}: {dt*1000:.1f} ms/job all_permit={all(res)}")
            # restricted: private policy on earliest capture -> everything blocked
            session.add(MemoryPolicy(user_id=OWNER, target_type="capture",
                                     target_id=caps[0], visibility="private"))
            await session.commit()
            for label, fn in ((("old per-reading", job_old),) if n <= 1000 else ()) + (("new bulk", job_new),):
                if label.startswith("new") and not hasattr(ctx, "lineage_permits_many"):
                    continue
                t0 = time.perf_counter()
                res = await fn(session, readings)
                dt = time.perf_counter() - t0
                print(f"N={n} {label} [private@capture0]: {dt*1000:.1f} ms/job any_permit={any(res)}")
        await engine.dispose()

asyncio.run(main())
