"""Forget tombstones: content-free keys that block re-derivation.

A forget that only deletes rows is undone by the next inference pass,
open-loop sync, source re-poll or restore of an older export. Tombstones
store only SHA-256(kind:key) so the forgotten content is not retained,
while every re-derivation entry point can check membership cheaply.
"""

import hashlib
import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.ownership import ForgetTombstone

KINDS = frozenset({
    "structure_derivation", "claim_derivation", "open_loop_dedupe",
    "entity_identity", "source_record",
})


def tombstone_hash(kind: str, key: str) -> str:
    return hashlib.sha256(f"{kind}:{key}".encode()).hexdigest()


async def record_tombstones(
    session: AsyncSession, owner_user_id: uuid.UUID, kind: str, keys: list[str]
) -> int:
    """Record tombstones for ``keys`` (raw keys are hashed, never stored)."""
    if kind not in KINDS:
        raise ValueError(f"unknown tombstone kind: {kind}")
    hashes = {tombstone_hash(kind, key) for key in keys if key}
    if not hashes:
        return 0
    existing = set((await session.execute(
        select(ForgetTombstone.key_hash).where(
            ForgetTombstone.owner_user_id == owner_user_id,
            ForgetTombstone.kind == kind,
            ForgetTombstone.key_hash.in_(list(hashes)),  # type: ignore[attr-defined]
        )
    )).scalars())
    added = 0
    for key_hash in hashes - existing:
        session.add(ForgetTombstone(
            owner_user_id=owner_user_id, kind=kind, key_hash=key_hash))
        added += 1
    if added:
        await session.flush()
    return added


async def tombstoned_hashes(
    session: AsyncSession, owner_user_id: uuid.UUID, kind: str
) -> set[str]:
    return set((await session.execute(
        select(ForgetTombstone.key_hash).where(
            ForgetTombstone.owner_user_id == owner_user_id,
            ForgetTombstone.kind == kind,
        )
    )).scalars())


async def is_tombstoned(
    session: AsyncSession, owner_user_id: uuid.UUID, kind: str, key: str
) -> bool:
    if not key:
        return False
    found = (await session.execute(
        select(ForgetTombstone.id).where(
            ForgetTombstone.owner_user_id == owner_user_id,
            ForgetTombstone.kind == kind,
            ForgetTombstone.key_hash == tombstone_hash(kind, key),
        ).limit(1)
    )).scalars().first()
    return found is not None
