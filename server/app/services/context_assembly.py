"""A bounded first look at permitted originals for a fresh question, with no model calls."""

import re
import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import UserContext
from app.services.experience import selected_original
from app.services.retrieval import retrieve
from app.services.textnorm import tokens as text_tokens

# Only a ranking aid. Normal multilingual search remains available to the agent.
_COMMON = set("""
the and but are for was its has his her him can you your from with this that those what when where why which
how who did does have had there about some here would could should will just tell said say made more most
into out our they their get still need needs back help find any all again last me please remember
current role project involving specifically name exactly precisely
""".split())  # noqa: SIM905
# GP: answer-kind/framing words are not ranking terms -- starting
# evidence for "current project involving coding? Name it
# specifically" must rank on "coding", not on project/name records.


def _words(text: str) -> list[str]:
    return list(dict.fromkeys(word for word in text_tokens(text)
                              if len(word) >= 3 and word not in _COMMON))


async def starting_evidence(
    session: AsyncSession, *, owner: uuid.UUID, area: uuid.UUID | None, question: str,
) -> list[dict]:
    """Look up distinctive terms, then follow at most one hop through names in the best original.

    Shared words can suggest candidates, never identity. Keep candidates as distinct
    dated sources, including when two unrelated subjects share a name.
    """
    terms = _words(question)[:12]
    if not terms:
        return []
    # Suppression covers chat recall too, not only brief/MCP: a topic the
    # owner said to stop mentioning must not be quoted back by chat, and
    # brief-muted captures stay out of the starting evidence.
    from app.models.captures import Capture
    from app.services.brief_quality import load_suppression_patterns, matches_suppression

    patterns = await load_suppression_patterns(session, owner)
    muted = set(await session.scalars(select(Capture.id).where(
        Capture.user_id == owner,
        Capture.privacy["suppress_from_brief"].as_boolean() == True,
    )))
    seen: set[uuid.UUID] = set()
    chosen: list[dict] = []

    async def collect(words: list[str], count: int, route: str) -> None:
        # First-look only (agent can search deeper): a smaller candidate
        # cap keeps chat latency flat as the corpus grows. SQL scoring
        # still ranks exact matches before the cut.
        hits = await retrieve(
            session, " ".join(words), user_id=owner, area_id=area, source_types={"capture", "evidence_span"},
            require_owner_metadata=True, limit=8, match_any_term=True, allow_semantic=False,
            exclude_source_ids=seen, candidate_multiplier=6,
        )
        if not hits:
            return
        stale = set(await session.scalars(select(UserContext.source_capture_id).where(
            UserContext.owner_user_id == owner, UserContext.is_current == False,
            UserContext.source_capture_id.in_([h.source_id for h in hits]),
        )))

        # One bulk visibility pass for the candidate originals instead of a
        # recursive-CTE target_visible per hit inside selected_original.
        from app.services.context import visible_targets

        visible_hits = await visible_targets(
            session, user_id=owner,
            targets=[(hit.source_type, hit.source_id) for hit in hits
                     if hit.source_type == "capture"],
            area_ids=[area] if area is not None else None,
        )
        word_set = set(words)
        ranks = {
            hit.source_id: (
                len(word_set.intersection(_words(hit.content[:900]))),
                str(hit.occurred_at or ""),
            )
            for hit in hits
        }

        for hit in sorted(hits, key=lambda hit: ranks[hit.source_id], reverse=True):
            if hit.source_id in stale or hit.source_id in seen or not ranks[hit.source_id][0]:
                continue
            if hit.source_id in muted or matches_suppression(hit.content, patterns) \
                    or matches_suppression(hit.title, patterns):
                continue
            if hit.source_type == "capture" and ("capture", hit.source_id) not in visible_hits:
                continue
            original = await selected_original(
                session, owner=owner, area=area, kind=hit.source_type, identifier=hit.source_id,
                visibility_prechecked=hit.source_type == "capture",
            )
            if not original or len(original["content"]) > 900:
                continue
            if matches_suppression(original["content"], patterns) \
                    or matches_suppression(original.get("title"), patterns):
                continue
            if not set(words).intersection(_words(original["content"])):
                continue
            seen.add(hit.source_id)
            chosen.append({**original, "match": route})
            count -= 1
            if not count:
                break

    await collect(terms, 2, "question")
    if chosen:
        # Mid-sentence capitalization gives a cheap cue for a nickname or project
        # label. Never feed these derived queries to an external embedding service.
        names = [word for word in re.findall(r"(?<![.!?])\s+([^\W_]{3,})", chosen[0]["content"])
                 if word[0].isupper() and word.casefold() not in terms]
        bridges = _words(" ".join(names))[:4]
        if bridges:
            await collect(bridges, 2, "shared name only")
    return chosen
