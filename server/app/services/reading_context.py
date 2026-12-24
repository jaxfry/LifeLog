"""Query-directed recall for the shared reader, independent of a life domain."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.claims import MemoryClaim
from app.services.retrieval import retrieve


def _recall_queries(text: str) -> list[str]:
    """Preserve natural language for embeddings, including short and non-English inputs."""
    return [text[start:start + 2000] for start in range(0, min(len(text), 12000), 2000)]


async def relevant_reading_ids(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    area_ids: set[uuid.UUID],
    query: str,
    limit: int = 30,
    allow_semantic: bool = True,
) -> list[uuid.UUID]:
    """Recover old readings through authorized claims and reading search.

    Multiple bounded passages let a ramble recall more than its opening topic.
    IDs only leave this helper: the reader rechecks source eligibility, policy,
    and lineage before exposing any observations to a model.
    """
    scores: dict[uuid.UUID, float] = {}
    claim_scores: dict[uuid.UUID, float] = {}
    for area_id in sorted(area_ids, key=str) or [None]:
        for recall_query in _recall_queries(query):
            hits = await retrieve(
                session, recall_query, limit=limit,
                source_types={"memory_reading", "memory_claim"},
                user_id=owner_user_id, area_id=area_id, require_owner_metadata=True,
                allow_semantic=allow_semantic, match_any_term=True,
            )
            for rank, hit in enumerate(hits):
                destination = scores if hit.source_type == "memory_reading" else claim_scores
                destination[hit.source_id] = destination.get(hit.source_id, 0) + 1 / (60 + rank)
    if claim_scores:
        claims = (await session.execute(select(MemoryClaim).where(
            MemoryClaim.owner_user_id == owner_user_id,
            MemoryClaim.id.in_(claim_scores),
            MemoryClaim.invalidated_at.is_(None),
        ))).scalars().all()
        for claim in claims:
            try:
                reading_id = uuid.UUID(str(claim.data.get("reading_id")))
            except (TypeError, ValueError):
                continue
            scores[reading_id] = scores.get(reading_id, 0) + claim_scores[claim.id]
    return sorted(scores, key=lambda key: (-scores[key], str(key)))[:limit]
