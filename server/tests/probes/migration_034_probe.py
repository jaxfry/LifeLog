"""Seed/verify a disposable migration-033 database around `alembic upgrade head`.

Run from server with DATABASE_URL explicitly pointing to an empty *_test DB.
This probe intentionally does not create, drop, or migrate any database itself.
"""

import asyncio
import os
import sys
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.auth import User
from app.models.captures import Capture, WorkflowOutbox
from app.models.context import MemoryPolicy
from app.models.files import Commitment
from app.models.processing import DailySummary


async def main(mode: str) -> None:
    url = os.environ["DATABASE_URL"]
    if not url.rsplit("/", 1)[-1].endswith("_test"):
        raise RuntimeError("Probe requires a disposable database ending in _test")
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
            if mode == "seed":
                assert revision == "033"
                assert await session.scalar(select(User.id).limit(1)) is None
                user = User(username="upgrade-probe", hashed_password="not-a-real-account")
                session.add(user)
                await session.flush()
                capture = Capture(user_id=user.id, kind="note", text_content="original orchid evidence",
                                  captured_at=datetime.now(UTC).replace(tzinfo=None), status="ready")
                conversation = Conversation(owner_user_id=user.id)
                session.add_all([capture, conversation])
                await session.flush()
                session.add_all([
                    Capture(user_id=user.id, kind="note", text_content="legacy opt out", privacy={"process": False},
                            captured_at=datetime.now(UTC).replace(tzinfo=None), status="ready"),
                    WorkflowOutbox(topic="processing_job", deduplication_key="legacy-failed-transport",
                                   payload={}, status="failed", attempts=10),
                    DailySummary(owner_user_id=user.id, logical_date="2026-10-23",
                                 summary_text="derived orchid disclosure", status="completed"),
                    ConversationTurn(conversation_id=conversation.id, request_id="probe", role="user",
                                     content="original user question"),
                    ConversationTurn(conversation_id=conversation.id, request_id="probe", role="assistant",
                                     content="derived orchid reply",
                                     result={"citations": [{"source_id": str(capture.id)}]}),
                    Commitment(owner_user_id=user.id, title="Send report", status="completed",
                               data={"fulfillment_action": "send", "completion_verification": {
                                   "state": "finished", "verified": False}}),
                ])
                await session.commit()
            elif mode == "verify":
                assert revision == "034"
                captures = list((await session.execute(select(Capture))).scalars())
                assert any(capture.text_content == "original orchid evidence" for capture in captures)
                private = next(capture for capture in captures if capture.text_content == "legacy opt out")
                policy = await session.scalar(select(MemoryPolicy).where(MemoryPolicy.target_id == private.id))
                assert policy.visibility == "private"
                assert (await session.scalar(select(WorkflowOutbox))).status == "pending"
                summary = await session.scalar(select(DailySummary))
                assert summary.status == "ready" and "orchid" not in summary.summary_text
                turns = list((await session.execute(select(ConversationTurn))).scalars())
                assert next(turn for turn in turns if turn.role == "user").content == "original user question"
                reply = next(turn for turn in turns if turn.role == "assistant")
                assert reply.retracted_at is not None and reply.result == {} and "orchid" not in reply.content
                obligation = await session.scalar(select(Commitment))
                assert obligation.status == "in_progress" and obligation.data["fulfillment_pending"]
                assert await session.scalar(text("SELECT count(*) FROM memory_dependencies")) > 0
            else:
                raise ValueError("Choose seed or verify")
        print(f"migration 034 {mode}: passed")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
