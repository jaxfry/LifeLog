"""Export + forget: anti-lock-in as mechanism.

Export is plain JSON (open format) of the owner's core records. Forget
propagates: deleting a commitment removes its notifications, plan blocks,
progress, context links, policies, and review items; forgetting a capture
removes its review items and unlinks derived commitments' source.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.context import ContextLink, LifeArea, MemoryPolicy, ReviewItem
from app.models.files import Commitment, CommitmentProgress, Notification, PlanBlock
from app.models.ingest import Event
from app.services.client_tokens import audit


def _dump(row) -> dict:
    out = {}
    for key, value in row.model_dump().items():
        out[key] = value.isoformat() if isinstance(value, datetime) else (
            str(value) if isinstance(value, uuid.UUID) else value
        )
    return out


async def export_user_data(session: AsyncSession, *, user_id: uuid.UUID) -> dict:
    async def rows(model, owner_field: str) -> list[dict]:
        result = await session.execute(
            select(model).where(getattr(model, owner_field) == user_id)
        )
        return [_dump(r) for r in result.scalars().all()]

    return {
        "format": "lifelog-export-v1",
        "exported_at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
        "user_id": str(user_id),
        "life_areas": await rows(LifeArea, "user_id"),
        "commitments": await rows(Commitment, "owner_user_id"),
        "events": await rows(Event, "owner_user_id"),
        "claims": await rows(MemoryClaim, "owner_user_id"),
        "captures": await rows(Capture, "user_id"),
        "notifications": await rows(Notification, "owner_user_id"),
    }


async def forget_target(
    session: AsyncSession, *, user_id: uuid.UUID, target_type: str, target_id: uuid.UUID
) -> dict:
    deleted: dict[str, int] = {}

    async def purge(model, *conditions) -> None:
        rows = (await session.execute(select(model).where(*conditions))).scalars().all()
        for row in rows:
            await session.delete(row)
        if rows:
            deleted[model.__tablename__] = deleted.get(model.__tablename__, 0) + len(rows)

    if target_type == "commitment":
        commitment = await session.get(Commitment, target_id)
        if commitment is None or commitment.owner_user_id != user_id:
            raise ValueError("commitment not found")
        await purge(Notification, Notification.commitment_id == target_id)
        await purge(PlanBlock, PlanBlock.commitment_id == target_id)
        await purge(CommitmentProgress, CommitmentProgress.commitment_id == target_id)
        await purge(ReviewItem, ReviewItem.source_id == target_id,
                    ReviewItem.user_id == user_id)
        await purge(ContextLink, ContextLink.target_type == "commitment",
                    ContextLink.target_id == target_id)
        await purge(MemoryPolicy, MemoryPolicy.target_type == "commitment",
                    MemoryPolicy.target_id == target_id, MemoryPolicy.user_id == user_id)
        await session.delete(commitment)
        deleted["commitments"] = 1
    elif target_type == "capture":
        capture = await session.get(Capture, target_id)
        if capture is None or capture.user_id != user_id:
            raise ValueError("capture not found")
        await purge(ReviewItem, ReviewItem.capture_id == target_id,
                    ReviewItem.user_id == user_id)
        derived = (
            await session.execute(
                select(Commitment).where(Commitment.owner_user_id == user_id)
            )
        ).scalars().all()
        for commitment in derived:
            if (commitment.data or {}).get("source_capture_id") == str(target_id):
                commitment.data = {**commitment.data, "source_capture_id": None,
                                   "evidence": None, "source_forgotten": True}
                session.add(commitment)
        await session.delete(capture)
        deleted["captures"] = 1
    else:
        raise ValueError("target_type must be commitment or capture")
    await audit(
        session, user_id=user_id, actor="user", action="forget",
        detail={"target_type": target_type, "target_id": str(target_id), "deleted": deleted},
    )
    await session.flush()
    return {"forgotten": True, "deleted": deleted}
