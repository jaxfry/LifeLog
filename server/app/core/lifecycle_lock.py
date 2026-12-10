"""Transaction locks shared by writers, processors, and privacy mutations."""

import hashlib
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def lock_key(session: AsyncSession, key: str) -> None:
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        number = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": number})


async def lock_memory(session: AsyncSession, owner: uuid.UUID | None) -> None:
    if owner is not None:
        await lock_key(session, f"memory:{owner}")
