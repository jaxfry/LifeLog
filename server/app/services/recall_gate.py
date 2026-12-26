"""Evidence-threshold gate for recall questions (megaloop AS, redo of AG).

AE made the citation validator reject invented personal facts after the
model phrased them, but sim c5 still showed 2 unanswerable hallucinations
per persona on 4/5 personas: short uncited answers slipped the sentence
checks, same-topic near-miss evidence decorated wrong answers, the
validation/budget fallback dumped hedged excerpts, and voice quoted any
sentence sharing one term. This module gates *before* phrasing, shared by
typed chat and voice ask:

- A recall-shaped question is searched deterministically first. The model
  is only asked to phrase an answer when retrieved evidence clears a
  threshold: every anchor in the question (named person/place, date,
  number) must appear in the evidence, and salient-term coverage must
  clear half. Near-miss entities/dates therefore abstain instead of
  borrowing a similar record.
- Below threshold the answer is the canonical abstention plus what was
  searched — byte-identical whether the record is absent, suppressed,
  in another scope, or inside a sealed subject partition, so the wording
  itself leaks nothing about which of those is true. Searched terms come
  only from the owner's own question, never from hidden records.
- Sealed/unknown subject partitions are filtered out of the evidence the
  gate (and the model's search tool) can see, exactly as voice ask
  already required; an open partition the owner operates may answer.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.textnorm import tokens as text_tokens

# One abstention phrasing on every ask surface (AE), now with the search
# that was actually run. The searched terms are the question's own words.
ABSTENTION_PHRASE = "I don't have a record of that"

# Question scaffolding: words that frame a recall question but are not
# part of the fact being recalled ("when did I last see Maya" recalls
# Maya, not "last"/"see"). Keeping them in the denominator would make
# honest evidence fail coverage; keeping them out is what lets a strict
# >half threshold work.
_SCAFFOLD = frozenset("""
the a an and or of to in on at for with from about into over under
what when where who whom whose which why how is are was were do does
did done have has had having can could would should will shall may
i me my mine we our ours you your yours it its that this those these
there here any anything something everything nothing tell tells told
say said says remind remember recall know think last first next
see saw seen meet met meeting talk talked speak spoke get got go
went going come came happen happened please lifelog hey hi hello
much many long often ever still already just really thing things whether among
""".split())  # noqa: SIM905

_WEEKDAYS = frozenset(
    {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"})
_MONTHS = frozenset(
    {"january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"})

# Openers that are requests for action/advice, not recall of a record.
# The gate must not abstain on "how do I…" / "remind me to…" / planning.
_ACTION_RE = re.compile(
    r"^\s*(?:hey\s+|hi\s+|ok(?:ay)?\s+|please\s+)?(?:"
    r"how (?:do|can|should|would) i|should i|can you|could you|would you|"
    r"remind me to|help me|create|add|schedule|plan|write|draft|make|"
    r"set|delete|cancel|change|update|send|book|buy|give me ideas|"
    r"what should|what can i do|any (?:ideas|suggestions|tips))\b"
    r"|\b(?:next step|work on next|useful next|need to (?:do|bring|finish|prepare)"
    r"|deadlines?|due|overdue|owed|owing|still open)\b"
    # Aggregate/computation shapes are owned by deterministic tools
    # (duration/count), like deadlines: search evidence cannot contain
    # the computed answer, so gating them only false-abstains.
    r"|^\s*(?:hey\s+|hi\s+|ok(?:ay)?\s+|please\s+)?how (?:much|many|long|often)\b",
    re.IGNORECASE,
)
_PERSONAL_RE = re.compile(
    r"\b(?:i|me|my|mine|we|our|ours|myself)\b", re.IGNORECASE)
_QUESTION_SHAPE_RE = re.compile(
    r"^\s*(?:hey\s+|hi\s+|ok(?:ay)?\s+|please\s+|lifelog[,:]?\s+)*"
    r"(?:what|when|where|who|whom|whose|which|why|how|did|do|does|"
    r"was|were|is|are|have|has|tell me|remind me|show me|list)\b",
    re.IGNORECASE,
)
_PAST_OR_POSSESSIVE_RE = re.compile(
    r"(?:'s\b|\b(?:did|was|were|said|told|went|moved|happened|met|"
    r"expires|expired|starts|started|ends|ended|lives|lived|works|worked)\b)",
    re.IGNORECASE,
)


def salient_terms(question: str) -> list[str]:
    """Content terms of the question, in order, scaffolding removed."""
    terms: list[str] = []
    for token in text_tokens(question):
        if (len(token) < 3 and not token.isdigit()) or token in _SCAFFOLD or token in terms:
            continue
        terms.append(token)
    return terms


def anchor_terms(question: str) -> list[str]:
    """Terms that must literally be in the evidence for it to answer.

    Named entities (capitalized mid-sentence), weekdays/months, and
    numbers/dates are the near-miss surface: evidence about Maya in
    Vancouver does not answer about Maya in Toronto, and a record from
    March does not answer about April. A missing anchor abstains.
    """
    anchors: list[str] = []
    for word in re.findall(r"[^\W_]+(?:[-/][^\W_]+)*", question):
        lowered = word.casefold()
        is_name = (
            word[:1].isupper() and len(word) >= 3
            and lowered not in _SCAFFOLD
            and not question.lstrip().startswith(word)
        )
        is_date_word = lowered in _WEEKDAYS or (lowered in _MONTHS and lowered != "may")
        is_number = any(char.isdigit() for char in word)
        if (is_name or is_date_word or is_number) and lowered not in anchors:
            anchors.append(lowered)
    return anchors


def is_recall_question(question: str) -> bool:
    """Recall of a personal record, vs advice/action/general chat.

    Conservative: only interrogative/imperative shapes carrying a
    personal reference, or a named anchor with a past/possessive frame
    ("what did Maya say", "when does Maya's passport expire"). Anything
    else keeps the ordinary model path, ungated.
    """
    text = " ".join(str(question or "").split())
    if not text or _ACTION_RE.search(text):
        return False
    if not _QUESTION_SHAPE_RE.search(text):
        return False
    if _PERSONAL_RE.search(text):
        return bool(salient_terms(text))
    return bool(anchor_terms(text)) and bool(_PAST_OR_POSSESSIVE_RE.search(text))


def _term_supported(term: str, corpus_tokens: set[str], corpus_text: str) -> bool:
    if term in corpus_tokens:
        return True
    if not term.isalnum() and term in corpus_text:  # hyphenated date/number
        return True
    # Light stem tolerance (moved/move, appointment/appointments), same
    # rule the AE citation-support check uses for honest paraphrase.
    return len(term) >= 6 and any(
        len(other) >= 6 and other[:5] == term[:5] for other in corpus_tokens
    )


@dataclass(frozen=True)
class GateDecision:
    passed: bool
    coverage: float
    matched_terms: tuple[str, ...]
    missing_anchors: tuple[str, ...]
    searched_terms: tuple[str, ...]


def assess_evidence(question: str, evidence_texts: list[str]) -> GateDecision:
    """Threshold retrieved evidence against the question, pre-phrasing.

    Pass requires: at least one evidence text, every anchor supported,
    and salient-term coverage strictly over half (all terms when the
    question has only one or two — "passport number" is not answered by
    a passport photo). Coverage is over the union of evidence, so an
    answer assembled from two records still passes.
    """
    terms = salient_terms(question)
    anchors = anchor_terms(question)
    corpus_text = "\n".join(text for text in evidence_texts if text).casefold()
    corpus_tokens = set(text_tokens(corpus_text))
    matched = tuple(
        term for term in terms
        if _term_supported(term, corpus_tokens, corpus_text))
    missing_anchors = tuple(
        anchor for anchor in anchors
        if not _term_supported(anchor, corpus_tokens, corpus_text))
    coverage = len(matched) / len(terms) if terms else 0.0
    passed = bool(
        terms and corpus_text and not missing_anchors
        and coverage > 0.5
    )
    return GateDecision(
        passed=passed, coverage=coverage, matched_terms=matched,
        missing_anchors=missing_anchors, searched_terms=tuple(terms),
    )


def canonical_abstention(question: str) -> str:
    """The abstention, identical for absent/suppressed/sealed/out-of-scope.

    Names only what was searched (the question's own salient terms) and
    the scope in generic words. It never says records exist but are
    hidden, never counts hidden matches, and never names a partition —
    any of those would turn abstention into an oracle for sealed content.
    """
    # What was searched is named as a corpus, never by echoing the
    # question's terms back: voice is a broadcast medium, and echoing
    # a sealed partition's name aloud would leak through the wording.
    return (
        f"{ABSTENTION_PHRASE}. I searched your saved records in this "
        "scope and nothing there answers this. "
        "If you capture it, I'll remember it for next time."
    )


async def partition_visible(
    session: AsyncSession, owner_user_id: uuid.UUID,
    source_type: str, source_id: str | uuid.UUID,
) -> bool:
    """Sealed/unknown subject partitions stay out of recall evidence.

    AS x AY: derived types (claims/readings/open-loops) are now
    subject-tagged (AY migration 059), so a provably-self derived row
    stays visible while a proxy partition exists, a sealed partition's
    row stays hidden, and unknown-lineage rows fail closed while any
    wall holds content. Untagged types (summaries) still fail closed
    while any wall holds content. Shared by voice ask, the chat
    pre-model gate, and the model's search tool so no ask surface can
    quote what another must not speak.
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
             "open_loop": OpenLoop}.get(source_type)
    if model is None:
        return not await walls_active(session, owner_user_id)
    try:
        row_id = uuid.UUID(str(source_id))
    except ValueError:
        return False
    row = await session.get(model, row_id)
    if row is None:
        return False
    # AZ x AY: shared-device quarantine sets actor_kind=unknown/other
    # while subject_kind may still read "self"; unknown attribution is
    # never recall evidence, and other-actor rows need an open
    # partition to be spoken.
    actor = getattr(row, "actor_kind", "owner")
    if actor == "unknown":
        return False
    if actor == "other" and row.subject_id is None:
        return False
    if row.subject_id is not None:
        subject = await get_subject(session, owner_user_id, row.subject_id)
        return subject is not None and subject_is_open(subject)
    kind = getattr(row, "subject_kind", "self")
    if kind == "self":
        return True
    # other-without-partition / unknown lineage: quarantined while
    # any wall exists to leak across; speakable only wall-free.
    return not await walls_active(session, owner_user_id)
