"""Reader abstention surface: saved, nothing tracked — check?

The silent-abstention failure: an obligation-bearing capture is read,
the reader proposes nothing (bad quote grounding, model caution, a
harness artifact), and no card, error, or nag ever appears. The capture
looks saved; the deadline is simply not tracked.

This is the cheap safety net: when processing completes with zero
tracked obligations/claims for a capture whose text is conservatively
obligation-like, surface one quiet Inbox hint with manual-entry and
dismiss choices. The regex is a recall hint, not the gate (audit A1):
its noun list is school-shaped, so a dated capture it does not
recognize (rent, shift swap, French board) gets one model second pass
— "anything owed here?" with a verbatim-quote requirement — before
silence. Ordinary notes must not nag, so the regex still requires
a due/deadline phrase with a date, or a task noun plus an action verb
plus a date — a weekday next to "final" or "project" is not an
obligation (sim-final: 23 hints in 14 days). Dismissal is respected for
the same text; tracked work resolves the hint; hints expire after
``ABSTENTION_TTL_DAYS`` and never inflate the headline pending count
(the brief reports them as a separate ``abstention_count``).
"""

import hashlib
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.captures import Capture
from app.models.context import ReviewItem
from app.models.files import Commitment
from app.services.gate_log import log_gate_outcome, stamp_gate_outcome
from app.services.textnorm import (
    ABBREVIATION_EXPANSIONS,
    DATE_STOPWORDS,
    canonical_key,
)
from app.services.textnorm import tokens as text_tokens

ABSTENTION_KIND = "reader_abstention"
ABSTENTION_SOURCE_TYPE = "capture_abstention"
ABSTENTION_TTL_DAYS = 7
ABSTENTION_CHOICES = [
    {"id": "manual_entry", "label": "Type in what's owed"},
    {"id": "accept", "label": "Checked — nothing to track"},
    {"id": "dismiss", "label": "Nothing to track"},
]

_DATEISH = re.compile(
    r"\b(?:mon|tue|wed|thu|fri|sat|sun)(?:day)?\b"
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+[0-9lios]{1,2}\b"
    r"|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"
    r"|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b(?:tomorrow|tmrw|tmrrw|tonight|next week|this week|eod|end of (?:the )?(?:day|week|month))\b"
    r"|\b(?:lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|demain)\b"
    r"|\b(?:janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|"
    r"septembre|octobre|novembre|décembre|decembre)\.?\s+\d{1,2}\b"
    r"|\b\d{1,2}\s+(?:janvier|février|fevrier|mars|avril|mai|juin|juillet|"
    r"août|aout|septembre|octobre|novembre|décembre|decembre)\b",
    re.IGNORECASE,
)
_DUE_PHRASE = re.compile(
    r"\b(?:due|deadline|submit(?:ted)? by|hand in by|turn in by|expires?|"
    r"must be (?:in|done|submitted)|no later than"
    r"|à remettre|remettre avant|remis le|à rendre|rendre avant|"
    r"échéance|date limite)\b",
    re.IGNORECASE,
)
_TASK_NOUN = re.compile(
    r"\b(?:homework|hwk|assignment|lab report|lab rpt|essay|quiz|exam|midterm|final|project|"
    r"presentation|application|form|permission slip|worksheet|problem set|"
    r"reading response|deadline)\b",
    re.IGNORECASE,
)
_ACTION_VERB = re.compile(
    r"\b(?:submit|hand in|turn in|finish|complete|prepare|study for|"
    r"remember to|don't forget|do not forget|need to|have to|must|"
    r"sign|pay|register|apply|write)\b",
    re.IGNORECASE,
)


def obligation_like(text: str | None) -> bool:
    """Conservative: due-phrase + date, or task noun + action + date.

    "The final exam schedule for Friday is posted" (noun + weekday, no
    action owed) and "Must be nice, see you Friday" (modal + weekday, no
    task) stay quiet; both fired under the old noun-or-modal heuristic.
    """
    if not text or not text.strip():
        return False
    stripped = text.strip()
    # Questions ask about an obligation; they do not state one the owner
    # owes ("Is the lab due tomorrow?"). Third-person possessive subjects
    # are someone else's work ("Her report is due Monday", "Jordan's
    # essay due Friday"). The per-line coverage hint (c1-ocr) runs this
    # over every reader-classified line, so both must stay quiet or plain
    # memories nag — while board lines ("Lab report due Monday") fire.
    if stripped.endswith("?"):
        return False
    if re.match(
        r"(?:her|his|their)\s+\w+"
        r"|my\s+(?:brother|sister|mother|father|mom|dad|friend|partner|"
        r"roommate|classmate|teacher|boss)(?:'s)?\b",
        stripped, re.IGNORECASE,
    ):
        return False
    if re.match(
        r"(?!(?:Today|Tomorrow|Tonight|Monday|Tuesday|Wednesday|Thursday|"
        r"Friday|Saturday|Sunday)'s\b)[A-Z][a-z]+'s\s+\w+",
        stripped,
    ):
        return False
    if not _DATEISH.search(text):
        return False
    if _DUE_PHRASE.search(text):
        return True
    # "Quiz on Jan 11": assessment + explicit calendar date is an
    # obligation even without "due" or an action verb. Weekday-only
    # mentions ("final is on Friday") stay quiet.
    if re.search(
        r"\b(?:quiz|exam|test|midterm|presentation)\b[^.\n]{0,40}\bon\s+"
        r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}"
        r"|\d{1,2}/\d{1,2})\b",
        text, re.IGNORECASE,
    ):
        return True
    return bool(_TASK_NOUN.search(text) and _ACTION_VERB.search(text))

# --- Coverage rescue (megaloop AR) -------------------------------------------
# Sim c5 brief misses student/retiree were reader misses, not admission:
# the dated line was in the capture, the reader proposed nothing for it,
# and the abstention/coverage hint that fired named no obligation -- its
# accept choice meant "checked, nothing to track", so a typical owner
# tapping accept silently dropped a real deadline. When an uncovered line
# itself states title + explicit calendar date verbatim ("X is due
# 2027-01-27"), that is format, not meaning inference: the hint becomes a
# provisional obligation card (hedged in brief/digest, accept tracks it,
# dismiss is respected). Weekday-only or undated lines keep the generic
# hint; cancellation/completion language never rescues.

_RESCUE_MONTH = (
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
    r"|janvier|janv\.?|février|fevrier|févr\.?|fevr\.?|mars|avril|avr\.?|mai"
    r"|juin|juillet|juil\.?|août|aout|septembre|octobre|novembre"
    r"|décembre|decembre|déc\.?"
)
_RESCUE_DATE = (
    r"(?:\d{4}-\d{2}-\d{2}"
    r"|(?:" + _RESCUE_MONTH + r")\s+"
    r"\d{1,2}(?:st|nd|rd|th|er|re)?(?:,?\s+\d{4})?"
    r"|\d{1,2}(?:st|nd|rd|th|er|re)?\s+"
    r"(?:" + _RESCUE_MONTH + r")"
    r"(?:,?\s+\d{4})?)"
)
_RESCUE_PATTERNS = (
    re.compile(
        rf"^(?:reminder:\s*)?(.{{3,120}}?)\s+is due\s+({_RESCUE_DATE})\b",
        re.IGNORECASE),
    re.compile(
        rf"^(.{{3,120}}?)\s*(?:—|--|-|:)\s*due\s+({_RESCUE_DATE})\b",
        re.IGNORECASE),
    re.compile(
        rf"^(.{{3,120}}?)\s+due\s+({_RESCUE_DATE})\b", re.IGNORECASE),
    # French immersion boards (BH: rescue was English-due-only, 0 French
    # rescues): "Devoir de maths à remettre le 12 janvier",
    # "Exposé remis le 20 janvier 2027", "Rapport — échéance le 3 mars".
    re.compile(
        rf"^(.{{3,120}}?)\s+(?:à remettre|a remettre|remettre avant|"
        rf"échéance|echeance|date limite|pour)\s+(?:le\s+)?({_RESCUE_DATE})\b",
        re.IGNORECASE),
    re.compile(
        rf"^(.{{3,120}}?)\s+remis\s+(?:le\s+)?({_RESCUE_DATE})\b",
        re.IGNORECASE),
)
_RESCUE_CLOSED = re.compile(
    r"\b(?:cancelled|canceled|completed|done|finished|no longer|annulé|annule)\b",
    re.IGNORECASE)
# BN guards (BH rescue FP shapes): line-level regex has no crossed-out,
# superseded, or addressee semantics, so those lines never rescue; the
# reader (or generic hint) owns them. Rescue is a guarded floor.
_RESCUE_GUARD = re.compile(
    r"\[crossed out|\bcrossed out\b|\bstruck through\b|~~|"
    r"\b(?:moved|rescheduled|postponed|renewed|extended|superseded|"
    r"replaced by|changed to|now due|instead|reporté|reporte|déplacé|deplace)\b|"
    r"\bcc(?:'d|ed)?\b|\bfor your information\b|^\s*fyi\b|"
    r"^\s*(?:his|her|their)\s+\w+",
    re.IGNORECASE)
# Combining long stroke overlay (OCR strikethrough) anywhere in line.
_RESCUE_STROKE = "̶"
_FR_MONTHS = {
    "janvier": 1, "janv": 1, "février": 2, "fevrier": 2, "févr": 2,
    "fevr": 2, "mars": 3, "avril": 4, "avr": 4, "mai": 5, "juin": 6,
    "juillet": 7, "juil": 7, "août": 8, "aout": 8, "septembre": 9,
    "octobre": 10, "novembre": 11, "décembre": 12, "decembre": 12,
    "déc": 12,
}


def _rescue_due(raw: str, anchor: date) -> date | None:
    raw = raw.strip().rstrip(".")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        pass
    cleaned = re.sub(r"(\d)(?:st|nd|rd|th|er|re)\b", r"\1", raw, flags=re.I)
    cleaned = cleaned.replace(".", "").replace(",", "")
    # French month names: map to a number, then plain arithmetic.
    fr = re.search(
        r"(?:(\d{1,2})\s+)?([a-zàâéèêîôûç]+)(?:\s+(\d{1,2}))?(?:\s+(\d{4}))?$",
        cleaned.casefold())
    if fr and fr.group(2) in _FR_MONTHS:
        day_number = int(fr.group(1) or fr.group(3) or 0)
        year = int(fr.group(4)) if fr.group(4) else None
        try:
            parsed = date(year or anchor.year, _FR_MONTHS[fr.group(2)],
                          day_number)
        except ValueError:
            return None
        if year is None and (anchor - parsed).days > 30:
            parsed = parsed.replace(year=anchor.year + 1)
        return parsed
    for fmt in ("%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y",
                "%b %d", "%B %d", "%d %b", "%d %B"):
        try:
            parsed = datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
        if "%Y" not in fmt:
            parsed = parsed.replace(year=anchor.year)
            if (anchor - parsed).days > 30:
                parsed = parsed.replace(year=anchor.year + 1)
        return parsed
    return None


def _cc_only_context(context: str | None) -> bool:
    """Owner merely cc'd: a Cc header with a To addressed elsewhere."""
    if not context:
        return False
    return bool(
        re.search(r"^\s*cc\s*:", context, re.IGNORECASE | re.MULTILINE)
        and re.search(r"^\s*to\s*:", context, re.IGNORECASE | re.MULTILINE))


def rescue_obligations(
    lines: list[str], *, anchor: date | None = None,
    context: str | None = None,
) -> list[dict]:
    """Verbatim title+explicit-date obligations from uncovered lines.

    Guarded floor (BN/BH): crossed-out, superseded/moved, cc-only,
    other-person, and recently-past no-year (Dec-18 roll) lines never
    rescue — they keep the generic hint for the reader/human. The same
    title rescued at two different dates is a move the regex cannot
    adjudicate, so neither reading rescues.
    """
    if _cc_only_context(context):
        return []
    anchor = anchor or _now().date()
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for line in lines:
        text = line.strip(" \t\u2022*-\u2013\u2014")
        if (not text or text.endswith("?") or _RESCUE_CLOSED.search(text)
                or _RESCUE_GUARD.search(text) or _RESCUE_STROKE in text):
            continue
        for pattern in _RESCUE_PATTERNS:
            match = pattern.match(text)
            if not match:
                continue
            title = match.group(1).strip(" \t:;-\u2013\u2014")
            # Strip a leading subject/from header remnant, never invent.
            title = re.sub(r"^(?:subject|re|fwd?)\s*:\s*", "", title,
                           flags=re.I).strip()
            # Other person's work: possessive title ("Maya's portfolio",
            # "Dr Patel's schedule") is not the owner's to rescue.
            if re.match(r"(?:[^\W\d_][^\W\d_'\u2019-]*\s+)?"
                        r"[^\W\d_][^\W\d_'\u2019-]*['\u2019]s\s+\w", title):
                break
            due = _rescue_due(match.group(2), anchor)
            if due is None or len(title) < 3 or len(title.split()) > 14:
                continue
            # Dec-18 roll: no explicit year, most recent occurrence
            # recently past, committed reading far out => stale-or-next
            # is the reader's call, never a silent rescue.
            if not re.search(r"\d{4}", match.group(2)) \
                    and (due - anchor).days > 300:
                try:
                    recent = due.replace(year=due.year - 1)
                except ValueError:
                    recent = None
                if recent is not None and 1 <= (anchor - recent).days <= 60:
                    break
            if not obligation_like(text):
                continue
            key = (canonical_key(title), due.isoformat())
            if key in seen:
                break
            seen.add(key)
            out.append({"title": title, "due_date": due.isoformat(),
                        "line": text[:400]})
            break
    # Same title, two dates = superseded/moved pair (library Jan 9 -> 23):
    # regex cannot know which is final, so rescue neither.
    by_title: dict[str, set[str]] = {}
    for item in out:
        by_title.setdefault(canonical_key(item["title"]), set()).add(
            item["due_date"])
    return [item for item in out
            if len(by_title[canonical_key(item["title"])]) == 1]


def _apply_rescue(item: ReviewItem, rescues: list[dict]) -> None:
    """Turn a hint carrying verbatim dated lines into a provisional card."""
    if not rescues:
        return
    first = rescues[0]
    item.title = (
        f"Track this obligation? {first['title']}" if len(rescues) == 1
        else f"Track {len(rescues)} possible deadlines?")
    item.summary = (
        "LifeLog read this but didn't track "
        + ("this deadline" if len(rescues) == 1 else "these deadlines")
        + "; the source line states "
        + ("it" if len(rescues) == 1 else "them")
        + " verbatim:\n"
        + "\n".join(
            f"\u2022 {r['title']} due {r['due_date']} "
            f"(source: \u201c{r['line']}\u201d)" for r in rescues)
        + "\nAccept tracks "
        + ("it" if len(rescues) == 1 else "them")
        + " with a reminder; dismiss keeps the source as memory only.")
    item.choices = [
        {"id": "accept",
         "label": (f"Track: {first['title']}" if len(rescues) == 1
                   else f"Track {len(rescues)} deadlines")},
        {"id": "manual_entry", "label": "Type in what's owed"},
        {"id": "dismiss", "label": "Nothing to track"},
    ]
    item.consequential = True
    item.priority = "high"
    # The card must outlive its due window, not the 7d hint TTL.
    latest_due = max(date.fromisoformat(r["due_date"]) for r in rescues)
    expiry = datetime.combine(latest_due + timedelta(days=2),
                              datetime.min.time())
    if item.expires_at is None or item.expires_at < expiry:
        item.expires_at = expiry


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _maybe_rescue_corroboration(
    session: AsyncSession, item: ReviewItem,
) -> None:
    """A rescue card may be the second independent source (AR).

    Corroboration auto-track lives in inbox; failure here must never
    lose the rescue card itself.
    """
    if not (item.payload or {}).get("rescue_obligations"):
        return
    try:
        from app.services.inbox import _maybe_corroboration_track

        async with session.begin_nested():
            await _maybe_corroboration_track(session, item)
    except Exception:
        pass


async def _already_tracked(session: AsyncSession, capture: Capture) -> bool:
    """Any live commitment or surfaced obligation card for this capture?

    Commitments link captures via ``data["capture_ids"]`` (a list) — the
    old check read ``data["capture_id"]`` (singular), which commitments
    never store, so re-reading an already-accepted capture spawned a
    "nothing tracked" hint for tracked work (the sim's 23 items). A
    decided obligation card also counts: the owner already saw this
    capture's obligation and chose; do not re-nag as an abstention.
    """
    capture_id = str(capture.id)
    rows = (await session.execute(select(Commitment.data).where(
        Commitment.owner_user_id == capture.user_id,
        Commitment.status.in_(("suggested", "planned", "in_progress", "completed")),
    ))).scalars()
    for data in rows:
        data = data or {}
        linked = data.get("capture_ids") or []
        if capture_id in [str(value) for value in linked] \
                or str(data.get("capture_id") or "") == capture_id:
            return True
    surfaced = (await session.execute(select(ReviewItem.id).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.capture_id == capture.id,
        ReviewItem.kind != ABSTENTION_KIND,
    ).limit(1))).scalars().first()
    return surfaced is not None


def has_date_hint(text: str | None) -> bool:
    """Any date-shaped mention (EN/FR/numeric). Bounds the second pass."""
    return bool(text and _DATEISH.search(text))


async def _model_second_pass(
    session: AsyncSession, capture: Capture, text: str,
) -> dict | None:
    """Ask the model: anything owed in this text that nothing tracked?

    Audit A1: the regex noun list is a school-shaped safety net; rent,
    shift swaps, passport renewals, and French boards fall through it
    silently. This check runs only on zero-proposal captures with a
    date hint that the regex did not recognize — bounded, rare-path.
    The verdict must cite a verbatim quote or it is ignored (grounding
    is format, checked deterministically). Any failure returns None:
    the regex hint remains the fallback, never a new silent failure.
    """
    from app.core.config import settings
    from app.services.model_router import ModelRole, model_router

    if not settings.ABSTENTION_SECOND_PASS_ENABLED:
        return None
    deployments = model_router.deployments_for(ModelRole.EXTRACTION)
    if not deployments:
        return None
    # Calibration: which model population produced this verdict.
    model_name = deployments[0].model
    from app.services.ai import call_llm

    try:
        raw = await call_llm(
            session,
            "You check whether a saved note contains something its owner "
            "owes or must do by a date (any kind of life: work, home, "
            "health, money, school, family, in any language). Reply with "
            'JSON only: {"owed": true|false, "quote": "<verbatim excerpt '
            'or null>"}. owed=true only when the owner personally owes '
            "an action; other people's tasks, questions, and plain "
            "events are owed=false.",
            text[:8000],
            session_context={"owner_user_id": str(capture.user_id),
                             "operation": "abstention_second_pass"},
            max_tokens=256,
            role=ModelRole.EXTRACTION,
        )
        verdict = json.loads(raw.strip().removeprefix("```json").removesuffix("```"))
    except Exception:
        log_gate_outcome("abstention_second_pass", "unavailable",
                         item_kind=ABSTENTION_KIND, via="model",
                         model=model_name,
                         prompt_version="abstention-second-pass-v1",
                         subject_type="capture",
                         subject_id=str(capture.id))
        return None
    if not isinstance(verdict, dict) or verdict.get("owed") is not True:
        log_gate_outcome("abstention_second_pass", "nothing_owed",
                         item_kind=ABSTENTION_KIND, via="model",
                         model=model_name,
                         prompt_version="abstention-second-pass-v1",
                         subject_type="capture",
                         subject_id=str(capture.id))
        return None
    quote = str(verdict.get("quote") or "")
    if not quote or canonical_key(quote) not in canonical_key(text):
        log_gate_outcome("abstention_second_pass", "ungrounded_quote",
                         item_kind=ABSTENTION_KIND, via="model",
                         model=model_name,
                         prompt_version="abstention-second-pass-v1",
                         subject_type="capture",
                         subject_id=str(capture.id))
        return None
    return {"owed": True, "quote": quote}


async def _rescue_card_owner(
    session: AsyncSession, capture: Capture, rescues: list[dict],
    item: ReviewItem | None,
) -> ReviewItem | None:
    """EO one subject one ask for rescue minting.

    A pending/accepted card for this rescue identity already
    owns the ask: account this capture on it and corroborate
    that one card instead of minting a rescue twin (AR
    rescue+source / two-rescue shapes). Returns the owner.
    """
    if len(rescues) != 1 or capture.user_id is None:
        return None
    from app.services.inbox import (
        _maybe_corroboration_track,
        account_duplicate_assertion,
        find_obligation_card_owner,
    )

    card_owner = await find_obligation_card_owner(
        session, owner=capture.user_id,
        title=str(rescues[0].get("title") or ""),
        due=str(rescues[0].get("due_date") or "") or None,
        capture_id=capture.id, exclude_source_id=capture.id)
    if card_owner is None:
        return None
    await account_duplicate_assertion(
        session, card_owner, capture_id=capture.id,
        via="reader_abstention")
    if item is not None and item.status == "pending" \
            and item.id != card_owner.id:
        item.status = "dismissed"
        item.decided_at = _now()
        item.updated_at = _now()
        item.payload = {
            **(item.payload or {}),
            "resolved_by": "duplicate_subject",
            "duplicate_of_review_item_id": str(card_owner.id)}
        session.add(item)
        await session.flush()
    if card_owner.status == "pending":
        try:
            async with session.begin_nested():
                await _maybe_corroboration_track(
                    session, card_owner,
                    extra_capture_id=capture.id,
                    has_extra_assertion=True)
        except Exception:
            pass
    return card_owner


async def _drop_closure_retired_rescues(
    session: AsyncSession, capture: Capture, rescues: list[dict],
) -> list[dict]:
    """FI: a rescue minted from pre-closure evidence is cancelled work.

    The closure announcement may already have been processed (same
    mature scope, proposals before abstention) before this card
    mints; FG retirement had no card to retire then. The closure
    tombstone blocks the mint. Evidence captured after the closure
    is a new cycle and rescues normally.
    """
    if not rescues or capture.user_id is None:
        return rescues
    from app.services.inbox import (
        closure_tombstone_matches,
        closure_tombstones,
    )

    tombstones = await closure_tombstones(session, capture.user_id)
    if not tombstones:
        return rescues
    partition = (
        str(capture.subject_id) if capture.subject_id else None,
        capture.subject_kind or "self")
    return [
        rescue for rescue in rescues
        if not closure_tombstone_matches(
            tombstones, rescue.get("title"), capture.captured_at,
            partition=partition)
    ]


async def maybe_surface_abstention(
    session: AsyncSession,
    capture: Capture,
    *,
    tracked_count: int,
    text: str | None = None,
    second_pass: Callable[[AsyncSession, Capture, str], Awaitable[dict | None]]
    | None = None,
) -> ReviewItem | None:
    """Surface/resolve the abstention hint for one processed capture.

    ``tracked_count`` is obligations+claims the reader produced for this
    capture. Non-zero resolves any hint. Zero plus obligation-like text
    (and nothing else tracked/pending for the capture) creates one.
    Privacy: processable captures with an owner only, same gate as loud
    failure items.
    """
    from app.services.context import capture_processable

    if capture.user_id is None or not capture_processable(capture):
        return None
    # FQ (aged c34): explicit closure language in this capture
    # retires the provisional card/suggested row even when no
    # model closure claim was produced for it.
    from app.services.inbox import (
        retire_closure_announcements_from_capture,
    )

    await retire_closure_announcements_from_capture(session, capture)
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.source_type == ABSTENTION_SOURCE_TYPE,
        ReviewItem.source_id == capture.id,
    ))).scalars().first()
    if tracked_count > 0:
        if item is not None and item.status == "pending":
            item.status = "accepted"
            item.decided_at = _now()
            item.updated_at = _now()
            item.payload = {**(item.payload or {}), "resolved_by": "tracked_work"}
            session.add(item)
            await session.flush()
        return item
    body = text if text is not None else capture.text_content
    hint_source = "regex"
    second_pass_quote: str | None = None
    if not obligation_like(body):
        # Regex is a recall hint, not the gate (audit A1): a dated
        # capture it does not recognize gets one model second pass
        # before silence. No date hint, no call — ordinary notes and
        # undated text never pay for this.
        if not has_date_hint(body):
            return None
        checker = second_pass or _model_second_pass
        verdict = await checker(session, capture, body or "")
        if not verdict:
            return None
        hint_source = "second_pass"
        second_pass_quote = verdict.get("quote")
    if await _already_tracked(session, capture):
        # Self-clear: later processing (or an accept) tracked this capture
        # after the hint was created; the hint must not linger.
        if item is not None and item.status == "pending":
            item.status = "accepted"
            item.decided_at = _now()
            item.updated_at = _now()
            item.payload = {**(item.payload or {}), "resolved_by": "tracked_work"}
            session.add(item)
            await session.flush()
            return item
        return None
    signature = hashlib.sha256((body or "").encode("utf-8")).hexdigest()[:16]
    # Dedupe per text across captures: the same board/email saved twice
    # is one hint, not two. A decided hint for this text also suppresses.
    siblings = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.kind == ABSTENTION_KIND,
        ReviewItem.source_id != capture.id,
    ))).scalars()
    for sibling in siblings:
        if (sibling.payload or {}).get("text_signature") == signature:
            return sibling if sibling.status == "pending" else None
    if item is not None and item.status != "pending":
        if (item.payload or {}).get("text_signature") == signature:
            return item  # user already said nothing to track for this text
        item.status = "pending"
        item.decided_at = None
    if item is None:
        item = ReviewItem(
            user_id=capture.user_id, kind=ABSTENTION_KIND,
            source_type=ABSTENTION_SOURCE_TYPE, source_id=capture.id,
            capture_id=capture.id,
            title="Saved, nothing tracked — check?",
        )
    item.kind = ABSTENTION_KIND
    item.title = "Saved, nothing tracked — check?"
    item.summary = (
        "LifeLog read this but didn't track any obligation from it, and it "
        "looks like it may contain a deadline. The original is safe — type "
        "in what's owed, or dismiss if there's nothing to track."
    )
    item.choices = list(ABSTENTION_CHOICES)
    item.consequential = False
    item.priority = "low"
    item.capture_id = capture.id
    if item.expires_at is None:
        base = item.created_at or _now()
        item.expires_at = base + timedelta(days=ABSTENTION_TTL_DAYS)
    if item.expires_at < _now():  # resurrected hint gets a fresh window
        item.expires_at = _now() + timedelta(days=ABSTENTION_TTL_DAYS)
    rescues = rescue_obligations(
        [line for line in (body or "").splitlines()
         if len(line.strip()) >= 8 and obligation_like(line.strip())],
        anchor=(capture.captured_at.date() if capture.captured_at
                else _now().date()), context=body)
    kept_rescues = await _drop_closure_retired_rescues(
        session, capture, rescues)
    if rescues and not kept_rescues:
        # Every dated line here is closure-retired work; a generic
        # "nothing tracked -- check?" hint would re-ask it.
        return None
    rescues = kept_rescues
    card_owner = await _rescue_card_owner(session, capture, rescues, item)
    if card_owner is not None:
        return card_owner
    _apply_rescue(item, rescues)
    item.payload = {
        **(item.payload or {}),
        "capture_id": str(capture.id),
        "rescue_obligations": rescues,
        "hint_source": hint_source,
        "second_pass_quote": second_pass_quote,
        "text_signature": signature,
        "manual_entry_endpoint": f"/api/v1/captures/{capture.id}/manual-obligations",
        "last_seen_at": _now().isoformat(),
    }
    item.updated_at = _now()
    stamp_gate_outcome(item, log_gate_outcome(
        "abstention_hint", "surfaced", item_kind=ABSTENTION_KIND,
        via=hint_source, subject_type="capture",
        subject_id=str(capture.id)))
    session.add(item)
    await session.flush()
    await _maybe_rescue_corroboration(session, item)
    return item


async def expire_stale_abstentions(
    session: AsyncSession, user_id: uuid.UUID, *, now: datetime | None = None,
) -> int:
    """Auto-dismiss abstention hints older than the TTL; returns count.

    A hint is a question, not an obligation: if a week passes with no
    manual entry, the capture stays saved/searchable and the nag ends.
    Legacy hints without ``expires_at`` age from ``created_at``.
    """
    moment = now or _now()
    items = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user_id,
        ReviewItem.kind == ABSTENTION_KIND,
        ReviewItem.status == "pending",
    ))).scalars()
    expired = 0
    for item in items:
        deadline = item.expires_at or (
            (item.created_at or moment) + timedelta(days=ABSTENTION_TTL_DAYS))
        if deadline <= moment:
            item.status = "dismissed"
            item.decided_at = moment
            item.updated_at = moment
            item.payload = {**(item.payload or {}), "resolved_by": "expired"}
            session.add(item)
            expired += 1
    if expired:
        await session.flush()
    return expired


# Kinds a bulk-dismiss may touch: non-consequential hints only. Real
# obligations (source_obligation, note_actions, ...) are never bulk-eaten.
BULK_DISMISSABLE_KINDS = frozenset({ABSTENTION_KIND, "processing_quality"})


async def bulk_dismiss_hints(
    session: AsyncSession, *, user_id: uuid.UUID,
    kind: str | None = None, item_ids: list[uuid.UUID] | None = None,
    limit: int = 500,
) -> dict:
    """Dismiss pending hints of one dismissable kind (or explicit ids)."""
    statement = select(ReviewItem).where(
        ReviewItem.user_id == user_id, ReviewItem.status == "pending",
    )
    if item_ids is not None:
        statement = statement.where(ReviewItem.id.in_(item_ids))
    else:
        statement = statement.where(
            ReviewItem.kind == (kind or ABSTENTION_KIND)).limit(limit)
    dismissed: list[str] = []
    skipped: list[dict] = []
    for item in (await session.execute(statement)).scalars():
        if item.kind not in BULK_DISMISSABLE_KINDS or (
                (item.payload or {}).get("rescue_obligations")):
            # A coverage-rescue card is a real dated obligation decision,
            # never bulk-eaten with the hints.
            skipped.append({"item_id": str(item.id), "reasons": ["not_bulk_dismissable"]})
            continue
        item.status = "dismissed"
        item.decided_at = _now()
        item.updated_at = _now()
        item.payload = {**(item.payload or {}), "resolved_by": "bulk_dismiss"}
        stamp_gate_outcome(item, log_gate_outcome(
            "abstention_hint", "bulk_dismissed", item_kind=item.kind,
            via=(item.payload or {}).get("hint_source")))
        session.add(item)
        dismissed.append(str(item.id))
    await session.flush()
    return {"dismissed": dismissed, "dismissed_count": len(dismissed),
            "skipped": skipped}


async def resolve_abstention(session: AsyncSession, capture_id: uuid.UUID) -> bool:
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.source_type == ABSTENTION_SOURCE_TYPE,
        ReviewItem.source_id == capture_id,
        ReviewItem.status == "pending",
    ))).scalars().first()
    if item is None:
        return False
    item.status = "accepted"
    item.decided_at = _now()
    item.updated_at = _now()
    session.add(item)
    await session.flush()
    return True


# --- Per-line coverage -------------------------------------------------------
# The abstention guard only fires on zero tracked, so partial omission
# (reader drops/merges one of two board lines) was structurally invisible.
# Deterministic check: every obligation-like transcript line must be
# covered by a distinct proposal; uncovered lines surface as one hint
# naming them, even when sibling obligations landed fine.

COVERAGE_SOURCE_TYPE = "capture_coverage"

# Shared vocabulary (textnorm) — was a divergent hand-rolled copy.
_LINE_STOPWORDS = DATE_STOPWORDS
_LINE_ABBREVIATIONS = ABBREVIATION_EXPANSIONS


def _line_tokens(text: str | None) -> set[str]:
    return {
        _LINE_ABBREVIATIONS.get(token, token)
        for token in text_tokens(text)
        if token not in _LINE_STOPWORDS and not token.isdigit()
    }


def _normalized_line(text: str) -> str:
    return canonical_key(text)


_MONTH_NUMBER = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
    "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_WORD = (
    r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
)
# A line that is only a date ("Jan 14", "Fri Jan 14", "1/14"): no task
# words at all. On a board with dated obligations this is the residue of
# a crossed-out/replaced date whose task words were dropped by vision
# (V07a) — or a section heading. Either way it must not pass silently
# when no proposal uses that date.
_BARE_DATE_LINE = re.compile(
    rf"^(?:(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day)?\.?,?\s+)?"
    rf"(?:{_MONTH_WORD}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?"
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_WORD}(?:,?\s+\d{{4}})?"
    rf"|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?"
    rf"|\d{{4}}-\d{{2}}-\d{{2}})$",
    re.IGNORECASE,
)
_WEEKDAY_ONLY_LINE = re.compile(
    r"^(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day)?\.?$",
    re.IGNORECASE,
)


def _date_keys(text: str | None) -> set[tuple]:
    """(month, day) / (numeric m, d) keys for every date mention in text."""
    keys: set[tuple] = set()
    body = text or ""
    for match in re.finditer(
            rf"\b{_MONTH_WORD}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", body, re.I):
        keys.add(("md", _MONTH_NUMBER[match.group(1).casefold()],
                  int(match.group(2))))
    for match in re.finditer(
            rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MONTH_WORD}\b", body, re.I):
        keys.add(("md", _MONTH_NUMBER[match.group(2).casefold()],
                  int(match.group(1))))
    for match in re.finditer(r"\b(\d{1,2})/(\d{1,2})(?:/\d{2,4})?\b", body):
        keys.add(("md", int(match.group(1)), int(match.group(2))))
    for match in re.finditer(r"\b\d{4}-(\d{2})-(\d{2})\b", body):
        keys.add(("md", int(match.group(1)), int(match.group(2))))
    return keys


def orphan_date_lines(text: str | None, proposals: list[dict]) -> list[str]:
    """Bare date lines no proposal's due date or quote accounts for.

    Only in obligation context (the text also carries a dated obligation
    line): a lone date in a note is not a nag. A bare date a proposal
    actually uses ("Jan 14" heading over the lab report due Jan 14) is
    covered; an unused one is exactly the V07a crossed-out residue.
    """
    if not text:
        return []
    raw_lines = [
        line.strip(" \t\u2022*-\u2013\u2014").rstrip(".:") for line in text.splitlines()
    ]
    if not any(obligation_like(line) for line in raw_lines if line):
        return []
    used: set[tuple] = set()
    used_weekdays: set[str] = set()
    for proposal in proposals:
        for field in ("due_expression", "quote"):
            value = str(proposal.get(field) or "")
            used |= _date_keys(value)
            used_weekdays |= {
                match.group(1).casefold()[:3]
                for match in re.finditer(
                    r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day)?\b", value, re.I)
            }
    orphans: list[str] = []
    for line in raw_lines:
        if not line or line in orphans:
            continue
        if _BARE_DATE_LINE.match(line):
            if not (_date_keys(line) & used):
                orphans.append(line)
        elif _WEEKDAY_ONLY_LINE.match(line) \
                and line.casefold()[:3] not in used_weekdays:
            orphans.append(line)
    return orphans


def uncovered_obligation_lines(
    text: str | None, proposals: list[dict],
) -> list[str]:
    """Obligation-like lines no proposal covers (one proposal, one line).

    Plus orphan bare-date lines (see ``orphan_date_lines``): a dated
    residue with no task words is still a coverage signal.
    """
    if not text:
        return []
    orphans = orphan_date_lines(text, proposals)
    lines = [
        line.strip(" \t\u2022*-\u2013\u2014") for line in text.splitlines()
        if len(line.strip()) >= 8 and obligation_like(line.strip())
    ]
    if not lines:
        return orphans
    scored: list[tuple[float, int, int]] = []
    for line_index, line in enumerate(lines):
        line_tokens = _line_tokens(line)
        for proposal_index, proposal in enumerate(proposals):
            quote = str(proposal.get("quote") or "")
            title_tokens = _line_tokens(str(proposal.get("title") or ""))
            # Title must share content with the line: a hallucinated title
            # on a verbatim quote, or a borrowed due date alone, does not
            # cover the real obligation line.
            overlap = len(title_tokens & line_tokens)
            if not overlap:
                continue
            score = 2.0 * overlap / max(len(title_tokens), 1)
            if _normalized_line(line) and _normalized_line(line) in _normalized_line(quote):
                score += 3.0
            due = str(proposal.get("due_expression") or "").casefold()
            if due and due in line.casefold():
                score += 1.0
            if score >= 1.0:
                scored.append((score, line_index, proposal_index))
    covered_lines: set[int] = set()
    used_proposals: set[int] = set()
    for _score, line_index, proposal_index in sorted(scored, reverse=True):
        if line_index in covered_lines or proposal_index in used_proposals:
            continue
        covered_lines.add(line_index)
        used_proposals.add(proposal_index)
    uncovered = [
        line for index, line in enumerate(lines) if index not in covered_lines
    ]
    return uncovered + [line for line in orphans if line not in uncovered]


async def surface_coverage_hint(
    session: AsyncSession,
    capture: Capture,
    *,
    text: str | None,
    proposals: list[dict],
) -> ReviewItem | None:
    """One hint naming dated lines with no obligation; resolves when covered."""
    from app.services.context import capture_processable

    if capture.user_id is None or not capture_processable(capture) or not text:
        return None
    from app.services.inbox import (
        retire_closure_announcements_from_capture,
    )

    await retire_closure_announcements_from_capture(session, capture)
    # Already-surfaced/tracked work for this capture covers its lines too,
    # so a re-read or rephoto does not re-nag for accepted obligations.
    known = list(proposals)
    proposal_titles = {
        _normalized_line(str(proposal.get("title") or "")) for proposal in proposals
    }
    surfaced = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.capture_id == capture.id,
        ReviewItem.kind == "source_obligation",
    ))).scalars()
    for row in surfaced:
        title = re.sub(
            r"^(?:Track this obligation\?|Check the photo before tracking:)\s*",
            "", row.title or "",
        )
        if _normalized_line(title) in proposal_titles:
            continue  # same obligation as a this-run proposal, not a second cover
        known.append({"title": title, "quote": (row.summary or "").splitlines()[0]
                      if row.summary else ""})
    commitments = (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == capture.user_id,
        Commitment.status.in_(("suggested", "planned", "in_progress", "completed")),
    ))).scalars()
    for record in commitments:
        data = record.data or {}
        linked = [str(value) for value in data.get("capture_ids") or []]
        if (str(capture.id) in linked
                or str(data.get("capture_id") or "") == str(capture.id)) \
                and _normalized_line(record.title) not in proposal_titles:
            known.append({"title": record.title, "quote": record.title})
    uncovered = uncovered_obligation_lines(text, known)
    item = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == capture.user_id,
        ReviewItem.source_type == COVERAGE_SOURCE_TYPE,
        ReviewItem.source_id == capture.id,
    ))).scalars().first()
    if not uncovered:
        if item is not None and item.status == "pending":
            item.status = "accepted"
            item.decided_at = _now()
            item.updated_at = _now()
            item.payload = {**(item.payload or {}), "resolved_by": "covered",
                            "uncovered_lines": []}
            session.add(item)
            await session.flush()
        return None
    signature = hashlib.sha256(
        "\n".join(sorted(uncovered)).encode("utf-8")).hexdigest()[:16]
    if item is not None and item.status != "pending" \
            and (item.payload or {}).get("coverage_signature") == signature:
        return item  # owner already decided on exactly these lines
    if item is None:
        item = ReviewItem(
            user_id=capture.user_id, kind=ABSTENTION_KIND,
            source_type=COVERAGE_SOURCE_TYPE, source_id=capture.id,
            capture_id=capture.id, title="Some lines may not be tracked — check?",
        )
    item.kind = ABSTENTION_KIND
    item.title = "Some lines may not be tracked — check?"
    item.summary = (
        "These lines look like obligations but nothing was tracked for them:\n"
        + "\n".join(f"• {line}" for line in uncovered)
        + "\nType in what's owed, or dismiss if there's nothing to track."
    )
    item.choices = list(ABSTENTION_CHOICES)
    item.consequential = False
    item.priority = "low"
    item.capture_id = capture.id
    item.status = "pending"
    item.decided_at = None
    if item.expires_at is None or item.expires_at < _now():
        item.expires_at = _now() + timedelta(days=ABSTENTION_TTL_DAYS)
    rescues = rescue_obligations(
        uncovered,
        anchor=(capture.captured_at.date() if capture.captured_at
                else _now().date()), context=text)
    kept_rescues = await _drop_closure_retired_rescues(
        session, capture, rescues)
    if rescues and not kept_rescues:
        return None  # uncovered lines are closure-retired work (FI)
    rescues = kept_rescues
    card_owner = await _rescue_card_owner(session, capture, rescues, item)
    if card_owner is not None:
        return card_owner
    _apply_rescue(item, rescues)
    item.payload = {
        **(item.payload or {}),
        "capture_id": str(capture.id),
        "rescue_obligations": rescues,
        "uncovered_lines": uncovered,
        "coverage_signature": signature,
        "manual_entry_endpoint": f"/api/v1/captures/{capture.id}/manual-obligations",
        "last_seen_at": _now().isoformat(),
    }
    item.updated_at = _now()
    session.add(item)
    await session.flush()
    await _maybe_rescue_corroboration(session, item)
    return item


async def capture_ids_for_scope(session: AsyncSession, scope: object) -> list[uuid.UUID]:
    """Captures behind a scope, including photo evidence_document refs.

    Board-photo scopes reference only evidence documents (no capture ref,
    no text_content), which is why the abstention guard never fired for
    the homework-photo loop.
    """
    from app.models.evidence import EvidenceDocument

    capture_ids: list[uuid.UUID] = []
    for ref in getattr(scope, "source_refs", None) or []:
        try:
            ref_id = uuid.UUID(str(ref.get("id")))
        except (TypeError, ValueError, AttributeError):
            continue
        if ref.get("type") == "capture":
            capture_ids.append(ref_id)
        elif ref.get("type") == "evidence_document":
            document = await session.get(EvidenceDocument, ref_id)
            if document is not None and document.capture_id is not None:
                capture_ids.append(document.capture_id)
    return list(dict.fromkeys(capture_ids))


async def surface_abstention_for_scope(
    session: AsyncSession,
    scope: object,
    *,
    tracked_by_capture: dict[uuid.UUID, int],
    text_by_capture: dict[uuid.UUID, str | None],
    proposals_by_capture: dict[uuid.UUID, list[dict]] | None = None,
) -> list[ReviewItem]:
    """Abstention + per-line coverage for every capture behind a scope."""
    # FQ: retire closure announcements from every capture in the
    # scope before any rescue mints, so same-scope order (obligation
    # clip listed before the cancellation clip) cannot mint a card
    # for work the scope itself announces cancelled.
    from app.services.inbox import (
        retire_closure_announcements_from_capture,
    )

    for capture_id in await capture_ids_for_scope(session, scope):
        capture = await session.get(Capture, capture_id)
        if capture is not None and capture.user_id == getattr(
                scope, "owner_user_id", None):
            await retire_closure_announcements_from_capture(
                session, capture)
    items: list[ReviewItem] = []
    for capture_id in await capture_ids_for_scope(session, scope):
        capture = await session.get(Capture, capture_id)
        if capture is None or capture.user_id != getattr(scope, "owner_user_id", None):
            continue
        text = text_by_capture.get(capture_id)
        item = await maybe_surface_abstention(
            session, capture,
            tracked_count=tracked_by_capture.get(capture_id, 0), text=text,
        )
        if item is not None and item.status == "pending":
            # Zero-tracked abstention already names the problem; a second
            # coverage hint for the same lines would be duplicate nagging.
            items.append(item)
            continue
        coverage = await surface_coverage_hint(
            session, capture, text=text or capture.text_content,
            proposals=(proposals_by_capture or {}).get(capture_id, []),
        )
        if coverage is not None and coverage.status == "pending":
            items.append(coverage)
    return items
