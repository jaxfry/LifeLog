"""Forget residue: derived copies in conversations must not outlive a forget.

The swarm probe: a canary typed into a pre-forget chat question survived
capture erasure in export ``conversations.json`` — chat turns are derived
copies outside the erase graph. Forgetting a capture/commitment now scrubs
every owner conversation turn (content + structured result/citations)
referencing the forgotten id or its exact text, redacting only the
forgotten spans so unrelated parts of the conversation survive. Claims and
search projections quoting the forgotten text are invalidated/deleted in
the same transaction, so recall cannot resurrect it either.
"""

import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

REDACTION = "[forgotten]"
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,}")


def distinctive_needles(texts: list[str | None]) -> set[str]:
    """Exact lines plus distinctive tokens (canaries, ids, codes).

    Whole lines catch verbatim quotes; long/digit-bearing tokens catch a
    canary copied into a chat question without the surrounding sentence.
    Short ordinary words are never needles — forgetting "the board" must
    not redact every conversation mentioning boards.
    """
    needles: set[str] = set()
    for text in texts:
        if not text:
            continue
        for line in str(text).splitlines():
            line = line.strip()
            if len(line) >= 8:
                needles.add(line)
        for token in _TOKEN.findall(str(text)):
            if (
                len(token) >= 16
                or any(char.isdigit() for char in token)
                or "-" in token
                or "_" in token
            ):
                needles.add(token)
    return needles


def _pattern(needles: set[str]) -> re.Pattern[str] | None:
    usable = sorted(
        {needle for needle in needles if needle and len(needle) >= 4},
        key=len, reverse=True,
    )
    if not usable:
        return None
    return re.compile("|".join(re.escape(needle) for needle in usable), re.IGNORECASE)


def _scrub_value(value: Any, pattern: re.Pattern[str]) -> Any:
    if isinstance(value, str):
        return pattern.sub(REDACTION, value)
    if isinstance(value, dict):
        return {key: _scrub_value(item, pattern) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub_value(item, pattern) for item in value]
    return value


async def scrub_derived_copies(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    needles: set[str],
    preserve_search_source_ids: set[uuid.UUID] | None = None,
) -> dict[str, int]:
    """Redact forgotten spans from conversations, claims, search docs."""
    counts = {
        "conversation_turns_scrubbed": 0,
        "claims_scrubbed": 0,
        "search_documents_scrubbed": 0,
    }
    pattern = _pattern(needles)
    if pattern is None:
        return counts

    from app.models.assistant_context import Conversation, ConversationTurn
    from app.models.claims import MemoryClaim
    from app.models.retrieval import EmbeddingRecord, SearchDocument

    turns = list((await session.execute(
        select(ConversationTurn)
        .join(Conversation, Conversation.id == ConversationTurn.conversation_id)
        .where(Conversation.owner_user_id == owner_user_id)
    )).scalars())
    for turn in turns:
        content = pattern.sub(REDACTION, turn.content or "")
        result = _scrub_value(turn.result or {}, pattern)
        if content != turn.content or result != (turn.result or {}):
            turn.content = content
            turn.result = result
            session.add(turn)
            counts["conversation_turns_scrubbed"] += 1

    now = datetime.now(UTC).replace(tzinfo=None)
    claims = list((await session.execute(select(MemoryClaim).where(
        MemoryClaim.owner_user_id == owner_user_id,
    ))).scalars())
    for claim in claims:
        blob = json.dumps(
            {"data": claim.data or {}, "value": claim.value or {}},
            ensure_ascii=False, default=str,
        )
        if not pattern.search(blob):
            continue
        claim.data = _scrub_value(claim.data or {}, pattern)
        if isinstance(claim.value, dict):
            claim.value = _scrub_value(claim.value, pattern)
        if claim.invalidated_at is None:
            claim.invalidated_at = now
            claim.reconciliation_status = "rejected"
        session.add(claim)
        counts["claims_scrubbed"] += 1

    docs = list((await session.execute(select(SearchDocument).where(
        SearchDocument.owner_user_id == owner_user_id,
    ))).scalars())
    preserved = preserve_search_source_ids or set()
    doomed = [
        doc.id for doc in docs
        if doc.source_id not in preserved
        if pattern.search(doc.content or "")
        or pattern.search(doc.title or "")
        or pattern.search(json.dumps(doc.metadata_ or {}, default=str))
    ]
    if doomed:
        await session.execute(delete(EmbeddingRecord).where(
            EmbeddingRecord.search_document_id.in_(doomed),
        ))
        await session.execute(delete(SearchDocument).where(
            SearchDocument.id.in_(doomed),
        ))
        counts["search_documents_scrubbed"] = len(doomed)
    await session.flush()
    return counts
