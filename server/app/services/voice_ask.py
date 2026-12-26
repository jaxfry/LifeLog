"""Voice Ask (megaloop cycle 5, impl AA): spoken question, cited answer.

The owner asks out loud (push-to-talk transcript); LifeLog answers with a
short speakable line grounded in retrieved evidence, or abstains plainly.
This is the pull counterpart to spoken ratification
(``services.proposals``): user-initiated, so it charges no ask-ledger
budget and never chains a question of its own.

Deliberately deterministic and model-free: the spoken line quotes the
best-matching sentence from the owner's own records verbatim (framed as
a quote, never paraphrased into a claim the evidence does not make), so
it works with no LLM configured and cannot hallucinate an answer.
Suppressed topics are filtered before anything is spoken — voice is a
broadcast medium (shared room), and "stop mentioning X" must hold here
exactly as it holds in the brief. Subject partitions (megaloop Y) hold
here too: a sealed (revoked/ended) partition and unknown-attribution
rows are never spoken, even to the owner who asked; an open partition
the owner operates may answer.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.brief_quality import load_suppression_patterns, matches_suppression
from app.services.retrieval import retrieve

MAX_SPOKEN_CHARS = 480
_MAX_CITATIONS = 2

_WAKE_PREFIX = re.compile(
    r"^\s*(hey|hi|ok|okay)?\s*(lifelog|life log)[,:\s]+", re.IGNORECASE)
_STOPWORDS = frozenset({
    "the", "a", "an", "is", "are", "was", "were", "what", "when", "where",
    "who", "whom", "which", "how", "why", "did", "do", "does", "i", "me",
    "my", "we", "you", "it", "that", "this", "about", "tell", "remind",
    "please", "say", "said", "happen", "happened", "going", "have", "has",
    "had", "for", "and", "or", "of", "to", "in", "on", "at", "with",
})
_SOURCE_LABELS = {
    "capture": "your note",
    "evidence_span": "your saved evidence",
    "memory_claim": "your memory",
    "memory_reading": "your note",
    "artifact_chunk": "your document",
    "daily_summary": "your daily summary",
    "timeline": "your timeline",
    "event": "your calendar",
    "entity": "your memory",
}
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def normalize_question(raw: str) -> str:
    """Strip wake phrase / filler; the transcript itself is not stored."""
    question = " ".join(str(raw or "").split()).strip()
    question = _WAKE_PREFIX.sub("", question, count=1).strip()
    return question[:1000]


def _terms(text: str) -> set[str]:
    return {
        term for term in re.findall(r"[\w'-]+", text.casefold())
        if len(term) >= 3 and term not in _STOPWORDS
    }


def _best_sentence(content: str, terms: set[str]) -> tuple[str, float]:
    """Sentence with the highest question-term coverage, verbatim."""
    best, best_coverage = "", 0.0
    for chunk in _SENTENCE_SPLIT.split(content or ""):
        sentence = " ".join(chunk.split()).strip(" -*#")
        if len(sentence) < 8:
            continue
        coverage = len(_terms(sentence) & terms) / max(len(terms), 1)
        if coverage > best_coverage:
            best, best_coverage = sentence, coverage
    return best, best_coverage


def _spoken_cap(text: str) -> str:
    if len(text) <= MAX_SPOKEN_CHARS:
        return text
    cut = text[:MAX_SPOKEN_CHARS].rsplit(" ", 1)[0].rstrip(",;:")
    return f"{cut}…"


async def _partition_speakable(
    session: AsyncSession, owner_user_id: uuid.UUID, hit: Any,
) -> bool:
    """Sealed partitions and unknown rows stay unspoken (Y x AA).

    Derived types (claims/readings/open-loops) are subject-tagged
    (AY), so a self claim stays speakable while a proxy partition
    exists — walls no longer cost all derived recall. Untagged types
    (summaries) still fail closed while any wall holds content, and
    quarantined (unknown-lineage) derived rows speak only when no
    wall exists to leak across.
    """
    from app.models.captures import Capture
    from app.models.claims import MemoryClaim
    from app.models.files import Commitment
    from app.models.ingest import Event
    from app.models.intelligence import MemoryReading
    from app.models.open_loops import OpenLoop
    from app.services.subjects import get_subject, subject_is_open, walls_active

    model = {"capture": Capture, "event": Event,
             "commitment": Commitment, "memory_claim": MemoryClaim,
             "memory_reading": MemoryReading,
             "open_loop": OpenLoop}.get(hit.source_type)
    if model is None:
        return not await walls_active(session, owner_user_id)
    row = await session.get(model, hit.source_id)
    if row is None:
        return False
    if row.subject_id is not None:
        subject = await get_subject(session, owner_user_id, row.subject_id)
        return subject is not None and subject_is_open(subject)
    kind = getattr(row, "subject_kind", "self")
    if kind == "self":
        return True
    return not await walls_active(session, owner_user_id)


async def voice_ask(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    question: str,
    area_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Answer one spoken question from owner-scoped recall, or abstain.

    Read-only: no state changes, no ask-ledger charge (owner-initiated
    pull). The audit row is content-free (counts only, never the
    question or the answer text).
    """
    from app.services.audit import record_audit

    normalized = normalize_question(question)
    terms = _terms(normalized)
    hits = []
    if normalized and terms:
        hits = await retrieve(
            session, normalized, limit=6, user_id=owner_user_id,
            area_id=area_id,
            # Owner explicit whole-life ask mirrors owner search: their
            # selected-area records are findable; private/excluded stay
            # hidden inside retrieve's scope filter.
            include_selected_areas=area_id is None,
        )
    patterns = await load_suppression_patterns(session, owner_user_id)
    hits = [hit for hit in hits
            if await _partition_speakable(session, owner_user_id, hit)]
    citations: list[dict[str, Any]] = []
    seen_sources: set[tuple[str, str]] = set()
    for hit in hits:
        if len(citations) >= _MAX_CITATIONS:
            break
        key = (hit.source_type, str(hit.source_id))
        if key in seen_sources:
            continue
        if matches_suppression(hit.content, patterns) or (
                hit.title and matches_suppression(hit.title, patterns)):
            continue  # suppressed topic: never spoken, never cited
        sentence, coverage = _best_sentence(hit.content, terms)
        if not sentence or coverage <= 0:
            continue
        seen_sources.add(key)
        citations.append({
            "source_type": hit.source_type,
            "source_id": str(hit.source_id),
            "title": hit.title,
            "quote": sentence[:500],
            "occurred_at": (
                hit.occurred_at.replace(tzinfo=UTC).isoformat()
                if hit.occurred_at else None),
            "coverage": round(coverage, 3),
        })

    if citations:
        top = citations[0]
        label = _SOURCE_LABELS.get(top["source_type"], "your records")
        spoken = _spoken_cap(f"From {label}: {top['quote']}")
        if len(citations) > 1:
            spoken = _spoken_cap(
                f"{spoken} I found one more matching source in the app.")
        coverage = float(top["coverage"])
        confidence = "high" if coverage >= 0.6 else (
            "medium" if coverage >= 0.34 else "low")
        abstained = False
    else:
        # One abstention phrasing on every ask surface (AE): voice
        # says the same canonical line typed chat is held to.
        spoken = (
            "I don't have a record of that. "
            "If you capture it, I'll remember it for next time.")
        confidence = "none"
        abstained = True

    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="voice_ask", target_type="voice_ask",
        detail={"citations": len(citations), "abstained": abstained,
                "confidence": confidence, "area_scoped": area_id is not None},
    )
    return {
        "question": normalized,
        "spoken_text": spoken,
        "display_text": spoken,
        "abstained": abstained,
        "confidence": confidence,
        "citations": citations,
        # Same why-now shape spoken proposals carry (§5): source refs a
        # "why?" / "show me" can resolve to the same evidence.
        "why_now": {
            "trigger": "possible_answer",
            "source_refs": [
                {"type": c["source_type"], "id": c["source_id"]}
                for c in citations],
            "observed_at": _now().replace(tzinfo=UTC).isoformat(),
            "confidence": citations[0]["coverage"] if citations else 0.0,
            "spoken": (
                "you asked, and this is the closest saved evidence"
                if citations else "you asked, and nothing saved matches"),
        },
        # Never chain: answering must not turn into an interrogation.
        "next_proposal": None,
    }
