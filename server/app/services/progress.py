import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.files import Commitment, CommitmentProgress
from app.services.inbox import upsert_review_item


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def propose_progress(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    commitment_id: uuid.UUID,
    amount: float,
    unit: str,
    origin: str,
    source_type: str,
    source_id: uuid.UUID,
    confidence: float,
    note: str | None = None,
    evidence_span_id: uuid.UUID | None = None,
    observed_at: datetime | None = None,
) -> CommitmentProgress:
    """Record an inspectable inference without counting it as confirmed work."""
    commitment = await session.get(Commitment, commitment_id)
    if commitment is None or commitment.owner_user_id != owner_user_id:
        raise ValueError("Commitment not found")
    deduplication_key = f"{source_type}:{source_id}:{commitment_id}:{unit}"
    from sqlmodel import select

    existing = (
        await session.execute(
            select(CommitmentProgress).where(
                CommitmentProgress.owner_user_id == owner_user_id,
                CommitmentProgress.deduplication_key == deduplication_key,
            )
        )
    ).scalars().first()
    if existing is not None:
        return existing
    progress = CommitmentProgress(
        owner_user_id=owner_user_id,
        commitment_id=commitment_id,
        evidence_span_id=evidence_span_id,
        source_type=source_type,
        source_id=source_id,
        origin=origin,
        confirmation_state="pending",
        deduplication_key=deduplication_key,
        amount=amount,
        unit=unit,
        note=note,
        confidence=confidence,
        observed_at=observed_at or _utcnow(),
    )
    session.add(progress)
    await session.flush()
    await upsert_review_item(
        session,
        user_id=owner_user_id,
        kind="progress_inference",
        source_type="commitment_progress",
        source_id=progress.id,
        title=f"Did this move {commitment.title} forward?",
        summary=note or f"LifeLog observed {amount:g} {unit} of possible progress.",
        payload={
            "commitment_id": str(commitment_id),
            "amount": amount,
            "unit": unit,
            "origin": origin,
        },
        confidence=confidence,
        choices=[
            {"id": "accept", "label": "Count it"},
            {"id": "reject", "label": "Not progress"},
        ],
    )
    return progress
