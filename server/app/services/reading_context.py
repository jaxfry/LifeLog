"""Query-directed recall for the shared reader, independent of a life domain."""

import re
import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.claims import MemoryClaim
from app.services.retrieval import retrieve

_CONVERSATIONAL_WORDS = {
    "the", "and", "that", "this", "with", "have", "haven't", "has", "had", "was", "were", "are", "for",
    "from", "just", "like", "need", "needs", "want", "going", "would", "could", "should", "what", "when",
    "where", "which", "who", "how", "some", "something", "anything", "everything", "really", "also",
    "about", "because", "then", "than", "there", "their", "they", "them", "it's", "don't", "doesn't",
    "didn't", "think", "know", "maybe", "probably", "yeah", "well", "okay", "right", "get", "got",
    "gotten", "let", "let's", "look", "see", "tell", "said", "say", "not", "but", "yet", "can", "will",
    "all", "one", "two", "more", "most", "only", "into", "been", "being", "before", "after", "now",
    "today", "tomorrow", "yesterday", "actually", "sort", "thing", "things", "doing", "done", "work",
    "finish", "finished", "time", "point", "take", "back", "still", "isn't", "other",
}


def _recall_queries(text: str) -> list[str]:
    """Disjunction avoids requiring an old memory to contain an entire ramble."""
    queries = []
    for start in range(0, min(len(text), 12000), 2000):
        words = dict.fromkeys(re.findall(r"[\w'-]+", text[start:start + 2000].casefold()))
        terms = [word for word in words if len(word) >= 3 and word not in _CONVERSATIONAL_WORDS][:12]
        if terms:
            queries.append(" OR ".join(terms))
    return queries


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
                allow_semantic=allow_semantic,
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
