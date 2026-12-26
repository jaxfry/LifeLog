"""Standalone exit proof: export -> restore -> continue + forget + revoke.

Runs against an ephemeral SQLite database it creates and deletes, so it
never touches production data:

    uv run python scripts/exit_drill.py

Exit code 0 + JSON verdict on success; AssertionError naming the failed
step otherwise.
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SECRET_KEY", "exit-drill-ephemeral")


async def main() -> int:
    import sqlalchemy.dialects.sqlite
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import sessionmaker
    from sqlmodel import SQLModel

    compiler = sqlalchemy.dialects.sqlite.base.SQLiteTypeCompiler
    compiler.visit_JSONB = compiler.visit_JSON
    try:
        from pgvector.sqlalchemy import Vector  # noqa: F401

        compiler.visit_VECTOR = compiler.visit_JSON
    except ImportError:
        pass

    import app.models  # noqa: F401  (register all tables)
    from app.services.exit_drill import run_exit_drill

    fd, db_path = tempfile.mkstemp(prefix="lifelog-exit-drill-", suffix=".db")
    os.close(fd)
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            verdict = await run_exit_drill(session)
        print(json.dumps(verdict, indent=2, default=str))
        return 0 if verdict.get("ok") else 1
    finally:
        await engine.dispose()
        Path(db_path).unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
