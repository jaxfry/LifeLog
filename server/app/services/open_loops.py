"""OpenLoops: six kinds of follow-up, detected across streams.

Design law (megaloop steal/google.md §2/§3/§7 + vision/PRINCIPLES.md):

- Thread kinds (waiting_on_them, owe_reply) are thread-state queries
  gated by an English ask regex — semantic, not deterministic — so they
  land *proposed* (brief-visible, one-tap ratify), never auto-ratified
  (REAUDIT-c3 N4; AMENDMENTS §3.4 auto-apply whitelist does not include
  them). Only confirmed_watch (structured state for a commitment the
  user already confirmed) auto-ratifies. Auto-close on deterministic
  closure evidence from *any* stream remains — the cross-stream closure
  Gmail Nudges structurally cannot do.
- Ratification provenance (megaloop O) still applies: ``data["ratification"]``
  records ``structured_confirmed`` (confirmed_watch) vs ``explicit`` (the
  owner's keep verdict); a proposed thread loop's provenance is
  ``proposed`` and no surface may call it ratified or auto-applied.
- Extracted kinds (owe_deliverable, owed_to_me, inferred_gap) come from
  model/heuristic extraction over message text. Extraction output is a
  proposal, never a fact (commitment extraction tops out ~86% precision):
  quote-anchored, state=proposed, brief-only surface, closure only
  grey-outs pending ratification. owe_deliverable — "I'll send X by Thu"
  in your own sent mail — is the kind nobody ships; the thread looks
  handled, especially if they replied "thanks!".
- Surface ladder, cheapest first: in_context -> brief (pull) -> cue ->
  push -> voice. Each rung has a precision bar; push inherits the
  attention policy's daily budget, voice only inside a user-started
  session. A loop surfaced in today's brief does not also push today.
- Follow-up drafts are staged for approval and never sent by LifeLog.
  Approving a draft hands the text back to the user/client to send.
- Dropped loops are suppression tombstones: re-detection of the same
  dedupe_key never re-proposes (P7). One snooze defers; a second
  suppresses — suppress beats defer.

All gating arithmetic here is deterministic (P6). Models may supply
ExtractionProposal objects; this module validates grounding (the quote
must literally appear in the source message) and decides state.
"""

from __future__ import annotations

import hashlib
import re
import statistics
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.open_loops import OpenLoop
from app.services.attention import AttentionLevel, get_attention_settings
from app.services.textnorm import tokens as _unicode_tokens

Kind = Literal[
    "waiting_on_them",
    "owe_reply",
    "owe_deliverable",
    "owed_to_me",
    "confirmed_watch",
    "inferred_gap",
]

DETERMINISTIC_KINDS = frozenset({"waiting_on_them", "owe_reply", "confirmed_watch"})
EXTRACTED_KINDS = frozenset({"owe_deliverable", "owed_to_me", "inferred_gap"})
OPEN_STATES = ("proposed", "ratified", "snoozed")

# Age floors before a thread-state loop exists at all. With a cadence
# baseline the threshold is relative: max(floor, 2.5 x usual reply time),
# capped so a slow correspondent is not waited on forever.
WAITING_FLOOR_HOURS = 48.0
OWE_REPLY_FLOOR_HOURS = 24.0
CADENCE_MULTIPLIER = 2.5
THRESHOLD_CAP_HOURS = 14 * 24.0
# Google caps confirmed-commitment watches at 5; caps bound annoyance/cost.
MAX_ACTIVE_WATCHES = 5
# Push precision bar: deterministic/structured loops only, high confidence,
# plus a state-change/deadline-lead trigger. Extracted kinds never push on
# extraction confidence alone; ratified ones may push inside deadline lead.
PUSH_MIN_CONFIDENCE = 0.85
PUSH_DEADLINE_LEAD = timedelta(hours=24)
PROPOSAL_BRIEF_MIN_CONFIDENCE = 0.40
# Uncalibrated proposal bands, not probabilities (N4/N5): an ask-regex
# hit is worth a brief card, nothing more, until precision data exists.
# Both sit above the brief floor and below the push bar by construction;
# age no longer inflates confidence (+0.03 deleted).
THREAD_LOOP_CONFIDENCE_ASK = 0.65
THREAD_LOOP_CONFIDENCE_TWO_WAY = 0.55
HEURISTIC_EXTRACTOR_CONFIDENCE_CAP = 0.60
SECOND_SNOOZE_SUPPRESS_DAYS = 30

_MACHINE_KEY = re.compile(
    r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?@|mailer-daemon|"
    r"postmaster@|automated@|bounce)",
    re.IGNORECASE,
)
_ASK = re.compile(
    r"(\?|\b(could|can|would) you\b|\bplease (send|confirm|let|review|check|"
    r"reply|advise|share)\b|\blet me know\b|\bany (update|news|thoughts)\b|"
    r"\bwhat do you think\b|\bwaiting on\b|\bfollowing up\b)",
    re.IGNORECASE,
)
_STOPWORDS = frozenset(
    [
        'the', 'and', 'for', 'with', 'that', 'this', 'from', 'your',
        'yours', 'you', 'are', 'was', 'were', 'will', 'would', 'have',
        'has', 'had', 'not', 'but', 'all', 'can', 'could', 'should',
        'about', 'into', 'over', 'after', 'before', 'thanks', 'thank', 'please',
        'hello', 'regards', 'best', 'soon', 'just', 'like', 'know', 'think',
        'really', 'there', 'their', 'them', 'then', 'than', 'when', 'what',
        'which', 'while', 'been', 'being',
    ]
)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _naive(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


# --------------------------------------------------------------------------
# Normalized inputs. Source adapters (mail, messages, calendar, files)
# translate their records into these; detectors never see a vendor shape.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class MessageEvent:
    stream: str  # email | messages | voice_note | calendar | files | ...
    direction: Literal["inbound", "outbound"]
    counterparty_key: str  # stable identity: address/handle/entity id
    occurred_at: datetime
    text: str = ""
    subject: str = ""
    counterparty_label: str | None = None
    thread_key: str | None = None
    source_ref: str | None = None  # event/record id for evidence citation
    # message | artifact_sent | artifact_received | calendar_invite
    event_kind: str = "message"
    is_machine: bool = False
    is_list: bool = False
    cc_only: bool = False
    muted: bool = False
    has_attachment: bool = False


@dataclass(frozen=True)
class WatchEvent:
    """Structured state for a confirmed commitment (flight/delivery/...)."""

    watch_key: str
    title: str
    state: Literal["active", "changed", "completed", "cancelled"]
    counterparty_key: str = "watch"
    counterparty_label: str | None = None
    due_at: datetime | None = None
    detail: str = ""
    source_ref: str | None = None


@dataclass(frozen=True)
class ExtractionProposal:
    """One model/heuristic extraction. Proposal-grade until ratified."""

    kind: str
    counterparty_key: str
    title: str
    quote: str  # must appear verbatim (whitespace-normalized) in source text
    source: MessageEvent
    counterparty_label: str | None = None
    due_at: datetime | None = None
    extractor: str = "unknown"
    extraction_confidence: float = 0.7


@dataclass
class LoopCandidate:
    kind: str
    origin: str
    dedupe_key: str
    counterparty_key: str
    counterparty_label: str | None
    title: str
    evidence: list[dict[str, Any]]
    topic_tokens: list[str]
    confidence: float
    opened_at: datetime
    due_at: datetime | None = None
    cadence_baseline_hours: float | None = None
    why_now: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    initial_state: str = "proposed"


@dataclass
class SyncResult:
    created: list[OpenLoop] = field(default_factory=list)
    updated: list[OpenLoop] = field(default_factory=list)
    closed: list[OpenLoop] = field(default_factory=list)
    closure_proposed: list[OpenLoop] = field(default_factory=list)
    suppressed_skipped: int = 0
    rejected_proposals: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# Deterministic helpers
# --------------------------------------------------------------------------


def topic_tokens(*texts: str) -> list[str]:
    seen: list[str] = []
    for text in texts:
        # Unicode tokens (N1): a French/CJK topic survives whole instead
        # of fragmenting to ASCII pieces. Min length 3 as before; a
        # spaceless CJK phrase is one token, which still matches itself
        # for closure overlap.
        for token in _unicode_tokens(text):
            if len(token) >= 3 and token not in _STOPWORDS and token not in seen:
                seen.append(token)
    return seen[:16]


def _evidence(msg: MessageEvent) -> dict[str, Any]:
    quote = (msg.subject + " — " if msg.subject else "") + msg.text.strip()
    return {
        "stream": msg.stream,
        "thread_key": msg.thread_key,
        "direction": msg.direction,
        "event_kind": msg.event_kind,
        "occurred_at": _naive(msg.occurred_at).isoformat(),
        "quote": quote[:500],
        "source_ref": msg.source_ref,
    }


def _dedupe(kind: str, *parts: str) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:24]
    return f"{kind}:{digest}"


def _is_filtered(msg: MessageEvent) -> bool:
    return (
        msg.is_machine
        or msg.is_list
        or msg.cc_only
        or msg.muted
        or bool(_MACHINE_KEY.search(msg.counterparty_key))
    )


def cadence_baseline_hours(messages: list[MessageEvent], counterparty_key: str) -> float | None:
    """Median hours from our outbound ask to their next inbound reply."""
    ordered = sorted(
        (m for m in messages if m.counterparty_key == counterparty_key and m.event_kind == "message"),
        key=lambda m: m.occurred_at,
    )
    latencies: list[float] = []
    pending_outbound: datetime | None = None
    for msg in ordered:
        if msg.direction == "outbound":
            pending_outbound = _naive(msg.occurred_at)
        elif pending_outbound is not None:
            delta = (_naive(msg.occurred_at) - pending_outbound).total_seconds() / 3600
            if 0 < delta <= 30 * 24:
                latencies.append(delta)
            pending_outbound = None
    if len(latencies) < 2:
        return None
    return float(statistics.median(latencies))


def age_threshold_hours(kind: str, cadence: float | None) -> float:
    floor = WAITING_FLOOR_HOURS if kind == "waiting_on_them" else OWE_REPLY_FLOOR_HOURS
    if cadence is None:
        return floor
    return min(THRESHOLD_CAP_HOURS, max(floor, CADENCE_MULTIPLIER * cadence))


def _fmt_days(hours: float) -> str:
    if hours < 36:
        return f"{hours:.0f}h"
    return f"{hours / 24:.0f}d"


# --------------------------------------------------------------------------
# Detectors (pure; synthetic fixtures drive these directly in tests)
# --------------------------------------------------------------------------


def detect_thread_loops(messages: list[MessageEvent], *, now: datetime) -> list[LoopCandidate]:
    """waiting_on_them / owe_reply from last-message direction + age + ask.

    The ask pattern is an English semantic regex, so candidates are
    proposals at band confidence — the user ratifies, or not.
    Machine/list/cc-only/muted mail is filtered before detection.
    """
    now = _naive(now)
    threads: dict[tuple[str, str], list[MessageEvent]] = {}
    two_way: set[str] = set()
    directions: dict[str, set[str]] = {}
    for msg in messages:
        if msg.event_kind != "message" or _is_filtered(msg):
            continue
        directions.setdefault(msg.counterparty_key, set()).add(msg.direction)
        thread = msg.thread_key or f"{msg.stream}:{msg.counterparty_key}"
        threads.setdefault((msg.counterparty_key, thread), []).append(msg)
    two_way = {k for k, v in directions.items() if v == {"inbound", "outbound"}}

    candidates: list[LoopCandidate] = []
    for (counterparty, thread), msgs in threads.items():
        msgs.sort(key=lambda m: m.occurred_at)
        last = msgs[-1]
        age_hours = (now - _naive(last.occurred_at)).total_seconds() / 3600
        cadence = cadence_baseline_hours(messages, counterparty)
        label = last.counterparty_label or counterparty
        has_ask = bool(_ASK.search(f"{last.subject}\n{last.text}"))

        if last.direction == "outbound":
            # Sent mail with no ask is handled mail, not a loop.
            if not has_ask:
                continue
            kind = "waiting_on_them"
            threshold = age_threshold_hours(kind, cadence)
            if age_hours < threshold:
                continue
            why = f"You asked {label} {_fmt_days(age_hours)} ago; no reply in any stream."
            if cadence:
                why += f" They usually reply in ~{_fmt_days(cadence)}."
            title = f"Waiting on {label}"
        else:
            # Inbound unanswered: require an ask, or an established two-way
            # relationship (importance proxy), so newsletters never loop.
            if not has_ask and counterparty not in two_way:
                continue
            kind = "owe_reply"
            threshold = age_threshold_hours(kind, cadence)
            if age_hours < threshold:
                continue
            why = f"{label} wrote {_fmt_days(age_hours)} ago; you haven't replied."
            title = f"Reply to {label}"

        confidence = (
            THREAD_LOOP_CONFIDENCE_ASK if has_ask
            else THREAD_LOOP_CONFIDENCE_TWO_WAY
        )
        candidates.append(
            LoopCandidate(
                kind=kind,
                origin="deterministic",
                dedupe_key=_dedupe(kind, counterparty, thread),
                counterparty_key=counterparty,
                counterparty_label=last.counterparty_label,
                title=title,
                evidence=[_evidence(last)],
                topic_tokens=topic_tokens(last.subject, last.text),
                confidence=confidence,
                opened_at=_naive(last.occurred_at),
                cadence_baseline_hours=cadence,
                why_now=why,
                data={"thread_key": thread, "stream": last.stream,
                      "threshold_hours": threshold,
                      "age_hours": round(age_hours, 1),
                      "has_ask": has_ask,
                      "confidence_band": "uncalibrated_proposal"},
                # Ask-regex semantics: proposed, brief-visible, one-tap
                # ratify. Never auto-ratified, never push-eligible.
                initial_state="proposed",

            )
        )
    return candidates


_WEEKDAYS = {name: i for i, name in enumerate(
    ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"])}


def _parse_due(when: str | None, *, base: datetime) -> datetime | None:
    if not when:
        return None
    when = when.casefold().strip()
    if when == "tomorrow":
        return base + timedelta(days=1)
    if when in {"tonight", "eod", "end of day"}:
        return base.replace(hour=23, minute=59)
    if when in _WEEKDAYS:
        delta = (_WEEKDAYS[when] - base.weekday()) % 7 or 7
        return (base + timedelta(days=delta)).replace(hour=17, minute=0)
    return None


_DELIVERABLE_OUT = re.compile(
    r"\bI(?:'ll| will) (?:send|share|get|bring|finish|write|prepare|have|email|upload) "
    r"(?P<what>[^.!?\n]{3,70}?)(?: by (?P<when>monday|tuesday|wednesday|thursday|"
    r"friday|saturday|sunday|tomorrow|tonight|eod|end of day))?(?=[.!?\n]|$)",
    re.IGNORECASE,
)
_DELIVERABLE_IN = re.compile(
    r"\b(?:we|I)(?:'ll| will) (?:send|share|get|email) (?:you )?"
    r"(?P<what>[^.!?\n]{3,70}?)(?: by (?P<when>monday|tuesday|wednesday|thursday|"
    r"friday|saturday|sunday|tomorrow|tonight|eod|end of day))?(?=[.!?\n]|$)",
    re.IGNORECASE,
)


def extract_commitment_proposals(messages: list[MessageEvent]) -> list[ExtractionProposal]:
    """Narrow heuristic extractor for owe_deliverable / owed_to_me.

    This is a stand-in for a model extractor and obeys the same contract:
    quote-anchored proposals only. A model extractor replaces the pattern
    matching, never the proposal-only state or the grounding check.
    """
    proposals: list[ExtractionProposal] = []
    for msg in messages:
        if msg.event_kind != "message" or _is_filtered(msg):
            continue
        pattern = _DELIVERABLE_OUT if msg.direction == "outbound" else _DELIVERABLE_IN
        for match in pattern.finditer(msg.text):
            what = match.group("what").strip(" ,")
            # "I'll send it" / "I'll get back to you" carry no deliverable.
            if what.casefold() in {"it", "that", "back to you", "you"} or len(what) < 4:
                continue
            due = _parse_due(match.group("when"), base=_naive(msg.occurred_at))
            kind = "owe_deliverable" if msg.direction == "outbound" else "owed_to_me"
            label = msg.counterparty_label or msg.counterparty_key
            title = (
                f"You promised {label}: {what}" if kind == "owe_deliverable"
                else f"{label} promised you: {what}"
            )
            proposals.append(
                ExtractionProposal(
                    kind=kind,
                    counterparty_key=msg.counterparty_key,
                    counterparty_label=msg.counterparty_label,
                    title=title[:200],
                    quote=match.group(0).strip(),
                    source=msg,
                    due_at=due,
                    extractor="heuristic-regex-v1",
                    # Band, not a probability (N5): brief-visible,
                    # nowhere near the push bar.
                    extraction_confidence=0.55 if due else 0.50,
                )
            )
    return proposals


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def validate_proposal(proposal: ExtractionProposal) -> str | None:
    """Grounding gate. Returns a rejection reason, or None if admissible."""
    if proposal.kind not in EXTRACTED_KINDS:
        return f"extraction may not create kind {proposal.kind!r}"
    if _is_filtered(proposal.source):
        return "source is machine/list/cc-only/muted"
    if proposal.kind == "owe_deliverable" and proposal.source.direction != "outbound":
        return "owe_deliverable must come from sent mail"
    if proposal.kind == "owed_to_me" and proposal.source.direction != "inbound":
        return "owed_to_me must come from inbound mail"
    if not proposal.quote.strip():
        return "proposal has no evidence quote"
    if _normalize_ws(proposal.quote) not in _normalize_ws(proposal.source.text):
        return "quote does not appear in source text (ungrounded)"
    if proposal.counterparty_key != proposal.source.counterparty_key:
        return "counterparty does not match source"
    return None


# --------------------------------------------------------------------------
# Persistence: sync candidates/proposals/watches, then cross-stream closure
# --------------------------------------------------------------------------


async def _upsert(
    session: AsyncSession, owner: uuid.UUID, candidate: LoopCandidate, result: SyncResult
) -> OpenLoop | None:
    from app.services.forget_tombstones import is_tombstoned

    if await is_tombstoned(session, owner, "open_loop_dedupe", candidate.dedupe_key):
        # Forgotten loop (evidence erased): never re-propose it.
        result.suppressed_skipped += 1
        return None
    existing = await session.scalar(
        select(OpenLoop).where(
            OpenLoop.owner_user_id == owner, OpenLoop.dedupe_key == candidate.dedupe_key
        )
    )
    if existing is not None:
        if existing.state in {"dropped", "suppressed", "closed"}:
            # Tombstone: never re-propose what the user dropped, and never
            # resurrect a closed loop from the same evidence.
            result.suppressed_skipped += 1
            return None
        # Refresh mutable facts; never move opened_at (age honesty).
        # A user-ratified loop is never downgraded. A legacy
        # auto-ratified thread/extraction loop (ratified by the old
        # regex rule, no user verdict on record) demotes to proposed
        # on refresh — the demotion must reach rows already minted,
        # not just new candidates (N4).
        if (
            existing.state == "ratified"
            and candidate.initial_state == "proposed"
            and (existing.data or {}).get("ratified_by") != "user"
        ):
            existing.state = "proposed"
            existing.data = {
                **(existing.data or {}),
                "demoted_from_auto_ratified": True,
            }
        existing.evidence = candidate.evidence
        existing.topic_tokens = candidate.topic_tokens
        # Band confidence replaces, never maxes: max() would preserve
        # the old invented 0.92 forever. User-ratified loops keep the
        # higher of the two (their verdict is the evidence).
        existing.confidence = (
            max(existing.confidence, candidate.confidence)
            if (existing.data or {}).get("ratified_by") == "user"
            else candidate.confidence
        )
        existing.why_now = candidate.why_now
        existing.cadence_baseline_hours = candidate.cadence_baseline_hours
        if candidate.due_at is not None:
            existing.due_at = candidate.due_at
        existing.data = {**(existing.data or {}), **candidate.data}
        from app.services.subjects import _loop_lineage_refs, tag_derived_row

        await tag_derived_row(session, existing, _loop_lineage_refs(existing))
        existing.updated_at = _utcnow()
        session.add(existing)
        result.updated.append(existing)
        return existing
    loop = OpenLoop(
        owner_user_id=owner,
        kind=candidate.kind,
        state=candidate.initial_state,
        origin=candidate.origin,
        dedupe_key=candidate.dedupe_key,
        counterparty_key=candidate.counterparty_key,
        counterparty_label=candidate.counterparty_label,
        title=candidate.title,
        evidence=candidate.evidence,
        topic_tokens=candidate.topic_tokens,
        confidence=candidate.confidence,
        opened_at=candidate.opened_at,
        due_at=candidate.due_at,
        cadence_baseline_hours=candidate.cadence_baseline_hours,
        why_now=candidate.why_now,
        data=candidate.data,
    )
    from app.services.subjects import _loop_lineage_refs, tag_derived_row

    await tag_derived_row(session, loop, _loop_lineage_refs(loop))
    session.add(loop)
    result.created.append(loop)
    # Calibration gate record (REAUDIT-c3 §6): every loop creation with
    # its band confidence and state, joinable by dedupe subject.
    from app.services.gate_log import log_gate_outcome

    log_gate_outcome(
        "open_loop_create", candidate.initial_state,
        score=candidate.confidence,
        threshold=PROPOSAL_BRIEF_MIN_CONFIDENCE,
        item_kind=candidate.kind, via=candidate.origin,
        subject_type="open_loop_dedupe",
        subject_id=candidate.dedupe_key,
        snapshot={
            "kind": candidate.kind, "origin": candidate.origin,
            "confidence": candidate.confidence,
            "initial_state": candidate.initial_state,
            "confidence_band": (candidate.data or {}).get(
                "confidence_band"),
            "extractor": (candidate.data or {}).get("extractor"),
        },
    )
    return loop


def _closure_match(loop: OpenLoop, msg: MessageEvent) -> str | None:
    """Return 'auto' | 'propose' | None for one piece of closure evidence."""
    if msg.counterparty_key != loop.counterparty_key or _is_filtered(msg):
        return None
    if _naive(msg.occurred_at) <= loop.opened_at:
        return None
    same_thread = bool(
        msg.thread_key and (loop.data or {}).get("thread_key") == msg.thread_key
    )
    overlap = bool(set(loop.topic_tokens or []) & set(topic_tokens(msg.subject, msg.text)))
    if not (same_thread or overlap):
        return None
    if loop.kind == "waiting_on_them":
        if msg.direction == "inbound" and msg.event_kind in {"message", "calendar_invite"}:
            return "auto"
    elif loop.kind == "owe_reply":
        if msg.direction == "outbound" and msg.event_kind == "message":
            return "auto"
    elif loop.kind == "owe_deliverable":
        if msg.direction == "outbound" and (
            msg.event_kind == "artifact_sent" or msg.has_attachment
        ):
            return "propose"  # extracted kind: grey out, ratify to close
    elif loop.kind == "owed_to_me" and msg.direction == "inbound" and (
        msg.event_kind == "artifact_received" or msg.has_attachment
    ):
        return "propose"
    # inferred_gap and confirmed_watch never close from message evidence.
    return None


async def apply_closure_evidence(
    session: AsyncSession,
    owner: uuid.UUID,
    messages: list[MessageEvent],
    result: SyncResult,
) -> None:
    """Cross-stream closure: a reply in Messages closes an email loop."""
    loops = list(
        await session.scalars(
            select(OpenLoop).where(
                OpenLoop.owner_user_id == owner,
                col(OpenLoop.state).in_(OPEN_STATES),
                OpenLoop.closure_state == "none",
            )
        )
    )
    for loop in loops:
        for msg in sorted(messages, key=lambda m: m.occurred_at):
            verdict = _closure_match(loop, msg)
            if verdict is None:
                continue
            loop.closure_evidence = {
                **_evidence(msg),
                "cross_stream": msg.stream != (loop.data or {}).get("stream"),
                "matched_on": "thread"
                if msg.thread_key and (loop.data or {}).get("thread_key") == msg.thread_key
                else "topic",
            }
            loop.updated_at = _utcnow()
            if verdict == "auto":
                loop.state = "closed"
                loop.closure_state = "confirmed"
                loop.closed_at = _naive(msg.occurred_at)
                loop.resolution_label = "auto_closed"
                result.closed.append(loop)
            else:
                loop.closure_state = "proposed"
                result.closure_proposed.append(loop)
            session.add(loop)
            break


async def sync_open_loops(
    session: AsyncSession,
    owner: uuid.UUID,
    messages: list[MessageEvent],
    *,
    now: datetime | None = None,
    watches: list[WatchEvent] | None = None,
    proposals: list[ExtractionProposal] | None = None,
    run_heuristic_extractor: bool = True,
) -> SyncResult:
    """One deterministic sync pass over normalized stream evidence.

    Order matters: closure evidence is applied to pre-existing loops first
    (a reply that arrived since the last pass closes before re-detection
    can refresh the loop), then detectors/extraction upsert, then closure
    runs again so same-batch cross-stream evidence closes fresh loops.
    """
    now = _naive(now or _utcnow())
    result = SyncResult()
    await apply_closure_evidence(session, owner, messages, result)
    await session.flush()

    for candidate in detect_thread_loops(messages, now=now):
        await _upsert(session, owner, candidate, result)

    all_proposals = list(proposals or [])
    if run_heuristic_extractor:
        all_proposals += extract_commitment_proposals(messages)
    for proposal in all_proposals:
        reason = validate_proposal(proposal)
        if reason:
            result.rejected_proposals.append(f"{proposal.kind}: {reason}")
            continue
        label = proposal.counterparty_label or proposal.counterparty_key
        await _upsert(
            session,
            owner,
            LoopCandidate(
                kind=proposal.kind,
                origin="extraction",
                dedupe_key=_dedupe(
                    proposal.kind, proposal.counterparty_key, _normalize_ws(proposal.quote)
                ),
                counterparty_key=proposal.counterparty_key,
                counterparty_label=proposal.counterparty_label,
                title=proposal.title,
                evidence=[{**_evidence(proposal.source), "quote": proposal.quote[:500]}],
                topic_tokens=topic_tokens(proposal.title, proposal.quote),
                # Extraction confidence can lower a claim, never raise it
                # to ratified (P4.2): cap below the auto-apply band. The
                # heuristic regex extractor is capped harder (N5) — its
                # confidence is invented until calibrated.
                confidence=min(
                    proposal.extraction_confidence,
                    HEURISTIC_EXTRACTOR_CONFIDENCE_CAP
                    if proposal.extractor.startswith("heuristic")
                    else 0.86,
                ),
                opened_at=_naive(proposal.source.occurred_at),
                due_at=_naive(proposal.due_at) if proposal.due_at else None,
                why_now=(
                    f"Extracted from {'your sent' if proposal.source.direction == 'outbound' else 'incoming'} "
                    f"{proposal.source.stream} with {label} — proposal until you keep it."
                ),
                data={"extractor": proposal.extractor, "stream": proposal.source.stream,
                      "thread_key": proposal.source.thread_key},
                initial_state="proposed",
            ),
            result,
        )

    for watch in watches or []:
        await _sync_watch(session, owner, watch, now=now, result=result)

    await session.flush()
    await apply_closure_evidence(session, owner, messages, result)
    await session.commit()
    return result


async def _sync_watch(
    session: AsyncSession, owner: uuid.UUID, watch: WatchEvent,
    *, now: datetime, result: SyncResult,
) -> None:
    await session.flush()  # cap count must see watches created this pass
    dedupe = _dedupe("confirmed_watch", watch.watch_key)
    existing = await session.scalar(
        select(OpenLoop).where(
            OpenLoop.owner_user_id == owner, OpenLoop.dedupe_key == dedupe
        )
    )
    if watch.state in {"completed", "cancelled"}:
        # Auto-stop: a finished watch closes itself, no nudge about it.
        if existing is not None and existing.state in OPEN_STATES:
            existing.state = "closed"
            existing.closure_state = "confirmed"
            existing.closed_at = now
            existing.resolution_label = f"watch_{watch.state}"
            existing.closure_evidence = {"detail": watch.detail, "source_ref": watch.source_ref}
            existing.updated_at = _utcnow()
            session.add(existing)
            result.closed.append(existing)
        return
    active_count = len(list(await session.scalars(
        select(OpenLoop.id).where(
            OpenLoop.owner_user_id == owner,
            OpenLoop.kind == "confirmed_watch",
            col(OpenLoop.state).in_(("ratified", "snoozed")),
        )
    )))
    over_cap = existing is None and active_count >= MAX_ACTIVE_WATCHES
    candidate = LoopCandidate(
        kind="confirmed_watch",
        origin="structured",
        dedupe_key=dedupe,
        counterparty_key=watch.counterparty_key,
        counterparty_label=watch.counterparty_label,
        title=watch.title,
        evidence=[{"stream": "structured", "quote": watch.detail or watch.title,
                   "source_ref": watch.source_ref, "occurred_at": now.isoformat()}],
        topic_tokens=topic_tokens(watch.title, watch.detail),
        confidence=0.98,
        opened_at=now,
        due_at=_naive(watch.due_at) if watch.due_at else None,
        why_now=(
            f"Watching {watch.title}."
            + (" State changed." if watch.state == "changed" else "")
            + (f" Over the {MAX_ACTIVE_WATCHES}-watch cap — kept as a proposal."
               if over_cap else "")
        ),
        data={"watch_key": watch.watch_key, "watch_state": watch.state,
              "state_changed": watch.state == "changed",
              "ratification": "structured_confirmed"},
        initial_state="proposed" if over_cap else "ratified",
    )
    loop = await _upsert(session, owner, candidate, result)
    if loop is not None and loop.state == "proposed" and active_count < MAX_ACTIVE_WATCHES:
        # A watch slot freed: structured-confirmed state applies. This is
        # not a user ratification verdict and is never labeled as one.
        loop.state = "ratified"
        session.add(loop)
    if loop is not None and watch.state == "changed":
        loop.data = {**(loop.data or {}), "state_changed": True,
                     "state_changed_at": now.isoformat()}
        session.add(loop)


# --------------------------------------------------------------------------
# Ratification labels: keep / drop / done / handled-elsewhere / snooze
# --------------------------------------------------------------------------


async def _get_owned(session: AsyncSession, owner: uuid.UUID, loop_id: uuid.UUID) -> OpenLoop:
    loop = await session.get(OpenLoop, loop_id)
    if loop is None or loop.owner_user_id != owner:
        raise LookupError("open loop not found")
    return loop


def ratification_provenance(loop: OpenLoop) -> str:
    """How this loop came to be tracked; only "explicit" is a user verdict."""
    provenance = (loop.data or {}).get("ratification")
    if provenance:
        return str(provenance)
    if loop.state == "proposed":
        return "proposed"
    return "auto_applied_mechanical" if loop.origin == "deterministic" else "structured_confirmed"


async def _close_ask_verdict(
    session: AsyncSession, owner: uuid.UUID, loop: OpenLoop, verdict: str
) -> None:
    from app.services.amendments import record_ask_verdict

    await record_ask_verdict(
        session, owner, subject_type="open_loop", subject_id=loop.id,
        verdict=verdict, ask_class="commitment",
    )


async def ratify(session: AsyncSession, owner: uuid.UUID, loop_id: uuid.UUID) -> OpenLoop:
    loop = await _get_owned(session, owner, loop_id)
    if loop.state in {"closed", "dropped"}:
        raise ValueError(f"cannot ratify a {loop.state} loop")
    loop.state = "ratified"
    loop.snoozed_until = None
    loop.data = {**(loop.data or {}), "ratification": "explicit",
                 "ratified_by": "user",
                 "ratified_at": _utcnow().isoformat()}
    loop.updated_at = _utcnow()
    session.add(loop)
    await _close_ask_verdict(session, owner, loop, "ratified")
    await session.commit()
    return loop


async def drop(
    session: AsyncSession, owner: uuid.UUID, loop_id: uuid.UUID,
    *, label: str = "not_a_loop",
) -> OpenLoop:
    """Dismissal is a labeled negative + suppression tombstone, not a snooze."""
    if label not in {"not_a_loop", "wrong_time"}:
        raise ValueError("drop label must be not_a_loop or wrong_time")
    loop = await _get_owned(session, owner, loop_id)
    loop.state = "dropped"
    loop.resolution_label = label
    loop.closed_at = _utcnow()
    loop.updated_at = _utcnow()
    session.add(loop)
    await _close_ask_verdict(session, owner, loop, "rejected")
    await session.commit()
    return loop


async def mark_done(
    session: AsyncSession, owner: uuid.UUID, loop_id: uuid.UUID,
    *, label: str = "done",
) -> OpenLoop:
    if label not in {"done", "handled_elsewhere"}:
        raise ValueError("done label must be done or handled_elsewhere")
    loop = await _get_owned(session, owner, loop_id)
    loop.state = "closed"
    loop.closure_state = "confirmed"
    loop.resolution_label = label
    loop.closed_at = _utcnow()
    loop.updated_at = _utcnow()
    session.add(loop)
    await session.commit()
    return loop


async def snooze(
    session: AsyncSession, owner: uuid.UUID, loop_id: uuid.UUID,
    *, until: datetime, now: datetime | None = None,
) -> OpenLoop:
    """One defer, then suppress (google.md §3.5)."""
    now = _naive(now or _utcnow())
    loop = await _get_owned(session, owner, loop_id)
    if loop.state in {"closed", "dropped"}:
        raise ValueError(f"cannot snooze a {loop.state} loop")
    loop.snooze_count += 1
    if loop.snooze_count >= 2:
        loop.state = "suppressed"
        loop.snoozed_until = now + timedelta(days=SECOND_SNOOZE_SUPPRESS_DAYS)
        loop.resolution_label = "wrong_time"
    else:
        loop.state = "snoozed"
        loop.snoozed_until = _naive(until)
    loop.updated_at = _utcnow()
    session.add(loop)
    await _close_ask_verdict(session, owner, loop, "deferred")
    await session.commit()
    return loop


# --------------------------------------------------------------------------
# Surface ladder
# --------------------------------------------------------------------------

SURFACES = ("in_context", "brief", "cue", "push", "voice")


def _surfaced_on(loop: OpenLoop, surface: str, day: datetime) -> bool:
    for entry in loop.surface_history or []:
        if entry.get("surface") == surface and str(entry.get("at", ""))[:10] == day.date().isoformat():
            return True
    return False


def eligible_surface(
    loop: OpenLoop,
    *,
    now: datetime | None = None,
    attention_level: str = AttentionLevel.INTERRUPT_FOR_CONSEQUENCES.value,
    push_budget_remaining: int = 0,
    in_user_session: bool = False,
    cue_counterparty_key: str | None = None,
) -> str | None:
    """Highest rung this loop may use right now, or None for silence.

    Precision bars per rung:
    - brief (pull): proposed loops above 0.40 may surface only as
      proposal-only asks charged to the AskLedger (brief_open_loops) —
      the user came to triage and ratification happens here; never as
      tracked facts, never push/cue/voice.
    - cue: ratified only, and only when the counterparty is in context.
    - push: ratified, budget remains, not already brief/push-surfaced
      today, and a trigger (deadline within lead, watch state change, or
      age >= 3x threshold). Structured kinds need confidence >= 0.85;
      a user-ratified thread loop's verdict supersedes its band
      confidence; extracted kinds push only inside deadline lead.
    - voice: ratified only, inside a user-started session. Never a
      voice push by default.
    """
    now = _naive(now or _utcnow())
    if attention_level == AttentionLevel.OFF.value:
        return None
    if loop.state in {"closed", "dropped", "suppressed"}:
        return None
    if loop.state == "snoozed" and loop.snoozed_until and loop.snoozed_until > now:
        return None
    if loop.state == "proposed":
        return "brief" if loop.confidence >= PROPOSAL_BRIEF_MIN_CONFIDENCE else None

    # Ratified (or snooze-expired).
    if in_user_session:
        return "voice"
    deadline_lead = loop.due_at is not None and loop.due_at - now <= PUSH_DEADLINE_LEAD
    threshold = float((loop.data or {}).get("threshold_hours") or WAITING_FLOOR_HOURS)
    age_hours = (now - loop.opened_at).total_seconds() / 3600
    trigger = bool(
        deadline_lead
        or (loop.data or {}).get("state_changed")
        or age_hours >= 3 * threshold
    )
    precision_ok = (
        loop.confidence >= PUSH_MIN_CONFIDENCE
        or (loop.data or {}).get("ratified_by") == "user"
        if loop.kind in DETERMINISTIC_KINDS
        else deadline_lead
    )
    if (
        attention_level == AttentionLevel.INTERRUPT_FOR_CONSEQUENCES.value
        and push_budget_remaining > 0
        and trigger
        and precision_ok
        and not _surfaced_on(loop, "brief", now)
        and not _surfaced_on(loop, "push", now)
    ):
        return "push"
    if cue_counterparty_key and cue_counterparty_key == loop.counterparty_key:
        return "cue"
    return "brief"


async def record_surface(
    session: AsyncSession, loop: OpenLoop, surface: str, *, now: datetime | None = None
) -> OpenLoop:
    if surface not in SURFACES:
        raise ValueError(f"unknown surface {surface!r}")
    now = _naive(now or _utcnow())
    if not _surfaced_on(loop, surface, now):
        loop.surface_history = [
            *(loop.surface_history or []),
            {"surface": surface, "at": now.isoformat()},
        ][-50:]
        loop.updated_at = _utcnow()
        session.add(loop)
        await session.commit()
    return loop


# --------------------------------------------------------------------------
# Brief integration + follow-up draft (never sent)
# --------------------------------------------------------------------------

_NEXT_STEP = {
    "waiting_on_them": "Draft a bump, wait, or drop?",
    "owe_reply": "Reply, snooze, or drop?",
    "owe_deliverable": "Send the deliverable, or mark done?",
    "owed_to_me": "Chase it, wait, or drop?",
    "confirmed_watch": "Watching — no action unless it changes.",
    "inferred_gap": "Is this a real gap? Keep or drop?",
}


def _brief_rank(loop: OpenLoop, now: datetime) -> tuple:
    due_rank = 0 if (loop.due_at and loop.due_at <= now + PUSH_DEADLINE_LEAD) else 1
    state_rank = 0 if loop.state == "ratified" else 1
    closure_rank = 0 if loop.closure_state == "proposed" else 1
    return (due_rank, closure_rank, state_rank, loop.opened_at)


async def brief_open_loops(
    session: AsyncSession, owner: uuid.UUID, *, now: datetime | None = None, limit: int = 5
) -> tuple[list[dict[str, Any]], int, int]:
    """Pull-surface slice for the moment brief.

    Returns (items, total_tracked, proposal_pending_count).

    AMENDMENTS-1 (megaloop O): a proposed loop is never briefed as a
    tracked fact. It may appear only as a clearly proposal-only ask --
    ``proposal_only`` true, title hedged, next step keep-or-drop -- and
    only after charging the one AskLedger (commitment class, brief
    surface); over budget it is withheld and survives only in the
    neutral ``proposal_pending_count``. A proposed loop due within the
    due-escalation window is logged but never budget-denied, so a real
    deadline is not starved by the ask cap. Tracked (explicit /
    auto-applied mechanical / structured) loops are statements, not
    asks, and carry their ratification provenance.
    """
    now = _naive(now or _utcnow())
    settings = await get_attention_settings(session, owner)
    if settings.level == AttentionLevel.OFF.value:
        return [], 0, 0
    loops = list(
        await session.scalars(
            select(OpenLoop).where(
                OpenLoop.owner_user_id == owner,
                col(OpenLoop.state).in_(OPEN_STATES),
            )
        )
    )
    eligible = [
        loop for loop in loops
        if eligible_surface(loop, now=now, attention_level=settings.level) is not None
    ]
    eligible.sort(key=lambda loop: _brief_rank(loop, now))
    from app.services.amendments import (
        DUE_ESCALATION_WINDOW,
        charge_subject_ask,
        record_existing_ask,
    )

    items: list[dict[str, Any]] = []
    tracked_total = 0
    proposal_pending = 0
    charged_new = False
    for loop in eligible:
        proposal = loop.state == "proposed"
        if proposal:
            proposal_pending += 1
            if len(items) >= limit:
                continue
            due_escalation = (
                loop.due_at is not None
                and loop.due_at <= now + DUE_ESCALATION_WINDOW
            )
            if due_escalation:
                entry = await record_existing_ask(
                    session, owner, ask_class="commitment",
                    subject_type="open_loop", subject_id=loop.id,
                    surface="brief", surfaced_at=now,
                    value_score=float(loop.confidence or 0.0),
                )
                reason = None
            else:
                entry, reason = await charge_subject_ask(
                    session, owner, ask_class="commitment",
                    subject_type="open_loop", subject_id=loop.id,
                    surface="brief",
                    value_score=float(loop.confidence or 0.0), now=now,
                )
            if reason is not None:
                continue  # withheld; neutral count only, no title leak
            charged_new = charged_new or entry is not None
        else:
            tracked_total += 1
            if len(items) >= limit:
                continue
        quote = (loop.evidence or [{}])[0].get("quote", "")
        items.append(
            {
                "id": str(loop.id),
                "kind": loop.kind,
                "state": loop.state,
                "title": (
                    f"Proposal only, not tracked yet: {loop.title}"
                    if proposal else loop.title
                ),
                "counterparty": loop.counterparty_label or loop.counterparty_key,
                "why_now": loop.why_now,
                "evidence_quote": quote[:240],
                "due_at": loop.due_at.isoformat() + "Z" if loop.due_at else None,
                "age_days": round((now - loop.opened_at).total_seconds() / 86400, 1),
                "closure_proposed": loop.closure_state == "proposed",
                "next_step": (
                    "Proposal only — keep it to start tracking, or drop it."
                    if proposal
                    else "Looks handled elsewhere — confirm done?"
                    if loop.closure_state == "proposed"
                    else _NEXT_STEP.get(loop.kind, "Keep or drop?")
                ),
                "proposal": proposal,
                "proposal_only": proposal,
                "ratification": ratification_provenance(loop),
            }
        )
    if charged_new:
        await session.commit()
    return items, tracked_total, proposal_pending


_DRAFT_TEMPLATES = {
    "waiting_on_them": (
        "Hi {label},\n\nFollowing up on my note below — any update when you "
        "get a chance?\n\n> {quote}\n\nThanks!"
    ),
    "owed_to_me": (
        "Hi {label},\n\nChecking in on this — is it still on track?\n\n"
        "> {quote}\n\nThanks!"
    ),
    "owe_reply": "Hi {label},\n\nSorry for the slow reply — following up on:\n\n> {quote}\n",
    "owe_deliverable": (
        "Hi {label},\n\nAs promised, here it is — following up on:\n\n> {quote}\n"
    ),
}


async def stage_followup_draft(
    session: AsyncSession, owner: uuid.UUID, loop_id: uuid.UUID
) -> OpenLoop:
    """Stage a follow-up draft for approval. LifeLog never sends it."""
    loop = await _get_owned(session, owner, loop_id)
    template = _DRAFT_TEMPLATES.get(loop.kind)
    if template is None:
        raise ValueError(f"no follow-up draft for kind {loop.kind!r}")
    if loop.state in {"closed", "dropped"}:
        raise ValueError(f"cannot draft for a {loop.state} loop")
    quote = (loop.evidence or [{}])[0].get("quote", loop.title)
    loop.draft_text = template.format(
        label=loop.counterparty_label or loop.counterparty_key, quote=quote[:400]
    )
    loop.draft_state = "staged"
    loop.draft_staged_at = _utcnow()
    loop.updated_at = _utcnow()
    session.add(loop)
    await session.commit()
    return loop


async def approve_draft(
    session: AsyncSession, owner: uuid.UUID, loop_id: uuid.UUID
) -> dict[str, Any]:
    """Approve = hand the text back. Nothing is sent, queued, or notified."""
    loop = await _get_owned(session, owner, loop_id)
    if loop.draft_state != "staged" or not loop.draft_text:
        raise ValueError("no staged draft to approve")
    loop.draft_state = "approved"
    loop.updated_at = _utcnow()
    session.add(loop)
    await session.commit()
    return {
        "loop_id": str(loop.id),
        "draft_text": loop.draft_text,
        "sent": False,
        "instruction": "Draft approved. Send it yourself from your mail/messages app; "
        "LifeLog does not send follow-ups.",
    }


async def discard_draft(
    session: AsyncSession, owner: uuid.UUID, loop_id: uuid.UUID
) -> OpenLoop:
    loop = await _get_owned(session, owner, loop_id)
    loop.draft_state = "discarded"
    loop.draft_text = None
    loop.updated_at = _utcnow()
    session.add(loop)
    await session.commit()
    return loop


async def precision_report(session: AsyncSession, owner: uuid.UUID) -> dict[str, Any]:
    """Per-kind label counts for the simulation ledger (P14: measured precision)."""
    loops = list(
        await session.scalars(select(OpenLoop).where(OpenLoop.owner_user_id == owner))
    )
    report: dict[str, Any] = {}
    for loop in loops:
        bucket = report.setdefault(
            loop.kind,
            {"proposed": 0, "ratified": 0, "closed": 0, "dropped": 0,
             "suppressed": 0, "snoozed": 0},
        )
        if loop.state in bucket:
            bucket[loop.state] += 1
    for bucket in report.values():
        decided = bucket["ratified"] + bucket["closed"] + bucket["dropped"]
        bucket["kept_rate"] = (
            round((bucket["ratified"] + bucket["closed"]) / decided, 3) if decided else None
        )
    return report
