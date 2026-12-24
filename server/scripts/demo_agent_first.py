"""End-to-end demo of the agent-first loop, no server or LLM required.

Seeds a throwaway SQLite DB, ingests homework OCR, confirms it in the
Inbox, mints a scoped Solace token, compiles the wake brief, revokes the
token, and shows the client becoming a stranger.

Run from server/:  python scripts/demo_agent_first.py
"""

import asyncio
import os
import sys
import tempfile
import uuid
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SECRET_KEY", "demo-secret-not-for-production")
os.environ.setdefault("DEBUG", "true")
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + os.path.join(
    tempfile.gettempdir(), f"lifelog_demo_{os.getpid()}.db"
)

import sqlalchemy.dialects.sqlite  # noqa: E402

_compiler = sqlalchemy.dialects.sqlite.base.SQLiteTypeCompiler
_compiler.visit_JSONB = _compiler.visit_JSON
try:
    from pgvector.sqlalchemy import Vector  # noqa: F401

    _compiler.visit_VECTOR = _compiler.visit_JSON
except ImportError:
    pass

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlmodel import SQLModel, select  # noqa: E402

import app.models  # noqa: E402,F401  (register all tables)
from app.models.auth import User  # noqa: E402
from app.models.context import LifeArea, ReviewItem  # noqa: E402
from app.services.brief import compile_brief  # noqa: E402
from app.services.client_tokens import (  # noqa: E402
    authenticate_client_token,
    create_client_token,
    granted_area_ids,
    revoke_client_token,
)
from app.services.homework import ingest_homework_ocr  # noqa: E402
from app.services.inbox import decide_review_item  # noqa: E402


async def main() -> None:
    engine = create_async_engine(os.environ["DATABASE_URL"])
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now().replace(microsecond=0)
    due = (now + timedelta(days=2)).strftime("%b %-d")
    async with factory() as session:
        user = User(id=uuid.uuid4(), username="jaxon", hashed_password="demo")
        session.add(user)
        session.add(LifeArea(user_id=user.id, slug="school", name="School"))
        await session.commit()

        created = await ingest_homework_ocr(
            session, user_id=user.id,
            ocr_text=f"Physics 12: Lab report due {due}\nEnglish: Essay due {due}",
            reference=now,
        )
        await session.commit()
        print(f"1. Homework photo OCR -> {len(created)} suggested commitments")

        items = (
            await session.execute(
                select(ReviewItem).where(ReviewItem.kind == "homework_commitment")
            )
        ).scalars().all()
        for item in items:
            await decide_review_item(session, item, "accept", {})
        await session.commit()
        print("2. Confirmed in Inbox -> planned, nudges scheduled")

        token, raw = await create_client_token(
            session, user_id=user.id, name="solace",
            area_slugs=["school"], data_classes=["commitments"],
        )
        await session.commit()
        authed = await authenticate_client_token(session, raw)
        brief = await compile_brief(
            session, user_id=user.id, moment="wake", now=now,
            area_ids=await granted_area_ids(session, authed),
            data_classes=list(authed.data_classes),
        )
        top = brief["due_soon"][0]
        print(f"3. Solace wake brief ({brief['estimated_tokens']} tokens): "
              f"\"Morning. {top['title']} is due {top['due_at']} {top['citation']}\"")

        await revoke_client_token(session, user_id=user.id, token_id=token.id)
        await session.commit()
        stranger = await authenticate_client_token(session, raw)
        print(f"4. Token revoked -> client authenticated: {stranger is not None} "
              "(stranger again)")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
