"""Deterministic, grounded extraction of commitment *shapes* from captures.

Feasible subset only (megaloop cycle 4, impl V). Impl E shipped the shape
machinery (interval / window / threshold / owed_to_me) with API-only
creation; nothing turned a capture into a shaped commitment. This module
is that path, deliberately narrow and precision-first:

- Every proposal carries a verbatim ``evidence`` quote that must appear in
  the capture text (whitespace-normalized). No quote, no proposal.
- Proposals are *proposals*: extraction never creates a commitment. The
  owner ratifies in the UI; the accept endpoint re-runs this extractor
  server-side and only creates what the extractor itself produced, so a
  client cannot forge a shape the capture does not support.
- Nothing is invented: an interval with no stated last-done keeps
  ``last_done_at=None`` (state stays "unknown"), a threshold keeps
  ``current_value=None`` until a metric source observes it, an owed-to-me
  amount/currency/due date appear only when stated.
- Negated or hypothetical phrasing ("not every 3 hours", "if he owes me")
  is rejected rather than guessed at.

Patterns (English, explicit numbers/dates only):
- interval:  "every 3 hours" / "every 90 minutes" / "every 2 days"
- threshold: "refill when it drops below 7", "service at 80000 km",
             "when the tank reaches 20 %"
- owed_to_me:"Acme owes me $450", "Northwind owes me CAD 1,200 by 2026-02-01"
- window:    "sometime between 2026-01-03 and 2026-01-10"
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from app.services.commitment_shapes import validate_shape

_MAX_PROPOSALS_PER_CAPTURE = 4

# Guard words that make a clause negated/hypothetical rather than an
# asserted obligation. CP (row 15): sentence-initial capitalised guards
# ("If Maya owes me $50", "Maybe Maya owes...") were swallowed into the
# owed_to_me counterparty / threshold metric, so a prefix-only window
# never saw them and a hypothetical minted a proposal. The guard is
# therefore clause-scoped (see _negated), not a fixed-width prefix.
_GUARD_WORDS = frozenset({
    "not", "never", "don't", "isn't", "aren't", "wasn't", "if", "maybe",
    "might", "hypothetically", "suppose", "supposing", "assuming",
    "unless", "whether", "possibly", "perhaps",
})
_GUARD_PHRASES = ("no longer", "do not")
_GUARD = re.compile(
    r"\b(?:" + "|".join(
        re.escape(w) for w in sorted(_GUARD_WORDS | set(_GUARD_PHRASES))
    ) + r")\b",
    re.IGNORECASE,
)

_INTERVAL = re.compile(
    r"\bevery\s+(?P<n>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>minutes?|mins?|hours?|hrs?|days?)\b",
    re.IGNORECASE,
)
_UNIT_MINUTES = {"minute": 1, "min": 1, "hour": 60, "hr": 60, "day": 60 * 24}

_THRESHOLD_BELOW = re.compile(
    r"\b(?P<metric>[A-Za-z][A-Za-z0-9 /-]{1,40}?)\s+"
    r"(?:drops?|falls?|gets?|goes?)\s+(?:below|under)\s+"
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>%|km|kg|lb|days?|units?)?",
    re.IGNORECASE,
)
_THRESHOLD_AT = re.compile(
    r"\b(?P<metric>[A-Za-z][A-Za-z0-9 /-]{1,40}?)\s+"
    r"(?:reaches|hits|exceeds|at)\s+"
    r"(?P<value>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>%|km|kg|lb|days?|units?)\b",
    re.IGNORECASE,
)
_OWED = re.compile(
    r"\b(?P<who>[A-Z][A-Za-z0-9&.'-]*(?:\s+[A-Z][A-Za-z0-9&.'-]*){0,3})\s+"
    r"owes\s+me\s+"
    r"(?:(?P<currency>CAD|USD|EUR|GBP)\s*)?"
    r"\$?\s*(?P<amount>\d[\d,]*(?:\.\d{1,2})?)"
    r"(?:\s+(?P<currency2>CAD|USD|EUR|GBP))?"
    r"(?:\s+by\s+(?P<due>\d{4}-\d{2}-\d{2}))?",
)
_WINDOW = re.compile(
    r"\b(?:sometime\s+)?between\s+(?P<start>\d{4}-\d{2}-\d{2})\s+and\s+"
    r"(?P<end>\d{4}-\d{2}-\d{2})\b",
    re.IGNORECASE,
)

# Words that make a "metric" capture junk rather than a metric name.
_METRIC_STOP = {"it", "that", "this", "when", "once", "if", "the", "a", "an"}


def _sentence_around(text: str, start: int, end: int) -> str:
    """Verbatim sentence-ish span containing the match (the evidence quote)."""
    left = max(text.rfind(sep, 0, start) for sep in ".\n;") + 1
    rights = [i for i in (text.find(sep, end) for sep in ".\n;") if i != -1]
    right = min(rights) if rights else len(text)
    return " ".join(text[left:right].split())[:300].strip()


def _negated(text: str, start: int, end: int | None = None) -> bool:
    """True when the match sits in a negated/hypothetical clause.

    Three positions, all precision-first (a missed proposal is cheap;
    a minted hypothetical obligation is not):
    - a guard word anywhere earlier in the same sentence, however long
      the parenthetical ("If, after the long meeting..., Maya owes");
      ``.``/``;``/``:``/newline end the clause, commas do not;
    - a guard word as the match's own first token, i.e. swallowed into
      the counterparty/metric ("If Maya owes", "If the tank drops");
    - a directly-attached conditional tail ("Maya owes me $50 if she
      can pay") -- but not a comma-separated one ("Maya owes me $50,
      remind me if she hasn't paid": the debt is asserted, only the
      reminder is conditional).
    """
    clause_start = max(text.rfind(sep, 0, start) for sep in ".\n;:") + 1
    if _GUARD.search(text[clause_start:start]):
        return True
    first = re.match(r"[A-Za-z']+", text[start:])
    if first and first.group(0).casefold() in _GUARD_WORDS:
        return True
    if end is not None:
        tail = text[end:]
        stop = min(
            (i for i in (tail.find(sep) for sep in ".\n;") if i != -1),
            default=len(tail),
        )
        if re.match(r"\s+(?:if|unless)\b", tail[:stop], re.IGNORECASE):
            return True
    return False


def _title_from(evidence: str, fallback: str) -> str:
    title = " ".join(evidence.split()).strip(" -")
    if len(title) > 90:
        title = title[:87].rstrip() + "…"
    return title[:1].upper() + title[1:] if title else fallback


def proposal_key(capture_id: object, shape: dict[str, Any], evidence: str) -> str:
    """Stable idempotency key: same capture + shape + quote = same proposal."""
    material = "|".join([
        str(capture_id), str(shape.get("type")),
        str(sorted((k, str(v)) for k, v in shape.items()
                   if k not in {"evidence", "inferred"})),
        " ".join(evidence.split()).casefold(),
    ])
    return hashlib.sha256(material.encode()).hexdigest()[:32]


def extract_shape_proposals(text: str | None) -> list[dict[str, Any]]:
    """Propose shapes grounded in verbatim quotes from ``text``.

    Returns ``[{shape, title, evidence, confidence}]``; empty when nothing
    explicit is stated. Confidence is capped: extraction proposes, the
    owner ratifies (same discipline as open-loop extraction).
    """
    if not text or not text.strip():
        return []
    proposals: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(shape: dict[str, Any], evidence: str, confidence: float,
            fallback_title: str) -> None:
        if len(proposals) >= _MAX_PROPOSALS_PER_CAPTURE:
            return
        # Grounding gate: the quote must be in the capture, verbatim.
        if " ".join(evidence.split()) not in " ".join(text.split()):
            return
        try:
            validated = validate_shape({**shape, "inferred": True,
                                        "evidence": evidence})
        except ValueError:
            return
        dedupe = (validated["type"], evidence.casefold())
        if dedupe in seen:
            return
        seen.add(dedupe)
        proposals.append({
            "shape": validated,
            "title": _title_from(evidence, fallback_title),
            "evidence": evidence,
            "confidence": min(confidence, 0.86),
        })

    for match in _INTERVAL.finditer(text):
        if _negated(text, match.start(), match.end()):
            continue
        unit = match.group("unit").lower().rstrip("s")
        every = int(float(match.group("n")) * _UNIT_MINUTES[unit])
        if every < 1:
            continue
        evidence = _sentence_around(text, match.start(), match.end())
        add({"type": "interval", "every_minutes": every,
             "last_done_at": None},
            evidence, 0.8, "Recurring thing")

    for pattern, comparator in ((_THRESHOLD_BELOW, "lte"),
                                (_THRESHOLD_AT, "gte")):
        for match in pattern.finditer(text):
            if _negated(text, match.start(), match.end()):
                continue
            metric = " ".join(match.group("metric").split()).strip(" -")
            # Trim leading verbs/articles the regex may have swallowed.
            words = metric.split()
            while words and words[0].lower() in {
                    "when", "once", "refill", "reorder", "service",
                    "replace", "check", "act", "the", "a", "an"}:
                words = words[1:]
            metric = " ".join(words)
            if not metric or metric.lower() in _METRIC_STOP:
                continue
            evidence = _sentence_around(text, match.start(), match.end())
            add({"type": "threshold", "metric": metric[:120],
                 "comparator": comparator,
                 "threshold_value": float(
                     match.group("value").replace(",", "")),
                 "current_value": None,
                 "unit": (match.group("unit") or None)},
                evidence, 0.72, "Threshold to watch")

    for match in _OWED.finditer(text):
        if _negated(text, match.start(), match.end()):
            continue
        evidence = _sentence_around(text, match.start(), match.end())
        shape: dict[str, Any] = {
            "type": "owed_to_me",
            "counterparty": match.group("who").strip(),
            "amount": float(match.group("amount").replace(",", "")),
            "currency": match.group("currency") or match.group("currency2"),
            "state": "sent",
        }
        if match.group("due"):
            shape["due_at"] = f"{match.group('due')}T00:00:00"
        add(shape, evidence, 0.82, "Money owed to me")

    for match in _WINDOW.finditer(text):
        if _negated(text, match.start(), match.end()):
            continue
        evidence = _sentence_around(text, match.start(), match.end())
        add({"type": "window",
             "window_start": f"{match.group('start')}T00:00:00",
             "window_end": f"{match.group('end')}T00:00:00"},
            evidence, 0.78, "Sometime in a window")

    return proposals
