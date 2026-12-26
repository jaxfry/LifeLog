"""DayStory generation with deterministic post-checks (BK audit).

Ordering is the finding: suppressed/ended events are pre-filtered
before context assembly, so neither the LLM story nor the extractive
fallback can leak them; no prompt instruction is a tombstone. The LLM
earns its tokens on selection/narrative (12/12 highlights vs 11/12
extractive in BK), extractive top-salience is the model-down fallback,
and omission -- not hallucination -- is the metric to watch:
commitment/change events must be cited or explicitly dropped.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from typing import Awaitable, Callable

from app.services.brief_quality import matches_suppression
from app.services.stakes_gate import GateCandidate, Moment, lemons_gate

# Event kinds whose omission is measured. Callers tag these from
# structured state (commitment/decision records), never from keywords
# in free text.
COMMITMENT_KINDS = frozenset({"commitment", "change", "decision", "confirmation"})
MAX_EXTRACTIVE = 6
MAX_STORY_WORDS = 130


@dataclass(frozen=True)
class DayEvent:
    id: str
    text: str
    salience: float = 0.0
    kind: str = "other"  # commitment|change|decision|confirmation|other
    ended: bool = False  # ended routine: history, not today's story
    # BQ x BR lemons state (see ask_pipeline): dormant/suppressed/
    # unknown/expired/off-schedule events never enter story context.
    state: str = "current"
    valid_until: date | None = None
    schedule_weekdays: frozenset[int] = frozenset()
    schedule_end: time | None = None
    neighbours: tuple[str, ...] = ()


@dataclass
class DayStoryResult:
    text: str
    citations: list[str]
    mode: str  # "llm" | "extractive"
    omission: dict = field(default_factory=dict)
    post_check_errors: list[str] = field(default_factory=list)


# Model protocol: prompt -> raw model text (JSON). Tests inject a fake;
# production wraps call_llm. Raising means model unavailable.
StoryModel = Callable[[str], Awaitable[str]]


def prefilter_events(
    events: list[DayEvent], suppression_patterns: list[str],
    *, day: date | None = None, at: time | None = None,
) -> list[DayEvent]:
    """Drop lemons-gated events before any context (gate-first, BQ).

    Suppressed/dormant/ended/unknown/expired/off-schedule events are
    excluded by the same lemons_gate brief/push use, so neither the
    LLM story nor the extractive fallback can leak them.
    """
    moment = Moment(surface="daystory", day=day or datetime.now(UTC).date(), at=at)
    return [
        event for event in events
        if event.text.strip()
        and lemons_gate(
            GateCandidate(
                id=event.id, text=event.text,
                state="ended" if event.ended else event.state,
                valid_until=event.valid_until,
                schedule_weekdays=event.schedule_weekdays,
                schedule_end=event.schedule_end,
                neighbours=event.neighbours),
            moment, suppression_patterns=suppression_patterns).admit
    ]


def omission_metric(
    events: list[DayEvent],
    citations: list[str],
    explicitly_dropped: list[str] | None = None,
) -> dict:
    """Commitment/change recall: cited or explicitly dropped, else omitted."""
    tracked = [e.id for e in events if e.kind in COMMITMENT_KINDS]
    accounted = set(citations) | set(explicitly_dropped or [])
    omitted = [event_id for event_id in tracked if event_id not in accounted]
    return {
        "commitment_change_total": len(tracked),
        "commitment_change_omitted": omitted,
        "commitment_change_recall": (
            (len(tracked) - len(omitted)) / len(tracked) if tracked else 1.0
        ),
    }


def post_check_story(
    text: str,
    citations: list[str],
    events: list[DayEvent],
    suppression_patterns: list[str],
    explicitly_dropped: list[str] | None = None,
) -> list[str]:
    """Deterministic checks on an LLM story; empty means it may ship."""
    errors: list[str] = []
    known = {event.id for event in events}
    if not text.strip():
        errors.append("empty_story")
    if len(text.split()) > MAX_STORY_WORDS:
        errors.append("story_too_long")
    if events and not citations:
        errors.append("missing_citations")
    if any(citation not in known for citation in citations):
        errors.append("invalid_citation")
    if matches_suppression(text, suppression_patterns):
        errors.append("suppressed_topic_leak")
    # Novel numbers are the cheap hallucination tripwire (BK scorer).
    evidence_numbers = set(re.findall(r"\d+(?:[.:]\d+)?", " ".join(e.text for e in events)))
    if set(re.findall(r"\d+(?:[.:]\d+)?", text)) - evidence_numbers:
        errors.append("novel_number")
    metric = omission_metric(events, citations, explicitly_dropped)
    if metric["commitment_change_omitted"]:
        errors.append("commitment_omitted")
    return errors


def extractive_story(events: list[DayEvent]) -> DayStoryResult:
    """Verbatim top-salience fallback; commitment/change forced in first.

    Leak-free by construction because input is pre-filtered. Reads as
    a log dump (BK) -- that is the accepted price of model-down.
    """
    tracked = [e for e in events if e.kind in COMMITMENT_KINDS]
    rest = sorted(
        (e for e in events if e.kind not in COMMITMENT_KINDS),
        key=lambda e: (-e.salience, e.id),
    )
    chosen = tracked + rest[: max(0, MAX_EXTRACTIVE - len(tracked))]
    chosen_ids = {e.id for e in chosen}
    ordered = [e for e in events if e.id in chosen_ids]  # chronological input order
    text = " ".join(
        e.text.strip().rstrip(".") + "." for e in ordered if e.text.strip()
    )
    citations = [e.id for e in ordered]
    return DayStoryResult(
        text=text,
        citations=citations,
        mode="extractive",
        omission=omission_metric(events, citations),
    )


def _story_prompt(events: list[DayEvent]) -> str:
    lines = "\n".join(f"[{e.id}] ({e.kind}) {e.text}" for e in events)
    return (
        "Write the story of this day in at most 130 words, from these "
        "events only. Cite supporting event ids. Every commitment, "
        "change, decision, or confirmation event must be cited, or "
        "listed in dropped_commitment_ids with no silent omissions. "
        "Omit noise. Return one JSON object: "
        '{"story": "...", "citations": ["id"], '
        '"dropped_commitment_ids": ["id"]}. JSON only.\n\n'
        f"Events:\n{lines}"
    )


async def build_day_story(
    events: list[DayEvent],
    *,
    suppression_patterns: list[str],
    model: StoryModel | None = None,
    day: date | None = None,
    at: time | None = None,
) -> DayStoryResult:
    """Pre-filter -> LLM -> post-checks, extractive on any failure."""
    admitted = prefilter_events(events, suppression_patterns, day=day, at=at)
    if not admitted:
        return DayStoryResult(
            text="", citations=[], mode="extractive",
            omission=omission_metric([], []),
        )
    if model is None:
        return extractive_story(admitted)
    try:
        raw = await model(_story_prompt(admitted))
        value = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip()))
        if not isinstance(value, dict):
            raise ValueError("story output is not an object")
        text = " ".join(str(value.get("story") or "").split())
        citations = [str(c) for c in value.get("citations") or []]
        dropped = [str(c) for c in value.get("dropped_commitment_ids") or []]
    except Exception:
        return extractive_story(admitted)
    errors = post_check_story(text, citations, admitted, suppression_patterns, dropped)
    if errors:
        fallback = extractive_story(admitted)
        fallback.post_check_errors = errors
        return fallback
    return DayStoryResult(
        text=text,
        citations=citations,
        mode="llm",
        omission=omission_metric(admitted, citations, dropped),
    )
