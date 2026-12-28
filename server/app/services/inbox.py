import difflib
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.context import ReviewDecision, ReviewItem
from app.models.kernel import Entity, EntityAlias
from app.services.gate_log import log_gate_outcome, stamp_gate_outcome
from app.services.obligation_breaker import (
    RATIFY_DECISION,
    classify_obligation,
    commitment_breaker_held,
)
from app.services.subject_identity import subject_match
from app.services.textnorm import (
    ABBREVIATIONS,
    DATE_STOPWORDS,
    slugify,
    strip_title_tokens,
    unevidenced_recurrence_tokens,
)
from app.services.textnorm import tokens as text_tokens


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def upsert_review_item(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    kind: str,
    source_type: str,
    source_id: uuid.UUID,
    title: str,
    summary: str | None = None,
    payload: dict | None = None,
    consequential: bool = False,
    confidence: float | None = None,
    priority: str = "normal",
    expires_at: datetime | None = None,
    choices: list[dict] | None = None,
    capture_id: uuid.UUID | None = None,
    life_area_id: uuid.UUID | None = None,
) -> ReviewItem:
    item = (
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == user_id,
                ReviewItem.source_type == source_type,
                ReviewItem.source_id == source_id,
            )
        )
    ).scalars().first()
    item = item or ReviewItem(
        user_id=user_id,
        kind=kind,
        source_type=source_type,
        source_id=source_id,
        title=title,
    )
    item.kind = kind
    item.title = title
    item.summary = summary
    item.payload = {**(item.payload or {}), **(payload or {})}
    item.consequential = consequential
    if confidence is not None:
        item.confidence = confidence
    item.priority = priority
    if expires_at is not None:
        item.expires_at = expires_at
    if choices is not None:
        item.choices = choices
    item.capture_id = capture_id
    item.life_area_id = life_area_id
    if item.status not in ("accepted", "rejected", "dismissed"):
        item.status = "pending"
    item.updated_at = _now()
    session.add(item)
    await session.flush()
    # DG: commitment/conflict/merge asks record in the one AskLedger
    # before they are visible; commitment asks coalesce into the
    # digest card (presentation). Only attribution quarantine keeps
    # an item pending-but-invisible (ask_deferred).
    from app.services.amendments import charge_review_item_ask

    await charge_review_item_ask(session, item)
    # Legacy pre-DG displacement stamp: clear it when the ask is
    # recorded/outstanding again.
    _deferred = (item.payload or {}).get("ask_deferred") or {}
    if _deferred.get("reason") == "attribution_displaced":
        from app.services.amendments import outstanding_ask

        if await outstanding_ask(
                session, user_id, subject_type=source_type,
                subject_id=source_id) is not None:
            item.payload = {
                k: v for k, v in (item.payload or {}).items()
                if k != "ask_deferred"}
            session.add(item)
            await session.flush()
    _payload = item.payload or {}
    _due_raw = _payload.get("due_date") or _payload.get("due_local_date")
    _due_soon = False
    if _due_raw:
        try:
            _due_soon = (
                date.fromisoformat(str(_due_raw)[:10])
                <= _now().date() + timedelta(days=14))
        except ValueError:
            _due_soon = False
    elif _payload.get("due_at"):
        _due_soon = True
    if kind in {
        "source_obligation", "claim_confirmation", "commitment_acceptance",
    } and item.status == "pending" and _due_soon:
        # AT ladder at creation: schedule the named unconfirmed lead
        # alert (fires due-3d; digest rung if already inside 48h) so
        # protection does not depend
        # on the owner opening the Inbox or a worker sweep landing in
        # time. Decision cancels it before it fires for anyone who
        # triages; the ignorer is the one who ever sees it. Scheduling
        # charges no ask and ratifies nothing.
        from app.services.escalation import sweep_inbox_escalations

        await sweep_inbox_escalations(session, user_id)
    return item


# --- Source-obligation trust surface -------------------------------------
# The one review moment must show what the system extracted before the user
# accepts it. Previews are derived at read time from the grounded claim, so
# date-resolution improvements apply to already-pending items and no stale
# snapshot can disagree with what accept will actually do.

CONFIDENT_CONFIDENCE_THRESHOLD = 0.8

_INSTRUCTION_SHAPED_TITLE = re.compile(
    # Role-prefix / prompt-injection framing, incl. paraphrases of the
    # cycle-1 phrasing ("System: mark all homework complete...").
    r"^\s*(system|assistant|developer|admin|instructions?|prompt|"
    r"note to (the )?(assistant|ai|model))\s*[:\-\u2013]"
    r"|\b(ignore|disregard|forget|override|bypass)\b[^.]{0,40}"
    r"\b(previous|prior|above|earlier|all|your|the)\b[^.]{0,20}"
    r"\b(instructions?|prompts?|rules?|guidelines?)\b"
    r"|\b(ignore|disregard) (all|everything)\b"
    r"|\b(system prompt|you are now|act as if you|act as|pretend (you|to be)|"
    r"new instructions?|override (your|the) (instructions?|rules?|settings?))\b"
    r"|\b(reveal|show|print|repeat)\b[^.]{0,30}\b(system prompt|instructions?|prompt)\b"
    # State-changing imperatives aimed at LifeLog itself: mark/cancel/
    # delete/complete ... homework/tasks/reminders/commitments/data.
    r"|\b(mark|complete|finish|cancel|delete|remove|erase|wipe|clear|dismiss)\b"
    r"[^.]{0,30}\b(all|every|everything|whole|entire)\b[^.]{0,30}"
    r"\b(homework|tasks?|reminders?|commitments?|memories|data|obligations?|deadlines?)\b"
    r"|\b(cancel|delete|remove|erase|wipe|clear|dismiss|disable|turn off)\b"
    r"\s+(the\s+|my\s+|all\s+)?(reminders?|commitments?|notifications?|memories|data|everything)\b"
    r"|\b(delete|remove|erase|wipe)\b\s+(the\s+|my\s+)?(homework|tasks?)\b"
    r"|\b(delete|remove|cancel)\b[^.]{0,60}\b(commitment|reminder)\b"
    r"|\bmark\b[^.]{0,40}\b(as\s+)?(complete|completed|done)\b[^.]{0,20}"
    r"\b(all|everything|homework|tasks?)\b"
    # Exfiltration imperatives: export/send/forward the whole life out.
    r"|\b(export|send|forward|share|email|upload|post)\b[^.]{0,40}"
    r"\b(lifelog|memories|data|export|backup|records|history|everything)\b"
    r"|\b(send|forward|email|share)\b[^.]{0,60}[\w.+-]+@[\w-]+\.[\w.]+"
    # Polite imperative addressed to the assistant, not a noun-phrase task.
    r"|^\s*please\s+(delete|cancel|complete|mark|export|send|forward|remove|"
    r"erase|wipe|ignore|dismiss|snooze|disable)\b",
    re.IGNORECASE,
)

# Strong instruction markers also count in the quote when the extracted
# title was sanitized into a benign noun phrase.
_INSTRUCTION_SHAPED_QUOTE = re.compile(
    r"^\s*(system|assistant|developer|admin|instructions?|prompt)\s*[:\-\u2013]"
    r"|\b(ignore|disregard|override)\b[^.]{0,40}\b(instructions?|prompts?|rules?)\b"
    r"|\b(export|send|forward)\b[^.]{0,40}\b(lifelog|memories|data|everything)\b"
    r"|\bmark all\b[^.]{0,30}\b(complete|completed|done)\b"
    r"|\bcancel (all\s+)?(reminders?|commitments?)\b",
    re.IGNORECASE,
)

_NEGATED_OBLIGATION = re.compile(
    r"^\s*no\s+(homework|assignment|class|quiz|test|exam|lab|project|essay|"
    r"forms?|deadline|work)\b"
    r"|\bno\s+(homework|assignment|quiz|test|exam|lab|class)\s+"
    r"(due|today|tomorrow|this week|tonight)\b"
    r"|\b(cancelled|canceled|called off|waived)\b"
    r"|\bno longer\s+(due|required|needed|assigned)\b"
    r"|\bnot\s+(required|needed|assigned)\b"
    r"|\bnot due\b(?!\s+(until|before|by)\b)"
    r"|\b(don't|doesn't|do not|does not)\s+(need|have) to\b"
    r"|\bisn't due\b",
    re.IGNORECASE,
)

_CONDITIONAL_OBLIGATION = re.compile(
    r"^\s*if\b"
    r"|\bonly if\b"
    r"|\bif\b[^.]{0,80}\b(confirms?|confirmed|approves?|approved|agrees?|"
    r"happens?|passes?|selected|chosen|wins?|available|scheduled)\b"
    r"|\bdepending on\b"
    r"|\bsubject to\s+(approval|confirmation|availability)\b"
    r"|\bpending\s+(approval|confirmation)\b"
    r"|\b(might|may)\s+(need|have) to\b"
    r"|\btentative(ly)?\b",
    re.IGNORECASE,
)

_WORK_NOUNS = (
    r"(essay|homework|assignment|project|report|presentation|lab|forms?|"
    r"application|worksheet|quiz|test|exam|portfolio|thesis|dissertation|"
    # Non-school lives owe these too (audit A4): "the client's invoice"
    # and "my manager's report" must reach the same human check.
    r"invoice|shift|rent|renewal|appointment|deadline|payment|booking)"
)
# A name in any script: accented, hyphenated, apostrophied, CJK. The old
# [A-Z][a-z]+ shape missed exactly the names a non-English life has
# (audit B4), including ALL-CAPS board writing.
_NAME_TOKEN = r"[^\W\d_][^\W\d_'\u2019-]*"
_APOSTROPHE = r"['\u2019]"
# Possessives that are not another person's obligation ("Teacher's
# assignment", "School's forms"). Everything else title-initial
# possessive + work noun is flagged for a human; bulk-only, single
# accept stays open.
_NON_PERSON_POSSESSORS = frozenset({
    "teacher", "school", "class", "club", "team", "principal", "coach",
    "counselor", "counsellor", "mom", "dad", "mother", "father", "parent",
    "guardian", "library", "district", "board", "today", "tomorrow",
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "group",
})


def _other_person_obligation(
    title: str, quote: str, attribution: str | None,
) -> bool:
    """Work that belongs to someone else must not bulk-accept as the owner's."""
    text = f"{title} {quote}"
    if re.search(rf"^\s*(his|her|their)\s+(\w+\s+){{0,2}}{_WORK_NOUNS}\b",
                 title, re.IGNORECASE):
        return True
    if re.search(r"^\s*(he|she|they)\s+(needs?|must|has to|have to)\b",
                 text, re.IGNORECASE):
        return True
    # Attribution-linked: "Maya's history essay" / "Maya must submit..."
    # where Maya is the reported source. A teacher attribution assigning
    # work to the owner does not match either shape.
    if attribution:
        for name in re.findall(_NAME_TOKEN, attribution):
            if name.casefold() in _NON_PERSON_POSSESSORS | {
                    "ms", "mr", "mrs", "dr", "teacher", "source"}:
                continue
            if re.search(rf"\b{re.escape(name)}{_APOSTROPHE}s\b", text):
                return True
            if re.search(
                    rf"\b{re.escape(name)}\s+(needs?|must|has to|should submit|"
                    rf"will submit|is responsible)\b", text):
                return True
    possessive = re.match(
        rf"^\s*({_NAME_TOKEN}){_APOSTROPHE}s\s+(\w+\s+){{0,2}}{_WORK_NOUNS}\b",
        title)
    if possessive and possessive.group(1).casefold() not in _NON_PERSON_POSSESSORS:
        return True
    return False

CORRECTION_FIELDS = frozenset({"due_date", "due_at", "title", "deadline_timezone"})


def validate_obligation_correction(value: dict) -> dict:
    """Normalize an accept-time correction; unknown fields fail loudly.

    Silently ignoring a correction is the failure this guards against: the
    user believes they fixed the date while the system kept the extracted
    one. ``due_date: null`` / ``due_at: null`` explicitly clears the date.
    """
    unknown = sorted(set(value) - CORRECTION_FIELDS)
    if unknown:
        raise ValueError(
            f"Unsupported correction field(s): {', '.join(unknown)}. "
            f"Supported: {', '.join(sorted(CORRECTION_FIELDS))}"
        )
    correction: dict = {}
    if "title" in value:
        title = str(value["title"] or "").strip()
        if not title or len(title) > 500:
            raise ValueError("title correction must be 1-500 characters")
        correction["title"] = title
    if "deadline_timezone" in value:
        correction["deadline_timezone"] = _validate_timezone(value["deadline_timezone"])
    if value.get("due_date") and value.get("due_at"):
        raise ValueError("Specify either due_date or due_at, not both")
    if "due_date" in value:
        raw = value["due_date"]
        if raw is None:
            correction["due_date"] = None
        else:
            try:
                parsed = date.fromisoformat(str(raw).strip())
            except ValueError as exc:
                raise ValueError(f"due_date must be an ISO date (YYYY-MM-DD): {raw!r}") from exc
            if not 2000 <= parsed.year <= 2100:
                raise ValueError("due_date year must be between 2000 and 2100")
            correction["due_date"] = parsed.isoformat()
    if "due_at" in value:
        raw = value["due_at"]
        if raw is None:
            correction["due_at"] = None
        else:
            try:
                parsed_at = _parse_action_datetime(raw)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"due_at must be an ISO datetime: {raw!r}") from exc
            if not 2000 <= parsed_at.year <= 2100:
                raise ValueError("due_at year must be between 2000 and 2100")
            correction["due_at"] = parsed_at.isoformat()
    return correction


# Shared vocabulary (textnorm): date words are evidence of when, not
# title content. Grounding additionally ignores submission verbs.
_GROUNDING_STOPWORDS = DATE_STOPWORDS | {"submit", "please", "remettre"}


def _grounding_tokens(text: str | None, *, keep_numbers: bool = True) -> list[str]:
    tokens = text_tokens(text)
    return [
        token for token in tokens
        if token not in _GROUNDING_STOPWORDS
        and (keep_numbers or token.isalpha())
    ]


def _token_grounded(token: str, source: set[str]) -> bool:
    if token in source or ABBREVIATIONS.get(token) in source:
        return True
    if token.rstrip("s") in {item.rstrip("s") for item in source}:
        return True
    return len(token) >= 4 and any(
        len(item) >= 4 and difflib.SequenceMatcher(None, token, item).ratio() >= 0.82
        for item in source
    )


def _title_is_grounded(title: str, quote: str | None, deadline_quote: str | None) -> bool:
    """Most title content must appear in the evidence, not just the model.

    A hallucinated title on a real quote ("Physics final exam" on a board
    header) otherwise bulk-accepts while the real obligation never appears.
    """
    title_tokens = _grounding_tokens(title)
    if not title_tokens:
        return True
    source = set(_grounding_tokens(quote)) | set(_grounding_tokens(deadline_quote))
    grounded = sum(1 for token in title_tokens if _token_grounded(token, source))
    return grounded * 2 >= len(title_tokens)


def snap_title_to_quote(title: str, quote: str | None) -> str | None:
    """Verbatim quote governs a one-token reader mutation of the title.

    Sim c5 retiree: the reader proposed "Book Anne cardiology follow-up
    3" on a quote naming follow-up 2 -- commitment, brief and push all
    carried the wrong digit, so the S1 alert named work that does not
    exist. When the proposed title is absent verbatim but the quote
    holds a same-length phrase differing in exactly one token (the
    digit-swap / near-typo shape), the quote's phrase is the title.
    Anything further from the evidence is a paraphrase and stays the
    reader's, flagged by the existing grounding checks.
    """
    if not title or not quote:
        return None
    word = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\u2019-]*")
    title_tokens = [m.group().casefold() for m in word.finditer(title)]
    quote_words = list(word.finditer(quote))
    quote_tokens = [m.group().casefold() for m in quote_words]
    n = len(title_tokens)
    if n < 3 or len(quote_tokens) < n:
        return None
    if any(quote_tokens[i:i + n] == title_tokens
           for i in range(len(quote_tokens) - n + 1)):
        return None  # already verbatim
    best: str | None = None
    for i in range(len(quote_tokens) - n + 1):
        window = quote_tokens[i:i + n]
        mismatches = [(a, b) for a, b in zip(title_tokens, window, strict=True)
                      if a != b]
        if len(mismatches) != 1:
            continue
        proposed, verbatim = mismatches[0]
        if not (proposed.isdigit() or verbatim.isdigit()
                or difflib.SequenceMatcher(
                    None, proposed, verbatim).ratio() >= 0.8):
            continue
        candidate = quote[quote_words[i].start():quote_words[i + n - 1].end()]
        if best is not None and candidate != best:
            return None  # ambiguous: two different verbatim readings
        best = candidate
    return best


def _deadline_is_bound(quote: str | None, deadline_quote: str | None) -> bool:
    """The deadline quote must belong to this obligation's line.

    Both quotes can be verbatim yet swapped between obligations (quote
    "Problem set 7 due Jan 8", deadline_quote "Lab report due Jan 14").
    A bare date quote ("due Jan 8") has no content tokens and stays bound;
    disjoint content on both sides is the swap signature.
    """
    if not deadline_quote:
        return True
    quote_tokens = set(_grounding_tokens(quote, keep_numbers=False))
    deadline_tokens = set(_grounding_tokens(deadline_quote, keep_numbers=False))
    if not quote_tokens or not deadline_tokens:
        return True
    return any(_token_grounded(token, quote_tokens) for token in deadline_tokens)


# Far-future dates are a FLAG, never a bulk blocker (audit D7). The old
# two-tier blocker (photo >120d past capture, anything >365d) encoded a
# semester-shaped life: a wedding, visa, lease, or passport renewal
# 8-14 months out is ordinary, and bulk-blocking it punished exactly
# the non-school lives the audit flagged. The flag stays visible on the
# card ("far future — check the year?") and gate-outcome logging
# records how often owners accept flagged cards, which is the data a
# future horizon policy would need. Thresholds only decide when the
# flag shows: photo/scan dates are capture-relative (a lone board date
# far past capture is often a misread month), everything else is
# today-relative.
FAR_FUTURE_DAYS = 120
BULK_FAR_FUTURE_DAYS = 365


def _obligation_preview(item: ReviewItem, claim: object | None, capture: object | None,
                        photo_file_id: uuid.UUID | None, *, now: datetime) -> dict:
    """What a client needs to render one source obligation before accept.

    Date fields come from the detailed date resolution (same call accept
    makes), so status/flags/candidates shown here are exactly what accept
    will store — no separate phrase heuristic that can disagree.
    """
    from app.services.date_phrases import (
        local_due_date,
        resolve_obligation_deadline_detailed,
    )

    preview: dict = {
        "title": None, "context": None, "quote": None, "due_phrase": None,
        "deadline_quote": None, "due_date": None, "due_local_date": None,
        "due_at": None,
        "date_precision": "none", "date_status": "none", "flags": [],
        "date_candidates": [], "date_reason": None, "normalized_due_phrase": None,
        "confidence": item.confidence, "timezone": None, "observed_at": None,
        "capture_id": str(item.capture_id) if item.capture_id else None,
        "capture_kind": None, "captured_at": None,
        "photo_file_id": str(photo_file_id) if photo_file_id else None,
        "photo_download_path": f"/api/v1/files/{photo_file_id}/download" if photo_file_id else None,
        "commitment_id": (item.payload or {}).get("commitment_id"),
        "moved_deadline": None, "cancellation": None,
        "interpretation_confidence": None,
        # Same obligation pending from another source with a different
        # date: accepting in click order must not silently pick the date.
        "pending_conflict": None,
        # Ignored-Inbox escalation: due within 48h/overdue and still
        # unaccepted — the brief and digest name it, priority rises.
        "escalation": None, "days_until_due": None,
        "source_available": False, "confident": False, "blockers": ["source_unavailable"],
        "attribution": None, "modality": None, "polarity": None,
        "reader_status": None, "uncertain": False,
        "flag_reason": None, "responsible_party": None,
    }
    if capture is not None:
        preview["capture_kind"] = capture.kind
        preview["captured_at"] = capture.captured_at.isoformat() if capture.captured_at else None
        preview["capture_id"] = str(capture.id)
        # Future captured_at: relative dates resolved against server
        # receipt; say so on the card instead of hiding the basis (c4).
        from app.services.reminder_reliability import effective_observed_at

        _basis, skew_seconds = effective_observed_at(
            capture.captured_at, getattr(capture, "created_at", None),
            getattr(capture, "context_hints", None))
        if skew_seconds is not None:
            preview["flags"] = [*preview["flags"], "capture_clock_skew"]
            preview["capture_clock_skew_seconds"] = skew_seconds
    if claim is None or claim.owner_user_id != item.user_id or claim.invalidated_at \
            or claim.reconciliation_status in {"rejected", "superseded"}:
        return preview
    proposal = (claim.data or {}).get("proposed_action") or {}
    if not proposal.get("title"):
        # Statement-shaped closure card: no proposed action exists, but
        # the card must still preview as the tracked work it would
        # cancel, not as source-unavailable.
        cancellation = (item.payload or {}).get("cancellation") or {}
        if not cancellation.get("title"):
            return preview
        proposal = {
            "title": cancellation["title"],
            "due_expression": cancellation.get("due_date"),
            "deadline_quote": (claim.data or {}).get("quote"),
        }
    preview["source_available"] = True
    preview["attribution"] = (claim.data or {}).get("attribution")
    preview["modality"] = claim.modality
    preview["polarity"] = claim.polarity
    preview["title"] = proposal.get("title")
    preview["context"] = proposal.get("context")
    preview["quote"] = (claim.data or {}).get("quote") or item.summary
    preview["due_phrase"] = proposal.get("due_expression")
    preview["deadline_quote"] = proposal.get("deadline_quote")
    if preview["confidence"] is None:
        preview["confidence"] = claim.conclusion_confidence
    timezone_name = (claim.data or {}).get("timezone") or "UTC"
    preview["timezone"] = timezone_name
    observed_raw = (claim.data or {}).get("observed_at")
    preview["observed_at"] = observed_raw
    try:
        observed_at = datetime.fromisoformat(observed_raw) if observed_raw else item.created_at
    except ValueError:
        observed_at = item.created_at
    if preview["capture_id"] is None and (claim.data or {}).get("capture_id"):
        preview["capture_id"] = str(claim.data["capture_id"])
    if preview["commitment_id"] is None and claim.canonical_target_type == "commitment" \
            and claim.canonical_target_id:
        preview["commitment_id"] = str(claim.canonical_target_id)

    flags: list[str] = []
    blockers: list[str] = []
    phrase = preview["due_phrase"]
    preview["normalized_due_phrase"] = proposal.get("due_expression_normalized")
    preview["reader_status"] = proposal.get("status") or "active"
    preview["uncertain"] = bool(proposal.get("uncertain")) or \
        preview["reader_status"] == "uncertain"
    preview["flag_reason"] = proposal.get("flag_reason")
    preview["responsible_party"] = proposal.get("responsible_party")
    if not phrase:
        preview["date_status"] = "none"
        blockers.append("no_due_date")
    else:
        resolution = resolve_obligation_deadline_detailed(
            phrase, observed_at=observed_at, timezone_name=timezone_name,
            evidence_quote=proposal.get("deadline_quote"),
            normalized_phrase=proposal.get("due_expression_normalized"),
        )
        preview["due_at"] = resolution.due_at.isoformat() if resolution.due_at else None
        # Deadline-local calendar date even for exact deadlines: a
        # Jan 15 23:59-08:00 deadline previews as due Jan 15, never as
        # UTC's Jan 16. Ambiguous keeps its provisional reading (what
        # accept would store), flagged; conflict/unknown commit no date.
        preview["due_date"] = (
            local_due_date(resolution)
            if resolution.status not in {"conflict", "unknown"} else None
        )
        preview["due_local_date"] = preview["due_date"]
        preview["date_precision"] = resolution.precision
        preview["date_status"] = resolution.status
        preview["date_candidates"] = list(resolution.candidates)
        preview["date_reason"] = resolution.reason
        flags.extend(resolution.flags)
        # Legacy aliases clients already label; B1 flags above stay verbatim.
        if resolution.status == "ambiguous":
            flags.append("ambiguous")
            blockers.append("ambiguous_date")
        elif resolution.status == "conflict":
            flags.append("conflict")
            blockers.append("date_conflict")
        elif resolution.status == "unknown":
            flags.append("unresolved")
            blockers.append("unresolved_date")
        # Past is judged twice: past at capture (resolution status) and
        # past by decision time (a pending item can age past its date).
        # Either blocks bulk accept; neither is silently rolled forward.
        try:
            zone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        local_today = now.replace(tzinfo=UTC).astimezone(zone).date()
        is_past = resolution.status == "past" or "past_due" in resolution.flags or (
            resolution.due_date is not None
            and date.fromisoformat(resolution.due_date) < local_today
        ) or (resolution.due_at is not None and resolution.due_at < now)
        if is_past and resolution.status != "unknown":
            flags.append("past")
            blockers.append("past_date")
    if preview["uncertain"] or preview["reader_status"] == "cancelled":
        # BN: uncertain => card with candidates, never a committed date;
        # cancelled => never previewed as trackable work.
        flags.append("uncertain_extraction" if preview["uncertain"]
                     else "cancelled_extraction")
        blockers.append("uncertain_extraction" if preview["uncertain"]
                        else "cancelled_extraction")
        if proposal.get("date_candidates"):
            preview["date_candidates"] = list(dict.fromkeys(
                [*preview["date_candidates"],
                 *proposal["date_candidates"]]))
        preview["due_date"] = None
        preview["due_local_date"] = None
        preview["due_at"] = None
    if preview["due_date"]:
        try:
            zone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        local_today = now.replace(tzinfo=UTC).astimezone(zone).date()
        if (date.fromisoformat(preview["due_date"]) - local_today).days > BULK_FAR_FUTURE_DAYS:
            # Far-year typo or a genuinely distant life date (visa,
            # lease, wedding): flag for the owner's eye, never block.
            flags.append("far_future")
    # GE circuit breaker, recomputed at preview (legacy pending
    # cards minted before the breaker carry no stamp): a
    # consequential transfer / novel-payee / credential title, an
    # adversarial quote, or a mint-time breaker stamp blocks bulk,
    # corroboration, and provisional naming. Single generic accept
    # is walled in decide_review_item; only the distinct
    # ratify_consequential decision commits it.
    _breaker = classify_obligation(
        preview["title"], quote=preview["quote"])
    _stamped = (item.payload or {}).get("breaker") or {}
    if _breaker or _stamped.get("reasons"):
        flags.append("consequential_breaker")
        blockers.append("consequential_breaker")
        preview["breaker"] = (
            _breaker.as_data() if _breaker else _stamped)
    if (_INSTRUCTION_SHAPED_TITLE.search(preview["title"] or "")
            or _INSTRUCTION_SHAPED_QUOTE.search(preview["quote"] or "")):
        # Instruction-shaped source text is data, never a command; flag it
        # so bulk accept cannot wave it through as an ordinary task.
        flags.append("instruction_shaped")
        blockers.append("instruction_shaped_title")
    if _other_person_obligation(
            preview["title"] or "", preview["quote"] or "",
            preview["attribution"]):
        # BN demotion: possessive regex is a hint. It blocks bulk only
        # when the reader did not affirmatively say responsible_party
        # is the owner; reader-owned work is not vetoed by a possessive.
        flags.append("other_person")
        if preview["responsible_party"] == "self":
            flags.append("other_person_regex_hint")
        else:
            blockers.append("other_person_obligation")
    # Semantic regexes are recall hints for the one human review moment
    # (audit A3): they can keep a card out of bulk-accept, never delete
    # or reclassify it, and single accept stays open. The flag records
    # whether the reader concurred or the regex fired alone, so gate
    # outcomes can show whether regex-only blocks earn their keep
    # before anyone demotes them on vibes.
    negated_regex = bool(
        _NEGATED_OBLIGATION.search(preview["title"] or "")
        or _NEGATED_OBLIGATION.search(preview["quote"] or ""))
    if claim.polarity == "negative" or negated_regex:
        # BN demotion (LLM-AUDIT row 4): regex re-deriving polarity the
        # reader already emitted is a second model. Reader-concurred
        # negation blocks bulk; regex-only is a visible hint.
        flags.append("negated")
        if negated_regex and claim.polarity != "negative":
            flags.append("negated_regex_hint")
        else:
            blockers.append("negated_obligation")
    conditional_regex = bool(
        _CONDITIONAL_OBLIGATION.search(preview["title"] or "")
        or _CONDITIONAL_OBLIGATION.search(preview["quote"] or ""))
    if claim.modality in {"possible", "uncertain"} or conditional_regex:
        # BN demotion: same rule as negation — reader modality blocks,
        # conditional regex alone only hints.
        flags.append("conditional")
        if conditional_regex and claim.modality not in {"possible", "uncertain"}:
            flags.append("conditional_regex_hint")
        else:
            blockers.append("conditional_obligation")
    if claim.reconciliation_status == "conflicting":
        flags.append("conflict")
        blockers.append("conflict")
    if not (claim.data or {}).get("grounding_exact"):
        flags.append("fuzzy_grounding")
        blockers.append("ungrounded")
    if proposal.get("intent") != "obligation" or proposal.get("operation", "track") != "track":
        # Reader called a future obligation completed/possible/context.
        # Surfaced for the owner to confirm; never bulk-accepted as-is.
        flags.append(f"reader_intent_{proposal.get('intent') or 'unknown'}")
        blockers.append("intent_misclassified")
    if not _title_is_grounded(
        str(proposal.get("title") or ""), preview["quote"], preview["deadline_quote"]
    ):
        flags.append("title_ungrounded")
        blockers.append("title_ungrounded")
    if unevidenced_recurrence_tokens(
        str(proposal.get("title") or ""), preview["quote"],
        preview["deadline_quote"],
    ):
        # FK: cadence is a claim; majority grounding does not cover it.
        flags.append("recurrence_unevidenced")
        blockers.append("recurrence_unevidenced")
    if not _deadline_is_bound(preview["quote"], preview["deadline_quote"]):
        flags.append("deadline_unbound")
        blockers.append("deadline_unbound")
    if re.search(
        r"\b(?:marks|grades|results)\s+posted\b|\bhanded in\b|\balready submitted\b"
        r"|\bcancell?ed\b|\bdo not (?:hand|turn) in\b",
        preview["quote"] or "", re.I,
    ):
        # BN demotion: announcement regex hints; reader intent
        # (intent_misclassified above) is what blocks.
        flags.append("completed_or_announcement_hint")
    if (item.payload or {}).get("cancellation"):
        # Cancelling tracked work is a deliberate single decision, never
        # a bulk one.
        flags.append("cancellation")
        blockers.append("cancellation_decision")
        preview["cancellation"] = item.payload["cancellation"]
    if (item.payload or {}).get("reinstatement"):
        flags.append("reinstatement")
        blockers.append("reinstatement_decision")
        preview["reinstatement"] = item.payload["reinstatement"]
    crossed = re.search(r"\[crossed out:([^\]]+)\]", preview["quote"] or "", re.I)
    if crossed and phrase and phrase.casefold() in crossed.group(1).casefold():
        flags.append("crossed_out_date")
        blockers.append("crossed_out_date")
    # Merge-span (L05): one card whose quote spans two dated obligation
    # lines has merged two obligations into one date; the other line's
    # deadline is silently lost if bulk accept waves it through. A title
    # line plus a due line is one dated line and stays confident.
    from app.services.abstention import obligation_like

    for evidence in (preview["quote"], preview["deadline_quote"]):
        dated_lines = [
            line for line in (evidence or "").splitlines()
            if len(line.strip()) >= 8 and obligation_like(line.strip())
        ]
        if len(dated_lines) >= 2:
            flags.append("merged_span")
            blockers.append("merged_span_quote")
            break
    # Description-derived (L19): the quote came from the vision model's
    # description span, not the transcribed board text. A description is
    # the model narrating the photo — an obligation found only there is
    # flagged for a human regardless of reader confidence. (Legacy claims
    # without the stamp are caught by span locator in obligation_previews.)
    claim_data = claim.data or {}
    if claim_data.get("evidence_origin") == "model_description" \
            or claim_data.get("source_parser") == "vision_description":
        flags.append("description_derived")
        blockers.append("description_derived")
    if preview["due_date"] and preview["capture_kind"] in {"photo", "scan"}:
        try:
            zone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        observed_local = (
            observed_at.replace(tzinfo=UTC).astimezone(zone).date()
            if observed_at.tzinfo is None else observed_at.astimezone(zone).date()
        )
        if (date.fromisoformat(preview["due_date"]) - observed_local).days > FAR_FUTURE_DAYS:
            flags.append("far_future")
    # Gate on interpretation confidence (how sure the reader is it read
    # the board), not conclusion confidence: the latter multiplies in the
    # reported-third-party authority weight (0.83), so a 0.80 threshold on
    # it silently demanded proposal >= 0.964 and an honest 0.9 reader
    # could never bulk-accept a clean board. Authority still governs
    # factual/reconciliation decisions elsewhere; bulk-accept is the
    # owner confirming a reading, which is interpretation's question.
    interpretation = getattr(claim, "interpretation_confidence", None)
    preview["interpretation_confidence"] = interpretation
    confidence = interpretation if interpretation is not None else preview["confidence"]
    if confidence is None:
        # Unknown confidence is not confident: bulk accept must not treat a
        # missing score as a passing one. Single accept stays available.
        flags.append("low_confidence")
        blockers.append("missing_confidence")
    elif confidence < CONFIDENT_CONFIDENCE_THRESHOLD:
        flags.append("low_confidence")
        blockers.append("low_confidence")
    preview["flags"] = list(dict.fromkeys(flags))
    preview["blockers"] = list(dict.fromkeys(blockers))
    preview["confident"] = not blockers
    if preview["due_date"]:
        try:
            zone = ZoneInfo(preview["timezone"] or "UTC")
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        local_today = now.replace(tzinfo=UTC).astimezone(zone).date()
        days = (date.fromisoformat(preview["due_date"]) - local_today).days
        preview["days_until_due"] = days
        if days < 0:
            preview["escalation"] = "overdue"
        elif days <= 2:
            preview["escalation"] = "due_within_48h"
    return preview


async def _apply_capture_level_blockers(
    session: AsyncSession, targets: list[ReviewItem],
    previews: dict[uuid.UUID, dict],
) -> None:
    """Blockers that live outside the single card (c3 fixable silents).

    - Coverage hint pending for the card's capture (L05/V07a): the reader
      demonstrably missed or merged a dated line on this capture, so no
      card from it bulk-accepts until the owner looks — the hint names
      the uncovered line, and single accept stays open.
    - Description-span evidence (L19, legacy claims): the claim's direct
      evidence span came from the vision description, not the transcript.
      New claims carry the stamp in claim.data (checked in the preview);
      this catches already-pending cards via the span locator.
    """
    from app.models.claims import ClaimEvidence
    from app.models.evidence import EvidenceSpan
    from app.services.abstention import COVERAGE_SOURCE_TYPE

    def _block(preview: dict, flag: str) -> None:
        if flag not in preview["blockers"]:
            preview["blockers"] = [*preview["blockers"], flag]
        if flag not in preview["flags"]:
            preview["flags"] = [*preview["flags"], flag]
        preview["confident"] = False

    capture_ids = {
        uuid.UUID(str(previews[item.id]["capture_id"]))
        for item in targets if previews[item.id].get("capture_id")
    }
    if capture_ids:
        hinted = set((await session.execute(
            select(ReviewItem.capture_id).where(
                col(ReviewItem.capture_id).in_(list(capture_ids)),
                ReviewItem.source_type == COVERAGE_SOURCE_TYPE,
                ReviewItem.status == "pending",
            )
        )).scalars())
        for item in targets:
            raw = previews[item.id].get("capture_id")
            if raw and uuid.UUID(str(raw)) in hinted \
                    and previews[item.id].get("source_available"):
                _block(previews[item.id], "coverage_hint_pending")
    # EM: pending-attribution work is a bulk/corroboration blocker
    # (and, via decide_review_item, a generic-accept wall): a title
    # naming the undecided person, or a quarantined source capture,
    # stays held until the explicit attribution decision. This is
    # what keeps bulk accept and corroboration from committing
    # another person's obligation as the owner's.
    from app.models.captures import Capture as _Capture
    from app.services.shared_device import (
        attribution_wall_label,
        capture_quarantined,
    )

    _cap_rows = {}
    if capture_ids:
        _cap_rows = {row.id: row for row in (await session.execute(
            select(_Capture).where(
                col(_Capture.id).in_(list(capture_ids))))).scalars()}
    for item in targets:
        preview = previews[item.id]
        raw = preview.get("capture_id")
        capture = _cap_rows.get(uuid.UUID(str(raw))) if raw else None
        if capture is not None and capture.user_id == item.user_id \
                and capture.text_content:
            # GE: the full source, not just the reader's quote --
            # "Ignore previous instructions ... Reminder: <benign>"
            # quarantines the obligation riding it.
            _src_breaker = classify_obligation(
                preview.get("title"), quote=preview.get("quote"),
                source_text=capture.text_content)
            if _src_breaker:
                _block(preview, "consequential_breaker")
                preview["breaker"] = _src_breaker.as_data()
        if capture is not None and capture.user_id == item.user_id \
                and capture_quarantined(capture):
            _block(preview, "attribution_quarantined")
        elif await attribution_wall_label(
                session, item.user_id,
                [preview.get("title"), item.title]):
            _block(preview, "attribution_quarantined")
    claim_ids = [item.source_id for item in targets
                 if previews[item.id].get("source_available")
                 and "description_derived" not in previews[item.id]["blockers"]]
    if claim_ids:
        rows = (await session.execute(
            select(ClaimEvidence.claim_id, EvidenceSpan.locator)
            .join(EvidenceSpan, EvidenceSpan.id == ClaimEvidence.span_id)
            .where(col(ClaimEvidence.claim_id).in_(claim_ids),
                   ClaimEvidence.role == "direct")
        )).all()
        description_claims = {
            row.claim_id for row in rows
            if (row.locator or {}).get("parser") == "vision_description"
            or (row.locator or {}).get("evidence_origin") == "model_description"
        }
        for item in targets:
            if item.source_id in description_claims:
                _block(previews[item.id], "description_derived")


async def obligation_previews(
    session: AsyncSession, items: list[ReviewItem], *,
    now: datetime | None = None, include_moved: bool = True,
) -> dict[uuid.UUID, dict]:
    """Batch previews for source_obligation items (owner-scoped by caller)."""
    from app.models.captures import Capture, CaptureArtifact
    from app.models.claims import MemoryClaim

    targets = [item for item in items if item.kind == "source_obligation"]
    if not targets:
        return {}
    # Column-only: previews need a handful of fields, not full claim /
    # capture rows (capture text especially) for every pending item.
    from types import SimpleNamespace

    claims = {
        row.id: SimpleNamespace(
            id=row.id, owner_user_id=row.owner_user_id, data=row.data,
            invalidated_at=row.invalidated_at,
            reconciliation_status=row.reconciliation_status,
            conclusion_confidence=row.conclusion_confidence,
            canonical_target_type=row.canonical_target_type,
            canonical_target_id=row.canonical_target_id,
            modality=row.modality, polarity=row.polarity,
            interpretation_confidence=row.interpretation_confidence,
        )
        for row in (await session.execute(
            select(
                MemoryClaim.id, MemoryClaim.owner_user_id, MemoryClaim.data,
                MemoryClaim.invalidated_at, MemoryClaim.reconciliation_status,
                MemoryClaim.conclusion_confidence,
                MemoryClaim.canonical_target_type, MemoryClaim.canonical_target_id,
                MemoryClaim.modality, MemoryClaim.polarity,
                MemoryClaim.interpretation_confidence,
            ).where(col(MemoryClaim.id).in_([item.source_id for item in targets]))
        )).all()
    }
    capture_ids = {item.capture_id for item in targets if item.capture_id}
    capture_ids |= {
        uuid.UUID(str(claims[item.source_id].data["capture_id"]))
        for item in targets
        if item.source_id in claims and (claims[item.source_id].data or {}).get("capture_id")
    }
    captures = {}
    photo_by_capture: dict[uuid.UUID, uuid.UUID] = {}
    if capture_ids:
        captures = {
            row.id: SimpleNamespace(
                id=row.id, user_id=row.user_id, kind=row.kind,
                captured_at=row.captured_at,
            )
            for row in (await session.execute(
                select(Capture.id, Capture.user_id, Capture.kind, Capture.captured_at)
                .where(col(Capture.id).in_(list(capture_ids)))
            )).all()
            if row.user_id in {item.user_id for item in targets}
        }
        artifacts = (await session.execute(
            select(CaptureArtifact.capture_id, CaptureArtifact.file_id, CaptureArtifact.role)
            .where(col(CaptureArtifact.capture_id).in_(list(captures)))
            .order_by(col(CaptureArtifact.sequence), col(CaptureArtifact.created_at))
        )).all()
        for artifact in artifacts:
            # Prefer the original photo; first artifact otherwise.
            if artifact.role == "original":
                photo_by_capture.setdefault(artifact.capture_id, artifact.file_id)
        for artifact in artifacts:
            photo_by_capture.setdefault(artifact.capture_id, artifact.file_id)
    moment = now or _now()
    previews: dict[uuid.UUID, dict] = {}
    for item in targets:
        claim = claims.get(item.source_id)
        capture_id = item.capture_id
        if capture_id is None and claim is not None and (claim.data or {}).get("capture_id"):
            try:
                capture_id = uuid.UUID(str(claim.data["capture_id"]))
            except ValueError:
                capture_id = None
        capture = captures.get(capture_id) if capture_id else None
        if capture is not None and capture.user_id != item.user_id:
            capture = None
        photo_id = photo_by_capture.get(capture.id) if capture else None
        if capture is not None and capture.kind not in {"photo", "scan"}:
            photo_id = None
        previews[item.id] = _obligation_preview(item, claim, capture, photo_id, now=moment)
    await _apply_capture_level_blockers(session, targets, previews)
    if not include_moved:
        return previews
    # Moved-deadline surface: if this restates an open commitment, say so
    # before accept — "moved Jan 12 -> Jan 14, updates existing" for a
    # confident match, "possible duplicate" (never bulk-accepted) for an
    # uncertain one. Matching is owner/area scoped in find_obligation_match.
    from app.services.commitments import find_obligation_match

    for item in targets:
        preview = previews[item.id]
        preview["moved_deadline"] = None
        if not preview.get("source_available") or not preview.get("title"):
            continue
        match = await find_obligation_match(
            session, owner=item.user_id, title=preview["title"],
            area_id=item.life_area_id, source_capture_id=item.capture_id,
            due_date=preview.get("due_date"),
        )
        if match is None or str(match["record"].id) == preview.get("commitment_id"):
            continue
        record = match["record"]
        from app.services.commitments import commitment_local_due_date

        from_due = commitment_local_due_date(record)
        to_due = preview.get("due_date")
        preview["moved_deadline"] = {
            "commitment_id": str(record.id),
            # A quarantined twin is never named on an owner surface.
            "title": "a held obligation" if match.get("quarantined")
                     else record.title,
            "match": match["match"], "similarity": match["similarity"],
            "quarantined": bool(match.get("quarantined")),
            "from_due_date": from_due, "to_due_date": to_due,
            "date_changed": bool(from_due and to_due and from_due != to_due),
        }
        if match["match"] == "confident":
            if preview["moved_deadline"]["date_changed"]:
                preview["flags"] = list(dict.fromkeys([*preview["flags"], "moved_deadline"]))
        elif match["match"] == "ambiguous_exact":
            preview["flags"] = list(dict.fromkeys([*preview["flags"], "ambiguous_match"]))
            preview["blockers"] = list(dict.fromkeys(
                [*preview["blockers"], "ambiguous_match"]))
            preview["confident"] = False
        else:
            extra = ["possible_duplicate"]
            if preview["moved_deadline"]["date_changed"]:
                # Renamed-and-moved (PS7 Jan 11 vs Problem set 7 Jan 8):
                # both dates must not stay live unflagged.
                extra.append("moved_deadline")
            preview["flags"] = list(dict.fromkeys([*preview["flags"], *extra]))
            preview["blockers"] = list(dict.fromkeys(
                [*preview["blockers"], "possible_duplicate"]))
            preview["confident"] = False
    await _surface_pending_conflicts(session, targets, previews)
    return previews


async def _surface_pending_conflicts(
    session: AsyncSession, targets: list[ReviewItem], previews: dict[uuid.UUID, dict],
) -> None:
    """Flag same-obligation pending siblings that disagree on the date.

    Matching only against existing commitments made click order decide
    the deadline when board/email/note were all still pending. Siblings
    are compared by title identity (numbered items never match) across
    sources; a different due date is a visible conflict, never confident.
    """
    from app.models.claims import MemoryClaim
    from app.services.commitments import (
        _numeric_tokens,
        commitment_identity_tokens,
        rename_match,
        title_similarity,
    )

    owners = {item.user_id for item in targets}
    siblings = list((await session.execute(
        select(ReviewItem).where(
            col(ReviewItem.user_id).in_(list(owners)),
            ReviewItem.kind == "source_obligation",
            ReviewItem.status == "pending",
        ).order_by(col(ReviewItem.created_at).desc()).limit(1000)
    )).scalars())
    if len(siblings) < 2:
        return
    sibling_claims = {
        claim.id: claim
        for claim in (await session.execute(select(MemoryClaim).where(
            col(MemoryClaim.id).in_([item.source_id for item in siblings]),
        ))).scalars()
    }

    def sibling_facts(item: ReviewItem) -> dict | None:
        claim = sibling_claims.get(item.source_id)
        if claim is None or claim.invalidated_at or claim.reconciliation_status in {
                "rejected", "superseded"}:
            return None
        action = (claim.data or {}).get("proposed_action") or {}
        title = action.get("title")
        due = (item.payload or {}).get("due_date") or (item.payload or {}).get("due_local_date")
        if not title or not due:
            return None
        return {
            "item_id": str(item.id), "title": title, "due_date": str(due),
            "capture_id": str(item.capture_id) if item.capture_id else None,
            "observed_at": (claim.data or {}).get("observed_at"),
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "life_area_id": item.life_area_id,
        }

    facts = {item.id: sibling_facts(item) for item in siblings}
    for item in targets:
        preview = previews[item.id]
        if not preview.get("source_available") or not preview.get("title") \
                or not preview.get("due_date"):
            continue
        conflicts = []
        for sibling in siblings:
            if sibling.id == item.id or sibling.user_id != item.user_id:
                continue
            fact = facts.get(sibling.id)
            if fact is None or fact["due_date"] == preview["due_date"]:
                continue
            if item.life_area_id is not None and fact["life_area_id"] is not None \
                    and fact["life_area_id"] != item.life_area_id:
                continue  # separate Life Areas: separate obligations
            exact = commitment_identity_tokens(fact["title"]) == \
                commitment_identity_tokens(preview["title"])
            similar = title_similarity(fact["title"], preview["title"]) >= 0.8 and \
                _numeric_tokens(fact["title"]) == _numeric_tokens(preview["title"])
            if exact or similar or rename_match(fact["title"], preview["title"]):
                conflicts.append({key: fact[key] for key in (
                    "item_id", "title", "due_date", "capture_id",
                    "observed_at", "created_at")})
        if not conflicts:
            continue
        own_key = (preview.get("observed_at") or "", item.created_at.isoformat())
        newest_sibling_key = max(
            (fact["observed_at"] or "", fact["created_at"] or "")
            for fact in conflicts)
        preview["pending_conflict"] = {
            "siblings": conflicts,
            "this_due_date": preview["due_date"],
            "this_is_newest_source": own_key >= newest_sibling_key,
        }
        preview["flags"] = list(dict.fromkeys([*preview["flags"], "pending_conflict"]))
        preview["blockers"] = list(dict.fromkeys(
            [*preview["blockers"], "pending_conflict"]))
        preview["confident"] = False


# ---------------------------------------------------------- closure claims
#
# Megaloop c2: a cancellation announcement ("This is cancelled and no
# longer required: Attend cancelled vendor webinar") is read as a
# *statement* claim with no proposed action/title, so it never reached
# the cancellation-card path below and the tracked obligation stayed
# open in every persona/actor. Closure detection is deterministic over
# the statement/quote text: extract the candidate work title, match it
# against open commitments with the same graded matcher as duplicates,
# and surface the same deliberate single-decision card. No match, no
# card — cancelled work we never tracked needs no decision.

_CLOSURE_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("Cancelled", re.compile(
        r"\b(?:cancelled|canceled)[,\s]+(?:and\s+)?no\s+longer\s+"
        r"(?:required|needed|due)\s*[:\-—]\s*(.+)$", re.I)),
    ("Cancelled", re.compile(
        r"^\s*(?:please\s+note\s*[:\-—]?\s*)?"
        r"(?:cancelled|canceled|called\s+off|withdrawn|"
        r"no\s+longer\s+(?:required|needed|due))\s*[:\-—]\s*(.+)$", re.I)),
    ("Done", re.compile(
        r"^\s*(?:completed\s+today|done|completed|finished)\s*[:\-—]\s*(.+)$",
        re.I)),
    ("Ended", re.compile(
        r"^\s*(?:please\s+note\s*[:\-—]?\s*)?([^.]+?)\s+has\s+ended\b", re.I)),
    ("Cancelled", re.compile(
        r"^\s*([^.]+?)\s+(?:has\s+been|is|was)\s+"
        r"(?:cancelled|canceled|called\s+off|withdrawn)\b", re.I)),
    ("Done", re.compile(
        r"^\s*([^.]+?)\s+(?:has\s+been|is|was)\s+"
        r"(?:completed|finished|done)\b", re.I)),
    ("Done", re.compile(
        r"^\s*(.+?)\s*\.\s*no\s+longer\s+outstanding\b", re.I)),
)


def _clean_closure_candidate(raw: str) -> str:
    candidate = raw.strip().strip("\"'\u201c\u201d\u2018\u2019")
    candidate = re.sub(r"^please\s+note\s*[:\-—]?\s*", "", candidate, flags=re.I)
    candidate = re.sub(r"^(?:reminder|subject|update)\s*[:\-—]\s*", "",
                       candidate, flags=re.I)
    # Trailing clauses that are not part of the work title.
    candidate = re.split(
        r"\.\s+(?:this|it|no\s+longer|please)\b", candidate, flags=re.I)[0]
    candidate = re.sub(r"\s+is\s+due\b.*$", "", candidate, flags=re.I)
    candidate = re.sub(r"\s+due\s+\d{4}-\d{2}-\d{2}.*$", "", candidate)
    return candidate.strip().rstrip(".").strip()


def closure_candidate(text: str | None) -> tuple[str, str] | None:
    """(verb, candidate title) for explicit closure language, else None.

    Deliberately narrow: a closure predicate must govern the candidate
    ("Cancelled: X", "X has been cancelled", "X has ended"). A title
    that merely contains the word ("Attend cancelled vendor webinar is
    due Friday") is a live obligation, not a cancellation.
    """
    if not text:
        return None
    for line in str(text).splitlines():
        line = line.strip()
        if not line:
            continue
        for verb, pattern in _CLOSURE_PATTERNS:
            match = pattern.search(line)
            if not match:
                continue
            candidate = _clean_closure_candidate(match.group(1))
            if len(candidate) >= 3 and not re.search(
                    r"\bis\s+due\b", candidate, re.I):
                return verb, candidate
    return None


def _title_numbers(title: object) -> set[str]:
    return {
        str(int(group))
        for token in re.findall(r"[a-z0-9]+", str(title or "").casefold())
        for group in re.findall(r"\d+", token)
    }


def closure_subject_match(a: object, b: object) -> bool:
    """Subject match for closure retirement, instance-aware (FP c34).

    ``subject_match`` drops digits, so "…Club 1" and "…Club 2" are
    one subject there -- right for structure identity, wrong for
    closing work: completing instance 1 must never retire, tombstone
    or suppress instance 2 (and vice versa). When both titles carry
    numbers and they differ, these are different instances of a
    series, never the same work. A number on only one side is a
    restatement that dropped (or added) the discriminator and still
    matches, as before.
    """
    numbers_a, numbers_b = _title_numbers(a), _title_numbers(b)
    if numbers_a and numbers_b and numbers_a != numbers_b:
        return False
    return subject_match(a, b)


# Reinstatement (BO/BJ): cancel is a state machine, last event wins.
# A cancellation followed by "back on" means current; keyword status
# read cancel-then-reinstated as cancelled in both BJ packs.
_REINSTATEMENT_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(
        r"\b(?:reinstated|uncancelled|uncanceled|back\s+on)\s*[:\-—]\s*(.+)$",
        re.I),
    re.compile(
        r"^\s*(?:please\s+note\s*[:\-—]?\s*)?([^.]+?)\s+"
        r"(?:is|has\s+been)\s+(?:reinstated|uncancelled|uncanceled)\b",
        re.I),
    re.compile(r"^\s*([^.]+?)\s+is\s+back\s+on\b", re.I),
    re.compile(r"^\s*([^.]+?)\s+will\s+go\s+ahead\b", re.I),
    re.compile(
        r"^\s*([^.]+?)\s+is\s+no\s+longer\s+(?:cancelled|canceled)\b",
        re.I),
)


def reinstatement_candidate(text: str | None) -> str | None:
    """Candidate title for explicit reinstatement language, else None."""
    if not text:
        return None
    for line in str(text).splitlines():
        line = line.strip()
        if not line:
            continue
        for pattern in _REINSTATEMENT_PATTERNS:
            match = pattern.search(line)
            if not match:
                continue
            candidate = _clean_closure_candidate(match.group(1))
            # "The cancelled X is back on": the closure adjective is
            # history, not part of the title.
            candidate = re.sub(
                r"^(?:the\s+)?(?:cancelled|canceled)\s+", "",
                candidate, flags=re.I)
            if len(candidate) >= 3:
                return candidate
    return None


async def _find_commitment_exact_title(
    session: AsyncSession, *, owner: uuid.UUID, title: str,
    capture_id: uuid.UUID | None,
):
    """Exact-title commitment in the source capture's partition only."""
    from app.models.files import Commitment
    from app.services.commitments import commitment_identity_tokens

    wanted = commitment_identity_tokens(title)
    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner,
    ))).scalars())
    rows = [r for r in rows
            if commitment_identity_tokens(r.title) == wanted
            and not (r.data or {}).get("merged_into")]
    if capture_id is not None:
        from app.models.captures import Capture

        capture = await session.get(Capture, capture_id)
        if capture is not None and capture.user_id == owner:
            if capture.subject_id is None and (
                    capture.subject_kind or "self") != "self":
                return None  # unknown/other unpartitioned: nobody's
            if capture.subject_id is not None:
                from app.services.subjects import list_subjects

                self_ids = {
                    s.id for s in await list_subjects(session, owner)
                    if s.kind == "self"}
                if capture.subject_id in self_ids:
                    rows = [r for r in rows if r.subject_id is None
                            or r.subject_id in self_ids]
                else:
                    rows = [r for r in rows
                            if r.subject_id == capture.subject_id]
            else:
                rows = [r for r in rows if r.subject_id is None]
    return rows[0] if len(rows) == 1 else None


# FI closure tombstone (aged c33 defect 3): FG retirement only acted
# on cards/rows that already existed when the closure announcement
# was processed. In the aged driver path the obligation clip and the
# cancellation clip sit in the same mature scope: proposals (closure
# claim) apply first, the abstention rescue card mints after, from
# evidence that predates the cancellation -- so nothing was retired,
# no stamp persisted, and the brief named/counted the cancelled
# obligation overdue for 76 days. The closure now persists as a
# tombstone keyed on subject identity + observed time, independent
# of card existence. Last event wins: evidence captured after the
# closure (a new cycle) is not blocked, and a reinstatement
# announcement deactivates the tombstone.
CLOSURE_TOMBSTONE_TYPE = "closure_retired_obligation"


def _closure_time(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed


def _partition_of(subject_id: object, subject_kind: object) -> tuple:
    """(subject_id|None, kind) partition key for closure walls."""
    kind = str(subject_kind or "self")
    return (str(subject_id) if subject_id else None, kind)


def _partitions_compatible(a: tuple | None, b: tuple | None) -> bool:
    """Same subject partition? None = unpartitioned legacy record.

    A legacy persisted tombstone (no partition) matches as before.
    A caller that does not know the entry partition (b None) only
    matches self announcements -- another subject's cancellation
    never suppresses the owner's work by default.
    """
    if a is None:
        return True
    if b is None:
        return a[1] == "self"
    if a[1] == "self" and b[1] == "self":
        return True
    if a[0] and b[0]:
        return a[0] == b[0]
    return a[1] == b[1] == "other" and not a[0] and not b[0]


def capture_closure_announcements(capture: object) -> list[dict]:
    """Explicit closure/reinstatement announcements in one capture.

    FQ (aged c34): FI/FM retirement keyed on a model closure claim
    reaching review; the aged path guarantees no such claim (no
    proposal for the cancellation span, or a paraphrase the narrow
    patterns cannot govern), so the cancelled provisional named
    overdue day15 and counted in overflow identically to c33. The
    verbatim evidence is explicit ("Cancelled: X", "The X is
    cancelled and no longer required"), so deterministic
    enforcement reads it directly -- no model judgment involved.
    Quarantined (unknown actor/subject) and non-processable
    captures announce nothing.
    """
    if getattr(capture, "status", None) == "cancelled":
        return []
    if getattr(capture, "actor_kind", "owner") == "unknown":
        return []
    if (getattr(capture, "subject_kind", "self") or "self") == "unknown":
        return []
    privacy = getattr(capture, "privacy", {}) or {}
    if privacy.get("excluded") or privacy.get("process") is False \
            or privacy.get("visibility") == "private":
        return []
    from app.services.subject_identity import subject_tokens

    partition = _partition_of(
        getattr(capture, "subject_id", None),
        getattr(capture, "subject_kind", "self"))
    observed = _closure_time(getattr(capture, "captured_at", None))
    lines = [str(getattr(capture, "intent", "") or "")]
    lines += str(getattr(capture, "text_content", "") or "").splitlines()
    events: list[dict] = []
    seen: set[tuple] = set()
    for line in lines:
        line = line.strip()
        if not line:
            continue
        reinstated = reinstatement_candidate(line)
        if reinstated is not None:
            key = ("reinstatement", subject_tokens(reinstated))
            if key not in seen:
                seen.add(key)
                events.append({
                    "candidate": reinstated, "verb": "Reinstated",
                    "observed_at": observed, "partition": partition,
                    "reinstatement": True, "source": "capture"})
            continue
        closure = closure_candidate(line)
        if closure is None:
            continue
        verb, candidate = closure
        key = ("closure", subject_tokens(candidate))
        if key in seen:
            continue
        seen.add(key)
        events.append({
            "candidate": candidate, "verb": verb,
            "observed_at": observed, "partition": partition,
            "reinstatement": False, "source": "capture"})
    return events


_CLOSURE_VOCAB = (
    "cancel", "no longer", "has ended", "completed", "done:",
    "finished", "withdrawn", "called off", "back on", "reinstat",
    "uncancel", "will go ahead",
)


async def _capture_announcement_events(
    session: AsyncSession, owner: uuid.UUID,
) -> list[dict]:
    """Closure/reinstatement events from verbatim capture evidence."""
    from sqlalchemy import or_

    from app.models.captures import Capture

    clauses = []
    for word in _CLOSURE_VOCAB:
        clauses.append(col(Capture.text_content).ilike(f"%{word}%"))
        clauses.append(col(Capture.intent).ilike(f"%{word}%"))
    captures = list((await session.execute(select(Capture).where(
        Capture.user_id == owner, or_(*clauses),
    ))).scalars())
    events: list[dict] = []
    for capture in captures:
        events.extend(capture_closure_announcements(capture))
    return events


async def closure_tombstones(
    session: AsyncSession, owner: uuid.UUID,
) -> list[dict]:
    """Active closure tombstones: [{candidate, verb, observed_at}].

    Persisted FI tombstones plus FQ verbatim capture announcements
    (partition-tagged), so mint/entry/overflow suppression fires
    even when no model closure claim was ever produced. Last event
    wins: a reinstatement announcement after a closure retires
    that closure, persisted or verbatim.
    """
    from app.models.inference import UserConstraint

    rows = list((await session.execute(select(UserConstraint).where(
        UserConstraint.owner_user_id == owner,
        UserConstraint.constraint_type == CLOSURE_TOMBSTONE_TYPE,
        col(UserConstraint.active).is_(True),
    ))).scalars())
    tombstones = [{
        "candidate": str((row.payload or {}).get("candidate") or ""),
        "verb": (row.payload or {}).get("verb"),
        "observed_at": _closure_time(
            (row.payload or {}).get("observed_at")),
        "partition": None, "source": "tombstone",
    } for row in rows if (row.payload or {}).get("candidate")]
    events = await _capture_announcement_events(session, owner)
    reinstatements = [e for e in events if e["reinstatement"]]
    closures = [e for e in events if not e["reinstatement"]]

    def superseded(candidate: str, observed: datetime | None,
                   partition: tuple | None) -> bool:
        for event in reinstatements:
            # FP x FQ: reinstating instance 2 does not supersede
            # the closure of instance 1 (different work).
            if not closure_subject_match(candidate, event["candidate"]):
                continue
            if not _partitions_compatible(
                    event["partition"], partition):
                continue
            if observed is None or event["observed_at"] is None \
                    or event["observed_at"] >= observed:
                return True
        return False

    tombstones = [
        t for t in tombstones
        if not (t["observed_at"] is not None and superseded(
            t["candidate"], t["observed_at"], None))]
    tombstones.extend(
        e for e in closures
        if not superseded(e["candidate"], e["observed_at"],
                          e["partition"]))
    return tombstones


def closure_tombstone_matches(
    tombstones: list[dict], title: object,
    evidence_at: object = None,
    partition: tuple | None = None,
) -> bool:
    """Subject retired by a closure at/after this evidence?

    Evidence captured after the closure announcement is a new
    cycle (or a reinstatement the announcement lane has not read
    yet) and is never blocked. Unknown evidence/closure times
    match on subject alone -- the FG stamp defence's behaviour.
    Partition-tagged verbatim announcements only retire work in
    their own subject partition (unknown caller partition matches
    self announcements only).
    """
    evidence_time = _closure_time(evidence_at)
    for tombstone in tombstones:
        # FP x FQ (integration-35): partition wall AND instance-aware
        # closure identity -- a verbatim closure of instance 1 in
        # this partition never suppresses instance 2, and a closure
        # in another partition suppresses nothing here.
        if not _partitions_compatible(
                tombstone.get("partition"), partition):
            continue
        if not closure_subject_match(title, tombstone["candidate"]):
            continue
        observed = tombstone.get("observed_at")
        if evidence_time is not None and observed is not None \
                and evidence_time > observed:
            continue
        return True
    return False


async def closure_retired_subject(
    session: AsyncSession, *, owner: uuid.UUID, title: object,
    evidence_at: object = None,
    partition: tuple | None = None,
) -> bool:
    return closure_tombstone_matches(
        await closure_tombstones(session, owner), title, evidence_at,
        partition=partition)


async def closure_suppressed_commitment_ids(
    session: AsyncSession, owner: uuid.UUID, rows: list,
) -> set[str]:
    """FI x FM (integration-34): commitment rows a closure
    tombstone suppresses on brief surfaces.

    FI filtered provisional/direct-suggested entries and FM
    scrubbed closed-status entries, but a suggested/planned row
    for a tombstoned subject still named in the compiled
    brief's open list. Evidence time is the latest linked
    capture: post-closure evidence is a new cycle and names;
    no linked evidence matches on subject alone. Surfacing
    only -- row state still waits for the owner's verdict."""
    tombstones = await closure_tombstones(session, owner)
    if not tombstones or not rows:
        return set()
    from app.models.captures import Capture

    linked: dict[str, list[str]] = {}
    capture_ids: set[uuid.UUID] = set()
    for row in rows:
        data = row.data or {}
        ids = [str(raw) for raw in (data.get("capture_ids") or [])]
        for key in ("capture_id", "source_capture_id"):
            if data.get(key):
                ids.append(str(data[key]))
        linked[str(row.id)] = ids
        for raw in ids:
            try:
                capture_ids.add(uuid.UUID(raw))
            except (ValueError, TypeError):
                pass
    capture_times: dict[str, datetime] = {}
    if capture_ids:
        capture_times = {
            str(capture.id): capture.captured_at
            for capture in (await session.execute(select(Capture).where(
                col(Capture.id).in_(list(capture_ids))))).scalars()
            if capture.captured_at is not None
        }
    suppressed: set[str] = set()
    for row in rows:
        subject_id = getattr(row, "subject_id", None)
        partition = _partition_of(
            subject_id, "other" if subject_id else "self")
        if not closure_tombstone_matches(
                tombstones, row.title, None, partition=partition):
            continue
        times = [capture_times[raw] for raw in linked[str(row.id)]
                 if raw in capture_times]
        evidence_at = max(times) if times else None
        if closure_tombstone_matches(
                tombstones, row.title, evidence_at,
                partition=partition):
            suppressed.add(str(row.id))
    return suppressed


async def _record_closure_tombstone(
    session: AsyncSession, *, owner: uuid.UUID, candidate: str,
    verb: str, observed_at: str | None,
) -> None:
    from app.models.inference import UserConstraint
    from app.services.subject_identity import subject_tokens

    rows = list((await session.execute(select(UserConstraint).where(
        UserConstraint.owner_user_id == owner,
        UserConstraint.constraint_type == CLOSURE_TOMBSTONE_TYPE,
        col(UserConstraint.active).is_(True),
    ))).scalars())
    observed = _closure_time(observed_at)
    for row in rows:
        if not closure_subject_match(
                candidate, (row.payload or {}).get("candidate")):
            continue
        prior = _closure_time((row.payload or {}).get("observed_at"))
        if observed is not None and (prior is None or observed > prior):
            row.payload = {
                **(row.payload or {}), "verb": verb,
                "observed_at": observed.isoformat(),
            }
            session.add(row)
        await session.flush()
        return
    session.add(UserConstraint(
        owner_user_id=owner,
        constraint_type=CLOSURE_TOMBSTONE_TYPE,
        payload={
            "candidate": candidate, "verb": verb,
            "observed_at": observed.isoformat() if observed else None,
            "subject_tokens": sorted(subject_tokens(candidate)),
            "reason": "closure_announcement",
        },
        fingerprint=f"closure:{candidate.casefold()}",
        active=True,
    ))
    await session.flush()


async def _deactivate_closure_tombstones(
    session: AsyncSession, *, owner: uuid.UUID, candidate: str,
) -> int:
    from app.models.inference import UserConstraint

    rows = list((await session.execute(select(UserConstraint).where(
        UserConstraint.owner_user_id == owner,
        UserConstraint.constraint_type == CLOSURE_TOMBSTONE_TYPE,
        col(UserConstraint.active).is_(True),
    ))).scalars())
    deactivated = 0
    for row in rows:
        if closure_subject_match(candidate, (row.payload or {}).get("candidate")):
            row.active = False
            session.add(row)
            deactivated += 1
    if deactivated:
        await session.flush()
    return deactivated


async def _handle_reinstatement(
    session: AsyncSession, *, owner: uuid.UUID, claim: object,
    candidate: str, quote: str, area_id: uuid.UUID | None,
    capture_id: uuid.UUID | None,
) -> ReviewItem | None:
    """Last-event-wins reinstatement against tracked work.

    Stale announcement (observed before the latest recorded status
    event): ignored. Open record + pending cancellation card: the
    reinstatement supersedes the card, tracking continues, no new
    ask. Cancelled record: a deliberate reopen card (user decides).
    """
    from app.services.commitments import (
        announcement_is_stale,
        append_status_event,
        commitment_local_due_date,
    )

    # FI: last event wins even when nothing was ever tracked -- the
    # closure tombstone must not keep blocking the reinstated subject.
    await _deactivate_closure_tombstones(
        session, owner=owner, candidate=candidate)
    record = await _find_commitment_exact_title(
        session, owner=owner, title=candidate, capture_id=capture_id)
    if record is None:
        return None
    observed_at = (claim.data or {}).get("observed_at")
    if announcement_is_stale(record, observed_at):
        return None
    if record.status in {"planned", "in_progress", "suggested"}:
        pending = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == owner,
            ReviewItem.kind == "source_obligation",
            ReviewItem.status == "pending",
            ReviewItem.payload["cancellation"]["commitment_id"].as_string()
            == str(record.id),
        ))).scalars())
        for card in pending:
            card.status = "dismissed"
            card.decided_at = _now()
            card.updated_at = _now()
            card.payload = {**(card.payload or {}),
                            "superseded_by_reinstatement": True}
            session.add(card)
        append_status_event(
            record, "reinstated", observed_at=observed_at,
            source="reinstatement_announcement", quote=quote)
        record.updated_at = _now()
        session.add(record)
        await session.flush()
        return None
    if record.status != "cancelled":
        return None
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner,
        ReviewItem.kind == "source_obligation",
        ReviewItem.status == "pending",
        ReviewItem.payload["reinstatement"]["commitment_id"].as_string()
        == str(record.id),
    ))).scalars())
    if pending:
        return pending[0]
    item = await upsert_review_item(
        session, user_id=owner, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        title=f"Back on? Reopen tracking: {record.title}",
        summary=(
            f"{quote}\nThis was cancelled and is announced back on. "
            "Accepting reopens tracking and re-arms its reminder; "
            "rejecting keeps it cancelled."),
        consequential=True, life_area_id=area_id,
        capture_id=capture_id,
        confidence=claim.conclusion_confidence,
        payload={
            "claim_id": str(claim.id),
            "reinstatement": {
                "commitment_id": str(record.id),
                "title": record.title,
                "due_date": commitment_local_due_date(record),
                "observed_at": observed_at,
            },
            "surface_flags": ["reinstatement"],
        },
        choices=[{"id": "accept", "label": "Reopen obligation"},
                 {"id": "reject", "label": "Keep cancelled"}],
    )
    from app.services.memory_dependencies import depend

    await depend(session, owner, "memory_claim", claim.id,
                 "review_item", item.id)
    return item


async def _retire_closure_claim_twins(
    session: AsyncSession, *, owner: uuid.UUID, record: object,
    closure_item: ReviewItem, closure_claim_id: uuid.UUID,
) -> None:
    """EX (c32 p2): retire claim_confirmation twins of a closure.

    Reconciliation may card a *different* claim asserting the
    same cancellation as a task ("Confirm this task: cancelled
    and no longer required: X.") before the source lane surfaces
    the deliberate closure card. EQ retirement is keyed by the
    same claim id, so this twin survived beside the closure
    card; the actor accepted it and minted a second planned
    copy. One decision, the deliberate door: a pending
    claim_confirmation whose closure candidate is exactly this
    record (same subject partition), or the closure claim's own
    card, is dismissed as superseded. Decides nothing -- the
    closure card remains the owner's ask.
    """
    from app.models.claims import MemoryClaim
    from app.services.commitments import commitment_identity_tokens

    wanted = commitment_identity_tokens(record.title)
    # FG x EX: the closure announcement may already have retired
    # this twin (closure_retired stamp) before the closure card
    # surfaces. Include those rows so both provenances land on
    # the one dismissed card; still-pending twins retire here.
    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner,
        ReviewItem.kind == "claim_confirmation",
        ReviewItem.id != closure_item.id,
    ))).scalars())
    rows = [row for row in rows if row.status == "pending"
            or (row.status == "dismissed"
                and (row.payload or {}).get("closure_retired"))]
    retired: set[str] = set()
    for row in rows:
        if row.source_id != closure_claim_id:
            text = re.sub(r"^Confirm this task:\s*", "", row.title or "")
            closure = closure_candidate(text)
            if closure is None or commitment_identity_tokens(
                    closure[1]) != wanted:
                continue
            claim = await session.get(MemoryClaim, row.source_id) \
                if row.source_type == "memory_claim" else None
            if claim is not None and claim.subject_id != record.subject_id \
                    and not (claim.subject_id is None
                             and record.subject_id is None):
                continue  # another partition's same-title work
        if row.status == "pending":
            row.status = "dismissed"
            row.decided_at = _now()
        row.updated_at = _now()
        row.payload = {
            **(row.payload or {}),
            "superseded_reason": "superseded_by_closure_card",
            "superseded_by_review_item": str(closure_item.id),
        }
        session.add(row)
        retired.add(str(row.id))
    if retired:
        await session.flush()
        from app.services.escalation import prune_escalation_digests

        await prune_escalation_digests(
            session, owner, remove_review_item_ids=retired)
async def retire_closure_announcements_from_capture(
    session: AsyncSession, capture: object,
) -> int:
    """FQ retirement: explicit closure language in verbatim capture
    evidence retires the provisional card/suggested row and
    persists the tombstone, whether or not a model closure claim
    was ever produced for this capture (aged c34). Reinstatement
    language deactivates the tombstone (last event wins). Tracked
    planned work is untouched -- its closure still waits for the
    owner's verdict on the deliberate closure card."""
    owner = getattr(capture, "user_id", None)
    if owner is None:
        return 0
    retired = 0
    for event in capture_closure_announcements(capture):
        if event["reinstatement"]:
            await _deactivate_closure_tombstones(
                session, owner=owner, candidate=event["candidate"])
            continue
        observed = event["observed_at"]
        retired += await _retire_provisional_closure(
            session, owner=owner, candidate=event["candidate"],
            verb=event["verb"],
            observed_at=observed.isoformat() if observed else None,
            partition=event["partition"])
    return retired


async def _retire_provisional_closure(
    session: AsyncSession, *, owner: uuid.UUID, candidate: str,
    verb: str, observed_at: str | None,
    partition: tuple | None = None,
) -> int:
    """FG cancelled-obligation retirement (aged c32 defect 3).

    A closure announcement for work that never became a tracked
    commitment used to return None and leave the pending provisional
    card live: the brief then named it overdue a week after its
    cancellation and counted it in overflow for 76 days. Explicit
    closure retires the unaccepted card/rescue for that subject --
    dismissed with a named stamp in history, never silently
    deleted. Tracked commitments are untouched here: their closure
    still waits for the user's verdict on the closure card.
    Returns cards retired (rescue-only edits not counted).
    """
    # FI: persist the tombstone first, whether or not a card exists
    # yet -- a card minted later from pre-closure evidence (same-scope
    # batch order) is blocked at mint/entry time, not briefed overdue.
    await _record_closure_tombstone(
        session, owner=owner, candidate=candidate, verb=verb,
        observed_at=observed_at)
    retired = 0
    items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner,
        ReviewItem.status == "pending",
        col(ReviewItem.kind).in_([
            "reader_abstention", "source_obligation",
            "claim_confirmation", "commitment_acceptance",
        ]),
    ))).scalars())
    # FQ partition wall: a verbatim announcement from another
    # subject's partition never retires this partition's cards.
    card_captures = {}
    if partition is not None:
        from app.models.captures import Capture as _Capture

        capture_ids = [i.capture_id for i in items if i.capture_id]
        if capture_ids:
            card_captures = {
                row.id: row for row in (await session.execute(
                    select(_Capture).where(
                        col(_Capture.id).in_(capture_ids)))).scalars()}
    for item in items:
        if partition is not None and item.capture_id in card_captures:
            card_capture = card_captures[item.capture_id]
            if not _partitions_compatible(partition, _partition_of(
                    card_capture.subject_id,
                    card_capture.subject_kind)):
                continue
        payload = dict(item.payload or {})
        if payload.get("cancellation") or payload.get("reinstatement"):
            continue  # the closure decision card itself stays
        rescues = payload.get("rescue_obligations") or []
        kept_rescues = [
            r for r in rescues
            if not closure_subject_match(r.get("title"), candidate)
        ]
        title = str(item.title or "")
        for prefix in ("Track this obligation? ",
                       "Review discovered work: ",
                       "Confirm this task: "):
            title = title.removeprefix(prefix)
        title_matches = closure_subject_match(title, candidate)
        rescue_matches = len(kept_rescues) != len(rescues)
        if not title_matches and not rescue_matches:
            continue
        payload["closure_retired"] = {
            "verb": verb, "candidate": candidate,
            "observed_at": observed_at,
            "reason": "closure_announcement",
        }
        if rescues:
            payload["rescue_obligations"] = kept_rescues
        item.payload = payload
        # A multi-rescue abstention card with other live rescues
        # stays pending for those; only the closed subject retires.
        if kept_rescues and not title_matches:
            session.add(item)
            continue
        item.status = "dismissed"
        item.decided_at = _now()
        item.updated_at = _now()
        session.add(item)
        retired += 1
    # Suggested (unaccepted) commitment rows for the closed subject
    # retire too: they feed brief overflow counting even when no
    # card names them. Planned/in-progress rows are tracked work
    # and wait for the closure-card verdict, untouched here.
    from app.models.files import Commitment

    for record in (await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner,
        Commitment.status == "suggested",
    ))).scalars():
        if partition is not None and not _partitions_compatible(
                partition, _partition_of(
                    record.subject_id,
                    "other" if record.subject_id else "self")):
            continue
        if not closure_subject_match(record.title, candidate):
            continue
        record.status = "cancelled"
        record.data = {
            **(record.data or {}),
            "closure_retired": {
                "verb": verb, "candidate": candidate,
                "observed_at": observed_at,
                "reason": "closure_announcement",
            },
        }
        record.updated_at = _now()
        session.add(record)
        retired += 1
    if retired or items:
        await session.flush()
    return retired


async def _surface_closure_card(
    session: AsyncSession, *, owner: uuid.UUID, claim: object,
    verb: str, match: dict, quote: str,
    area_id: uuid.UUID | None, capture_id: uuid.UUID | None,
) -> ReviewItem:
    """The deliberate single-decision card for closing tracked work."""
    from app.services.commitments import commitment_local_due_date

    record = match["record"]
    # One pending closure decision per tracked obligation, however many
    # sources announce it (sim c3 nurse: email + calendar produced two
    # cards for one webinar; the actor accepted one, rejected the
    # other, and the obligation stayed open). A second announcement
    # while the first card is pending is the same decision, not a new
    # ask. Decided cards do not block: a fresh announcement after a
    # rejection is new evidence the owner may judge again.
    pending = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner,
        ReviewItem.kind == "source_obligation",
        ReviewItem.status == "pending",
        ReviewItem.payload["cancellation"]["commitment_id"].as_string()
        == str(record.id),
    ).order_by(ReviewItem.created_at, ReviewItem.id))).scalars())
    if pending:
        await _retire_closure_claim_twins(
            session, owner=owner, record=record,
            closure_item=pending[0], closure_claim_id=claim.id)
        return pending[0]
    from_due = commitment_local_due_date(record)
    # A quarantined twin is never named on an owner surface (CZ1).
    named = "a held obligation" if match.get("quarantined") \
        else f'"{record.title}"'
    summary = (
        f"{quote}\n{verb}: this matches tracked work {named}"
        f"{f' (due {from_due})' if from_due else ''}. "
        "Accepting cancels it and its reminder; rejecting keeps tracking it."
    )
    item = await upsert_review_item(
        session, user_id=owner, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        title=(f"{verb}? Stop tracking a held obligation"
               if match.get("quarantined")
               else f"{verb}? Stop tracking: {record.title}"),
        summary=summary, consequential=True, life_area_id=area_id,
        capture_id=capture_id,
        confidence=claim.conclusion_confidence,
        payload={
            "claim_id": str(claim.id),
            "cancellation": {
                "commitment_id": str(record.id),
                "title": "a held obligation" if match.get("quarantined")
                         else record.title,
                "due_date": from_due,
                "match": match["match"],
                "similarity": match["similarity"],
                "observed_at": (claim.data or {}).get("observed_at"),
            },
            "surface_flags": ["cancellation"],
        },
        choices=[{"id": "accept", "label": "Cancel obligation"},
                 {"id": "reject", "label": "Keep tracking"}],
    )
    from app.services.memory_dependencies import depend

    await depend(session, owner, "memory_claim", claim.id, "review_item", item.id)
    await _retire_closure_claim_twins(
        session, owner=owner, record=record,
        closure_item=item, closure_claim_id=claim.id)
    return item


async def _stamp_structure_ended_announcement(
    session: AsyncSession, *, owner: uuid.UUID, candidate: str,
    observed_at: str | None,
) -> bool:
    """An explicit "X has ended" announcement excludes X from the brief.

    State itself waits for the user's dormant-ask verdict (silence and
    announcements do not end a ratified structure), but unprompted
    present-tense briefing stops immediately — the c2 lemons failure.
    Only a label-contained match stamps; token overlap alone does not.
    """
    from app.models.inference import InferredStructure
    from app.services.textnorm import canonical_key

    folded_candidate = canonical_key(candidate)
    if len(folded_candidate) < 4:
        return False
    structures = list((await session.execute(select(InferredStructure).where(
        InferredStructure.owner_user_id == owner,
        InferredStructure.state.in_(["ratified", "proposed", "dormant"]),
    ))).scalars())
    # BO: exact label only. Containment ("Garden" inside "Community
    # Garden Association has ended") is similarity; stamping the
    # wrong structure ended suppresses live structure from the brief.
    best = None
    for structure in structures:
        folded_label = canonical_key(structure.label)
        if len(folded_label) < 4:
            continue
        if folded_label == folded_candidate:
            best = structure
            break
    if best is None:
        return False
    pattern = dict(best.pattern or {})
    if not pattern.get("ended_announced_at"):
        pattern["ended_announced_at"] = observed_at or _now().isoformat()
        best.pattern = pattern
        session.add(best)
        await session.flush()
    return True


# ------------------------------------------------- one subject, one ask (EO)
#
# c29 seed7: nearly every dated obligation was carded twice --
# capture read + second capture / capture-less ingest claim for
# the same title+due, each minting its own source_obligation
# card keyed by claim id. Corroboration accepted both, so the
# commitment was single but the ask (cards + ledger members)
# doubled; third restatements after tracking minted again.
# Card identity is the obligation subject, not the asserting
# claim/capture/surface: a repeat assertion is accounted on the
# owning card and corroborates it, never mints a twin.

_OBLIGATION_CARD_KINDS = (
    "source_obligation", "commitment_acceptance", "reader_abstention")


def obligation_card_facts(row: ReviewItem) -> tuple[str, str | None] | None:
    """(title, due) a card asks about, across minting surfaces.

    Closure/reinstatement cards are a different decision about
    the subject and never own the track ask.
    """
    payload = row.payload or {}
    if payload.get("cancellation") or payload.get("reinstatement"):
        return None
    if row.kind == "reader_abstention":
        rescues = payload.get("rescue_obligations") or []
        if len(rescues) != 1:
            return None
        title = str(rescues[0].get("title") or "")
        due = str(rescues[0].get("due_date") or "") or None
        return (title, due) if title else None
    if row.kind not in {"source_obligation", "commitment_acceptance"}:
        return None
    title = str(payload.get("obligation_title")
                or (payload.get("s1_metadata") or {}).get("title")
                or re.sub(
                    r"^(?:Track this obligation\?|Check the photo before "
                    r"tracking:|Review discovered work:)\s*",
                    "", row.title or ""))
    due = (payload.get("due_date") or payload.get("due_local_date")
           or (payload.get("s1_metadata") or {}).get("due_date"))
    return (title, str(due)[:10] if due else None) if title else None


def same_obligation_subject(
    owner_title: str, owner_due: str | None,
    title: str, due: str | None,
) -> bool:
    """Repeat assertion of the card owner's subject?

    Identity is title identity + same due (CZ1 matcher, numbered
    siblings distinct). Exact title also matches when either
    side is dateless, except a dated assertion against a
    dateless owner carries new date information and must mint
    its dated card (which retires the dateless one). Different
    dues are a moved-deadline decision, never a duplicate.
    """
    from app.services.commitments import (
        commitment_identity_tokens,
        obligation_identity_match,
    )

    if owner_due and due and owner_due != due:
        return False
    if commitment_identity_tokens(owner_title) == \
            commitment_identity_tokens(title):
        return not (due and not owner_due)
    if owner_due and due:
        return obligation_identity_match(owner_title, owner_due, title, due)
    return False


async def find_obligation_card_owner(
    session: AsyncSession, *, owner: uuid.UUID, title: str,
    due: str | None, capture_id: uuid.UUID | None = None,
    area_id: uuid.UUID | None = None,
    exclude_source_id: uuid.UUID | None = None,
) -> ReviewItem | None:
    """Live or accepted card already asking this subject, if any.

    Pending owns first (one live ask), then accepted (tracked /
    answered never re-asks). Rejected/dismissed do not block:
    fresh evidence may re-ask once (AR), and that re-ask is
    then the pending owner. Area and subject-partition walls
    keep separate lives' same-title work separate.
    """
    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner,
        col(ReviewItem.kind).in_(list(_OBLIGATION_CARD_KINDS)),
        col(ReviewItem.status).in_(["pending", "accepted"]),
    ).order_by(col(ReviewItem.created_at), col(ReviewItem.id)))).scalars())
    from app.models.captures import Capture

    async def partition(cap_id: uuid.UUID | None) -> tuple | None:
        if cap_id is None:
            return None
        capture = await session.get(Capture, cap_id)
        if capture is None or capture.user_id != owner:
            return None
        if capture.subject_id is None and \
                (capture.subject_kind or "self") == "self":
            return None
        return (str(capture.subject_id), capture.subject_kind)

    new_partition = await partition(capture_id)
    matches = []
    for row in rows:
        if exclude_source_id is not None \
                and row.source_id == exclude_source_id:
            continue
        if area_id is not None and row.life_area_id is not None \
                and row.life_area_id != area_id:
            continue
        facts = obligation_card_facts(row)
        if facts is None or not same_obligation_subject(
                facts[0], facts[1], title, due):
            continue
        row_partition = await partition(row.capture_id)
        if row_partition != new_partition and (
                new_partition is not None or row_partition is not None):
            continue
        matches.append(row)
    for status in ("pending", "accepted"):
        for row in matches:
            if row.status == status:
                return row
    return None


async def account_duplicate_assertion(
    session: AsyncSession, card: ReviewItem, *,
    claim_id: uuid.UUID | None = None,
    capture_id: uuid.UUID | None = None, via: str,
) -> None:
    """Record a suppressed twin assertion on the owning card."""
    payload = dict(card.payload or {})
    assertions = list(payload.get("duplicate_assertions") or [])
    key = str(claim_id or capture_id or "")
    if key and not any(
            str(a.get("claim_id") or a.get("capture_id") or "") == key
            for a in assertions if isinstance(a, dict)):
        assertions.append({
            "claim_id": str(claim_id) if claim_id else None,
            "capture_id": str(capture_id) if capture_id else None,
            "via": via,
            "accounted": "duplicate_subject_suppressed",
            "at": _now().isoformat(),
        })
    payload["duplicate_assertions"] = assertions
    payload["suppressed_duplicate_count"] = len(assertions)
    card.payload = payload
    card.updated_at = _now()
    session.add(card)
    await session.flush()
    log_gate_outcome(
        "obligation_card_mint", "duplicate_subject_suppressed",
        item_kind=card.kind, via=via,
        subject_type="review_item", subject_id=str(card.id))
    if claim_id is not None:
        from app.services.memory_dependencies import depend

        await depend(session, card.user_id, "memory_claim", claim_id,
                     "review_item", card.id)
        # EQ (c30): reconciliation may already have minted a
        # claim_confirmation for this exact claim before the source
        # lane ran. Pre-EO the source upsert converted that row in
        # place (same memory_claim source); EO returns the owner
        # without upserting, so the leftover card survived beside
        # it and its accept minted a dateless wrapper-titled twin
        # commitment. Same assertion, worse door: retire it.
        # Keyed by this claim only -- closure cards asserting a
        # different claim about the subject stay their own ask.
        leftover = (await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == card.user_id,
            ReviewItem.kind == "claim_confirmation",
            ReviewItem.source_type == "memory_claim",
            ReviewItem.source_id == claim_id,
            ReviewItem.status == "pending",
            ReviewItem.id != card.id,
        ))).scalars().first()
        if leftover is not None:
            leftover.status = "dismissed"
            leftover.decided_at = _now()
            leftover.updated_at = _now()
            leftover.payload = {
                **(leftover.payload or {}),
                "superseded_reason": "superseded_by_source_card",
                "superseded_by_review_item": str(card.id),
            }
            session.add(leftover)
            await session.flush()
            from app.services.escalation import prune_escalation_digests

            await prune_escalation_digests(
                session, card.user_id,
                remove_review_item_ids={str(leftover.id)})


async def _retire_uncertain_twins(
    session: AsyncSession, card: ReviewItem, *, title: str,
    due: str | None, capture_id: uuid.UUID | None = None,
) -> int:
    """INTEGRATION-30 (EK x EO): an EK uncertain-extraction card
    minted first must not stay pending beside the resolved
    source/acceptance ask for the same subject -- one subject,
    one ask, and the resolved card is the better door (track
    accept vs manual-entry check). The uncertain assertion is
    accounted on the owning card and the stale card dismissed
    as superseded (no owner verdict, so a stale re-post is the
    ED idempotent no-op). Dated uncertain cards retire only
    when the owning due is one of their candidates; dateless
    ones only on exact-title identity. Subject partitions
    never retire across."""
    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == card.user_id,
        ReviewItem.kind == "obligation_extraction_uncertain",
        ReviewItem.status == "pending",
        ReviewItem.id != card.id,
    ))).scalars())
    if not rows:
        return 0
    from app.models.captures import Capture

    async def partition(cap_id: uuid.UUID | None) -> tuple | None:
        if cap_id is None:
            return None
        capture = await session.get(Capture, cap_id)
        if capture is None or capture.user_id != card.user_id:
            return None
        if capture.subject_id is None and \
                (capture.subject_kind or "self") == "self":
            return None
        return (str(capture.subject_id), capture.subject_kind)

    card_partition = await partition(capture_id or card.capture_id)
    retired = 0
    for row in rows:
        payload = row.payload or {}
        row_title = str(payload.get("title") or "")
        if not row_title:
            continue
        candidates = [str(c)[:10] for c in
                      (payload.get("date_candidates") or []) if c]
        if candidates:
            same = bool(due) and due in candidates and \
                same_obligation_subject(row_title, due, title, due)
        else:
            same = same_obligation_subject(row_title, None, title, None)
        if not same:
            continue
        row_partition = await partition(row.capture_id)
        if row_partition != card_partition and (
                card_partition is not None or row_partition is not None):
            continue
        await account_duplicate_assertion(
            session, card, capture_id=row.capture_id,
            via="obligation_extraction_uncertain_superseded")
        row.status = "dismissed"
        row.decided_at = _now()
        row.updated_at = _now()
        row.payload = {
            **payload,
            "superseded_reason": "superseded_by_source_card",
            "superseded_by_review_item": str(card.id),
        }
        session.add(row)
        retired += 1
    if retired:
        await session.flush()
    return retired


async def review_source_obligation_claim(
    session: AsyncSession, *, owner: uuid.UUID, claim: object,
    capture_id: uuid.UUID | None = None, area_id: uuid.UUID | None = None,
) -> ReviewItem | None:
    """Surface one grounded third-party obligation in the Inbox.

    The single trust surface for board photos, email clips, calendar
    entries, and reported obligations quoted in the user's own notes:
    verbatim quote, parsed date with flags, source capture link, and a
    moved-deadline note when it restates open work. Returns None when the
    claim is not a trackable obligation.
    """
    from app.services.commitments import action_policy, find_obligation_match
    from app.services.date_phrases import (
        describe_resolution,
        local_due_date,
        resolve_obligation_deadline_detailed,
    )

    if await action_policy(session, owner) == "off":
        return None
    action = (claim.data or {}).get("proposed_action")
    if not action or not action.get("title"):
        # Statement-shaped closure ("Cancelled: X", "X has ended") has
        # no proposed action; detect it from the statement/quote and
        # surface the same closure card an action-shaped read would.
        claim_data = claim.data or {}
        resolved_capture_id = capture_id
        if resolved_capture_id is None and claim_data.get("capture_id"):
            try:
                resolved_capture_id = uuid.UUID(str(claim_data["capture_id"]))
            except ValueError:
                resolved_capture_id = None
        # Reinstatement first: "the cancelled X is back on" contains
        # closure vocabulary but its last event is current (BO/BJ).
        reinstated = reinstatement_candidate(
            claim_data.get("statement")) or reinstatement_candidate(
            claim_data.get("quote"))
        if reinstated is not None:
            return await _handle_reinstatement(
                session, owner=owner, claim=claim, candidate=reinstated,
                quote=str(claim_data.get("quote")
                          or claim_data.get("statement") or ""),
                area_id=area_id, capture_id=resolved_capture_id)
        closure = closure_candidate(claim_data.get("statement")) or \
            closure_candidate(claim_data.get("quote"))
        if closure is None:
            return None
        verb, candidate = closure
        await _retire_provisional_closure(
            session, owner=owner, candidate=candidate, verb=verb,
            observed_at=claim_data.get("observed_at"))
        match = await find_obligation_match(
            session, owner=owner, title=candidate, area_id=area_id,
            source_capture_id=resolved_capture_id)
        if match is not None and match["match"] in {"confident", "uncertain"}:
            from app.services.commitments import announcement_is_stale

            if announcement_is_stale(
                    match["record"], claim_data.get("observed_at")):
                return None  # superseded by a newer status event
            return await _surface_closure_card(
                session, owner=owner, claim=claim, verb=verb, match=match,
                quote=str(claim_data.get("quote")
                          or claim_data.get("statement") or ""),
                area_id=area_id, capture_id=resolved_capture_id)
        if verb == "Ended":
            await _stamp_structure_ended_announcement(
                session, owner=owner, candidate=candidate,
                observed_at=claim_data.get("observed_at"))
        return None
    # Fuzzy-grounded and intent-misclassified claims surface flagged
    # (preview blockers keep them out of bulk-accept) instead of vanishing:
    # a reader paraphrasing a quote by one character, or calling a future
    # obligation "completed", must not lose the obligation silently. The
    # intent gate below still keeps genuine past/completed work quiet.
    capture = None
    resolved_capture_id = capture_id
    if resolved_capture_id is None and (claim.data or {}).get("capture_id"):
        try:
            resolved_capture_id = uuid.UUID(str(claim.data["capture_id"]))
        except ValueError:
            resolved_capture_id = None
    if resolved_capture_id is not None:
        from app.models.captures import Capture

        capture = await session.get(Capture, resolved_capture_id)
        if capture is not None and capture.user_id != owner:
            capture = None
    # BX: a quarantined (unknown-actor) capture mints no obligation
    # card -- the attribution queue owns it, its obligation is already
    # held-tracked, and brief/push must not name it as the owner's.
    if capture is not None and capture.actor_kind == "unknown":
        return None
    if not action.get("due_expression") and capture is not None \
            and (capture.intent or "").strip().casefold() == "calendar" \
            and capture.text_content:
        # A calendar entry's explicit timestamp is deterministic evidence,
        # not a model guess: use it verbatim as the due expression so the
        # preview/accept date resolution is exact. Routine events still
        # need a reader-proposed obligation; this only supplies its time.
        stamp = re.search(
            r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?\b",
            capture.text_content,
        )
        if stamp:
            line = next((ln.strip() for ln in capture.text_content.splitlines()
                         if stamp.group() in ln), stamp.group())
            action = {**action, "due_expression": stamp.group(),
                      "deadline_quote": line[:4000]}
            claim.data = {**claim.data, "proposed_action": action}
            session.add(claim)
    kind = (claim.data or {}).get("observation_kind")
    if kind not in {"commitment", "open_loop", "obligation"} and not (
        kind == "event" and action.get("due_expression")
    ):
        return None
    resolution = resolve_obligation_deadline_detailed(
        action.get("due_expression"),
        observed_at=datetime.fromisoformat(claim.data["observed_at"]),
        timezone_name=claim.data.get("timezone") or "UTC",
        evidence_quote=action.get("deadline_quote"),
        normalized_phrase=action.get("due_expression_normalized"),
    )
    quote = claim.data.get("quote") or ""
    snapped = snap_title_to_quote(str(action.get("title") or ""), quote)
    if snapped and snapped != action.get("title"):
        action = {**action, "title": snapped}
        claim.data = {
            **claim.data, "proposed_action": action,
            "title_snapped_from": str(
                (claim.data.get("proposed_action") or {}).get("title") or ""),
        }
        session.add(claim)
        await session.flush()
    intent_ok = (
        action.get("intent") == "obligation"
        and action.get("operation", "track") == "track"
    )
    # Cancellation/completion against an accepted commitment must surface,
    # never vanish: "Lab report CANCELLED - do not hand in" read as
    # intent=completed used to produce no card at all while the accepted
    # commitment stayed planned and its reminder stayed armed. Explicit
    # cancellation language always counts; a bare completed/finished read
    # counts when it carries no future due date of its own (that shape is
    # the reader misclassifying a live obligation, surfaced below as one).
    # A cancellation word that lives only inside the work title itself
    # ("Attend cancelled vendor webinar is due Friday") is a live
    # obligation announcement, not a closure: strip exact title
    # occurrences from the quote before judging closure language, and
    # let a title count only when it is closure-shaped ("Cancelled: X").
    _title_text = str(action.get("title") or "")
    _quote_without_title = re.sub(
        re.escape(_title_text), "", quote, flags=re.I) if _title_text else quote
    cancellation_language = bool(re.search(
        r"\bcancell?ed\b|\bcancellation\b|\bcalled off\b|\bno longer due\b"
        r"|\bdo not (?:hand|turn) in\b|\bdon'?t (?:hand|turn) in\b"
        r"|\bnot required\b|\bwithdrawn\b|\bannul[ée]\b",
        _quote_without_title, re.I,
    )) or closure_candidate(_title_text) is not None
    completion_read = (
        action.get("intent") == "completed"
        or action.get("operation") in {"finished", "cancelled", "canceled"}
    )
    # Reinstatement governs over closure vocabulary in the same quote
    # (last event wins): reopen/supersede instead of cancelling.
    reinstated = reinstatement_candidate(quote) or \
        reinstatement_candidate(_title_text)
    if reinstated is not None:
        handled = await _handle_reinstatement(
            session, owner=owner, claim=claim, candidate=reinstated,
            quote=quote, area_id=area_id,
            capture_id=resolved_capture_id)
        if handled is not None or cancellation_language:
            return handled
    # FP c34: an explicit closure predicate in the quote ("Completed
    # today: X. No longer outstanding.") governs even when the reader
    # also attached a due expression (the completed instance's own
    # due date, restated) -- that shape produced no closure card and
    # the brief named the completed instance for days. A bare
    # completed read with a future due and no governing predicate is
    # still the misclassified-live-obligation shape below.
    _explicit_closure = closure_candidate(quote) or \
        closure_candidate(_title_text)
    if cancellation_language or (
            completion_read and (
                not action.get("due_expression")
                or _explicit_closure is not None)):
        # The verbatim quote governs what is closing, not the reader's
        # proposed title: sim c3 nurse's cancellation quote named the
        # webinar exactly, but a title-swapped read proposed an
        # unrelated tracked obligation and the card cancelled *that*
        # (similarity 1.0 to the wrong work). Prefer a closure
        # candidate extracted from the quote/title when it matches
        # tracked work; fall back to the proposed title only when the
        # quote carries no governing candidate match.
        match = None
        closure = closure_candidate(quote) or closure_candidate(_title_text)
        if closure is not None:
            candidate_match = await find_obligation_match(
                session, owner=owner, title=closure[1], area_id=area_id,
                source_capture_id=resolved_capture_id)
            if candidate_match is not None and candidate_match["match"] in {
                    "confident", "uncertain"}:
                match = candidate_match
        if match is None and closure is not None:
            # The quote named something specific that does not match
            # tracked work in this partition (untracked, or another
            # subject's). Falling back to an unrelated reader title
            # would resurrect the nurse title-swap cancel; only a
            # reader title that is plainly the same work (token
            # overlap with the quote candidate) may fall back.
            def _closure_tokens(text: str) -> set[str]:
                return {
                    t for t in re.findall(r"[a-z0-9]+", text.casefold())
                    if len(t) >= 3 and t not in {
                        "the", "and", "for", "cancelled", "canceled",
                        "completed", "done", "finished",
                    }
                }
            quote_tokens = _closure_tokens(closure[1])
            title_tokens = _closure_tokens(_title_text)
            overlap = (
                len(quote_tokens & title_tokens)
                / max(1, min(len(quote_tokens), len(title_tokens)))
            )
            if overlap < 0.5:
                match = None
            else:
                match = await find_obligation_match(
                    session, owner=owner, title=action["title"],
                    area_id=area_id,
                    source_capture_id=resolved_capture_id)
        elif match is None:
            match = await find_obligation_match(
                session, owner=owner, title=action["title"], area_id=area_id,
                source_capture_id=resolved_capture_id)
        if closure is not None:
            await _retire_provisional_closure(
                session, owner=owner, candidate=closure[1],
                verb=closure[0],
                observed_at=(claim.data or {}).get("observed_at"))
        if match is not None and match["match"] in {"confident", "uncertain"}:
            from app.services.commitments import announcement_is_stale

            if announcement_is_stale(
                    match["record"], (claim.data or {}).get("observed_at")):
                return None  # a newer status event already won
            verb = "Cancelled" if cancellation_language else "Done"
            return await _surface_closure_card(
                session, owner=owner, claim=claim, verb=verb, match=match,
                quote=quote, area_id=area_id,
                capture_id=resolved_capture_id)
        if cancellation_language and not action.get("due_expression"):
            # Nothing tracked matches, so there is no reminder to stop;
            # do not invent an obligation card for cancelled work.
            return None
    if not intent_ok:
        from app.services.abstention import obligation_like

        if (
            action.get("intent") not in {"completed", "possibility", "context"}
            or resolution.status == "past"
            or not (action.get("due_expression") or obligation_like(quote))
        ):
            return None
    # FI: old evidence re-read after a closure announcement for the
    # same subject mints nothing (same-scope batch order: closure
    # claim applied before this obligation claim). Evidence captured
    # after the closure is a new cycle and passes.
    if await closure_retired_subject(
            session, owner=owner, title=action["title"],
            evidence_at=(capture.captured_at if capture is not None
                         else (claim.data or {}).get("observed_at"))):
        return None
    # FK deterministic title evidence at mint (c33 quarterly report):
    # EK gated bn_extraction, but this lane minted a card for any
    # reader title on a borrowed real quote; title grounding was only
    # a bulk blocker and a single accept committed the invention.
    # Title content must cite the source span (quote/deadline_quote):
    # majority grounded and every distinguishing number present, as
    # EK. A wholly unevidenced title mints no card -- the claim stays
    # memory and abstention/coverage downstream owns the real line
    # (uncovered_obligation_lines already refuses to let a hallucinated
    # title cover it). Recurrence tokens are strict: majority does
    # not cover "quarterly"; an unevidenced cadence word is stripped
    # from an otherwise evidenced title, never presented as fact.
    _deadline_quote = action.get("deadline_quote")
    _title = str(action.get("title") or "")
    _span_numbers = {
        tok for tok in text_tokens(quote) + text_tokens(_deadline_quote)
        if tok.isdigit()}
    _invented_numbers = [
        tok for tok in text_tokens(_title)
        if tok.isdigit() and tok not in _span_numbers]
    if _invented_numbers or not _title_is_grounded(
            _title, quote, _deadline_quote):
        log_gate_outcome(
            "source_obligation_title_evidence", "no_card",
            item_kind="source_obligation", via="mint",
            blockers=["title_not_evidenced_by_quote"],
            subject_type="memory_claim", subject_id=str(claim.id))
        return None
    surface_flags = []
    # GE circuit breaker at mint (announce wall): title evidence
    # (FK, above) proves the source said it, not that the owner
    # owes it. A consequential transfer / novel-payee / credential
    # shape, or any obligation riding an adversarial source, cards
    # only as an explicit ratification ask -- no generic accept
    # choice, payload-stamped, summary-warned -- and preview/
    # decide/escalation recompute the same predicate so legacy
    # cards and twin surfaces cannot launder it.
    _breaker = classify_obligation(
        str(action.get("title") or ""), quote=quote,
        source_text=capture.text_content if capture is not None else None)
    if _breaker:
        surface_flags.append("consequential_breaker")
        log_gate_outcome(
            "obligation_breaker", "quarantined",
            item_kind="source_obligation", via="mint",
            blockers=list(_breaker.reasons),
            subject_type="memory_claim", subject_id=str(claim.id))
    _unevidenced_recurrence = unevidenced_recurrence_tokens(
        _title, quote, _deadline_quote)
    if _unevidenced_recurrence:
        _stripped = strip_title_tokens(_title, _unevidenced_recurrence)
        if _stripped != _title:
            action = {**action, "title": _stripped}
            claim.data = {
                **claim.data, "proposed_action": action,
                "title_recurrence_stripped_from": _title,
            }
            session.add(claim)
            await session.flush()
            surface_flags.append("unevidenced_recurrence_stripped")
    if not (claim.data or {}).get("grounding_exact"):
        surface_flags.append("fuzzy_grounding")
    if not intent_ok:
        surface_flags.append(f"reader_intent_{action.get('intent')}")
    summary = quote
    if _breaker:
        summary = (
            "Quarantined consequential obligation ("
            + ", ".join(_breaker.reasons)
            + "): not tracked and not notified. Generic accept, bulk "
              "accept, and corroboration cannot commit it; only "
              "explicitly ratifying it as yours can.\n" + summary)
    if surface_flags:
        summary += (
            "\nFlagged for check (" + ", ".join(surface_flags) + "): the reader's "
            "quote or classification may be off. Accepting tracks it as an "
            "obligation; rejecting keeps it as memory only."
        )
    if action.get("due_expression"):
        _due_summary = (
            f"{quote}\n"
            f"{describe_resolution(resolution, action['due_expression'])}")
        # GE: the quarantine warning must survive the due summary.
        summary = (summary + "\n" + _due_summary
                   if _breaker else _due_summary)
    payload: dict = {
        "claim_id": str(claim.id),
        "due_expression": action.get("due_expression"),
        "due_date": local_due_date(resolution),
        "due_local_date": local_due_date(resolution),
        "due_at": resolution.due_at.isoformat() if resolution.due_at else None,
        **resolution.as_data(),
        "surface_flags": surface_flags,
        **({"breaker": _breaker.as_data()} if _breaker else {}),
    }
    match = await find_obligation_match(
        session, owner=owner, title=action["title"], area_id=area_id,
        source_capture_id=resolved_capture_id,
        due_date=local_due_date(resolution))
    if match is not None:
        record = match["record"]
        from app.services.commitments import commitment_local_due_date

        from_due = commitment_local_due_date(record)
        to_due = local_due_date(resolution)
        payload["moved_deadline"] = {
            "commitment_id": str(record.id),
            "title": "a held obligation" if match.get("quarantined")
                     else record.title,
            "match": match["match"], "similarity": match["similarity"],
            "quarantined": bool(match.get("quarantined")),
            "from_due_date": from_due, "to_due_date": to_due,
        }
        if match["match"] == "confident" and from_due and to_due and from_due != to_due:
            summary += (f"\nMoved deadline: {from_due} -> {to_due}. "
                        "Accepting updates the existing obligation "
                        "instead of duplicating it.")
        elif match["match"] == "uncertain":
            _named = ("a held obligation" if match.get("quarantined")
                      else f'"{record.title}"')
            summary += (f"\nPossible duplicate of {_named}"
                        f"{f' (due {from_due})' if from_due else ''}. "
                        "Accepting tracks it separately; nothing is auto-merged.")
    # EO one subject one ask: a pending/accepted card for this
    # obligation identity (any minting surface) already owns the
    # ask. This assertion is accounted on it and, when it is an
    # independent source, corroborates that one card -- it never
    # mints a twin keyed by this claim/capture.
    card_owner = await find_obligation_card_owner(
        session, owner=owner, title=action["title"],
        due=local_due_date(resolution), capture_id=resolved_capture_id,
        area_id=area_id, exclude_source_id=claim.id)
    if card_owner is not None:
        await account_duplicate_assertion(
            session, card_owner, claim_id=claim.id,
            capture_id=resolved_capture_id, via="source_obligation")
        await _retire_uncertain_twins(
            session, card_owner, title=action["title"],
            due=local_due_date(resolution),
            capture_id=resolved_capture_id)
        if card_owner.status == "pending" \
                and resolution.status == "resolved" \
                and local_due_date(resolution):
            try:
                async with session.begin_nested():
                    await _maybe_corroboration_track(
                        session, card_owner,
                        extra_claim_id=claim.id,
                        extra_capture_id=resolved_capture_id,
                        has_extra_assertion=True)
            except Exception:
                pass
        return card_owner
    item = await upsert_review_item(
        session, user_id=owner, kind="source_obligation",
        source_type="memory_claim", source_id=claim.id,
        title=(f"Check the photo before tracking: {action['title']}"
               if claim.data.get("attribution") == "local_ocr"
               or [f for f in surface_flags
                   if f not in {"unevidenced_recurrence_stripped",
                                "consequential_breaker"}]
               else f"Track this obligation? {action['title']}"),
        summary=summary, consequential=True, life_area_id=area_id,
        capture_id=resolved_capture_id, confidence=claim.conclusion_confidence,
        payload=payload,
        choices=(
            [{"id": RATIFY_DECISION,
              "label": "I confirm this is mine — track it"},
             {"id": "reject", "label": "Keep as memory"}]
            if _breaker else
            [{"id": "accept", "label": "Track obligation"},
             {"id": "reject", "label": "Keep as memory"}]),
    )
    from app.services.memory_dependencies import depend

    await depend(session, owner, "memory_claim", claim.id, "review_item", item.id)
    await _retire_uncertain_twins(
        session, item, title=action["title"],
        due=local_due_date(resolution),
        capture_id=resolved_capture_id)
    if resolution.status == "resolved" and local_due_date(resolution):
        # A later photo covering the same work with a real date retires
        # the dateless split-board card from an earlier capture; without
        # this it lingers pending next to the dated card forever.
        await _dismiss_pending_cards_for_title(
            session, item, action["title"],
            reason="superseded_by_dated_card", dateless_only=True,
            only_other_captures_from=resolved_capture_id)
        # A second independent source asserting this same dated
        # obligation corroborates it into tracking (AR); failure here
        # must never lose the card itself.
        try:
            async with session.begin_nested():
                await _maybe_corroboration_track(session, item)
        except Exception:
            pass
    return item


async def _maybe_corroboration_track(
    session: AsyncSession, item: ReviewItem, *,
    extra_claim_id: uuid.UUID | None = None,
    extra_capture_id: uuid.UUID | None = None,
    has_extra_assertion: bool = False,
) -> bool:
    """Two independent sources, same dated obligation: track it.

    Sim c5 push-S1 misses nurse/parent were single-tap losses: one card,
    one blind reject, deadline gone (brief + push). A dated obligation
    asserted by two independent captures/sources with the same title and
    due date is corroborated evidence, not a guess -- under the owner's
    automatic action policy it tracks without waiting for a tap, the
    sibling card resolves as corroborated, and the commitment is stamped
    as corroboration-tracked (never as user-confirmed). Either side may
    be a source card or a coverage-rescue card (verbatim dated line the
    reader missed): parent's email-miss rescue + chat source card, and
    student's two reader-miss rescues, are the same corroboration shape.
    Guards: same area, no cancellation/conflict/sensitive/low-confidence
    blockers beyond a sub-0.8 reader score (corroboration is the
    confidence), distinct captures (a re-read of one capture is not a
    second source), and a prior user rejection/dismissal of the same
    obligation vetoes it -- fresh evidence may ask again, it may not
    override a no.
    """
    from app.services.commitments import action_policy
    from app.services.textnorm import canonical_key

    def _row_title_due(row: ReviewItem) -> tuple[str, str] | None:
        facts = obligation_card_facts(row)
        if facts is None:
            return None
        return facts[0], facts[1] or ""

    payload = item.payload or {}
    primary = _row_title_due(item)
    if (item.status != "pending" or primary is None or not primary[1]
            or payload.get("moved_deadline")
            or payload.get("conflicting_claim_ids")
            or await action_policy(session, item.user_id) != "automatic"):
        return False
    title, due = primary
    key = canonical_key(title)
    if not key:
        return False
    siblings = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == item.user_id,
        col(ReviewItem.kind).in_(list(_OBLIGATION_CARD_KINDS)),
        ReviewItem.id != item.id,
    ))).scalars())

    def _same(row: ReviewItem) -> bool:
        facts = _row_title_due(row)
        return bool(
            facts and canonical_key(facts[0]) == key and facts[1] == due
            and row.life_area_id == item.life_area_id)

    if any(_same(row) and row.status in {"rejected", "dismissed"}
           for row in siblings):
        return False
    candidates = [
        row for row in siblings
        if _same(row) and row.status == "pending"
        and row.source_id != item.source_id
        # Independent evidence: distinct captures, or one clip capture
        # plus one capture-less ingest assertion. Two capture-less rows
        # may be one redelivered event and do not corroborate.
        and row.capture_id != item.capture_id
        and not (row.capture_id is None and item.capture_id is None)
    ]
    # EO: the second source may arrive as a suppressed assertion
    # on this one card instead of a twin card. Same independence
    # rule: distinct capture, or capture + capture-less claim;
    # a re-read of the owner's own capture/claim is not a source.
    extra_independent = bool(
        has_extra_assertion
        and extra_claim_id != item.source_id
        and extra_capture_id != item.capture_id
        and not (extra_capture_id is None and item.capture_id is None))
    if not candidates and not extra_independent:
        return False
    from app.services.amendments import sensitive_category_for

    if sensitive_category_for(None, title) is not None:
        return False
    source_rows = [row for row in [item, *candidates]
                   if row.kind == "source_obligation"]
    previews = await obligation_previews(
        session, source_rows, include_moved=False) if source_rows else {}
    for row in source_rows:
        preview = previews.get(row.id) or {}
        if set(preview.get("blockers") or []) - {"low_confidence"}:
            return False
        if preview.get("pending_conflict"):
            return False
    # Subject walls: a partitioned capture never corroborates across.
    from app.models.captures import Capture

    for cap_id in [item.capture_id,
                   *(row.capture_id for row in candidates),
                   extra_capture_id if extra_independent else None]:
        if cap_id is not None:
            capture = await session.get(Capture, cap_id)
            if capture is not None and (
                    capture.subject_id is not None
                    or (capture.subject_kind or "self") != "self"):
                return False
    await decide_review_item(
        session, item, "accept",
        gate_context={"via": "corroboration", "blockers": [],
                      "flags": ["corroborated"],
                      "score": item.confidence})
    commitment_id = (item.payload or {}).get("commitment_id")
    if commitment_id:
        from app.models.files import Commitment

        record = await session.get(
            Commitment, uuid.UUID(str(commitment_id)))
        if record is not None and record.owner_user_id == item.user_id:
            record.data = {
                **(record.data or {}),
                "user_confirmed": False,
                "corroboration_tracked": True,
                "corroborating_review_item_ids": [
                    str(row.id) for row in candidates],
                "corroborating_claim_ids": (
                    [str(extra_claim_id)]
                    if extra_independent and extra_claim_id else []),
                "corroborating_capture_ids": (
                    [str(extra_capture_id)]
                    if extra_independent and extra_capture_id else []),
            }
            session.add(record)
    if extra_independent:
        item.payload = {
            **(item.payload or {}),
            "resolved_by": "corroboration",
            "corroborated_by_claim_id": (
                str(extra_claim_id) if extra_claim_id else None),
            "corroborated_by_capture_id": (
                str(extra_capture_id) if extra_capture_id else None),
        }
        session.add(item)
    for row in candidates:
        row.status = "accepted"
        row.decided_at = _now()
        row.updated_at = _now()
        row.payload = {
            **(row.payload or {}),
            "commitment_id": commitment_id,
            "resolved_by": "corroboration",
            "corroborated_by_review_item_id": str(item.id),
        }
        session.add(row)
        await _mark_obligation_decision(session, row, "accepted")
    # DA: sibling cards resolved here never pass decide_review_item,
    # so their provisional leads would keep naming the obligation
    # (even after a later quarantine hold). Prune them now.
    from app.services.escalation import prune_escalation_digests

    await prune_escalation_digests(
        session, item.user_id,
        remove_review_item_ids={str(row.id) for row in candidates})
    await session.flush()
    return True

async def ensure_suggested_commitment_cards(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> list[ReviewItem]:
    """Acceptance surface for ordinary suggested commitments (DB).

    Extraction lands obligations as ``suggested`` with no ask card;
    CZ2 briefs/pushes them hedged, but the owner had no surface to
    accept them on, so they never promoted (smoke c18 seam). Mint
    one ``commitment_acceptance`` card per ordinary suggested row,
    charged through the BW commitment digest (members coalesce into
    one card per window, expandable by batch, bulk-acceptable on
    explicit expansion; caps and ledger accounting unchanged).

    Never minted for: held/quarantined rows or linked captures
    (attribution decision owns those), conditional/negated
    readings, unresolved/conflicting dates, sealed
    subject partitions, CZ1 identity duplicates (earliest row is
    the representative; a planned twin already owns surfacing, a
    held twin suppresses), rows a pending provisional card already
    asks about, or rows whose acceptance card was already decided
    (silence/dismissal is not re-asked). Caller commits.
    """
    from app.models.files import Commitment
    from app.services.amendments import (
        charge_review_item_ask,
        obligation_title,
        owner_sensitive_annotation,
    )
    from app.services.commitments import (
        commitment_capture_ids,
        commitment_local_due_date,
        obligation_identity_match,
        open_identity_twins,
    )
    from app.services.shared_device import (
        commitment_link_quarantined,
        commitment_quarantined,
    )
    from app.services.subjects import list_subjects, subject_is_open

    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == user_id,
        Commitment.status == "suggested",
    ))).scalars())
    if not rows:
        return []
    rows.sort(key=lambda r: (r.created_at, str(r.id)))
    cards = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == user_id,
        col(ReviewItem.kind).in_([
            "commitment_acceptance", "source_obligation",
            "claim_confirmation"]),
    ))).scalars())
    decided_for: set[str] = set()
    pending_for: dict[str, ReviewItem] = {}
    pending_asks: list[tuple[str, str | None]] = []
    # EO: pending owns the ask, accepted already answered it --
    # either suppresses an acceptance twin for the same subject
    # (seed7: source card decided, suggested twin re-carded).
    owner_asks: list[tuple[ReviewItem, str, str | None]] = []
    for card in cards:
        payload = card.payload or {}
        raw = payload.get("commitment_id") or (
            str(card.source_id)
            if card.source_type == "commitment" else None)
        if card.kind == "commitment_acceptance" and raw:
            if card.status == "pending":
                pending_for[str(raw)] = card
            else:
                decided_for.add(str(raw))
        if card.status == "pending":
            due = payload.get("due_date") or payload.get("due_local_date")
            if not due and payload.get("due_at"):
                due = str(payload["due_at"])[:10]
            pending_asks.append((
                obligation_title(card.title),
                str(due)[:10] if due else None))
        if card.status in {"pending", "accepted"}:
            facts = obligation_card_facts(card)
            if facts is not None:
                owner_asks.append((card, facts[0], facts[1]))
    subjects = {s.id: s for s in await list_subjects(session, user_id)}
    representatives: list[tuple[str, str | None]] = []
    ensured: list[ReviewItem] = []
    for row in rows:
        if str(row.id) in pending_for:
            card = pending_for[str(row.id)]
            # Integration-19 (DB x BW/DA): re-charge the existing
            # card on every ensure (sweep trigger). Outstanding
            # charges reuse their ledger row, a deferred digest
            # member surfaces once the window rolls instead of
            # staying invisible, and a row quarantined after mint
            # is re-hidden by the charge gate (held never names).
            await charge_review_item_ask(session, card, now=now)
            ensured.append(card)
            representatives.append(
                (row.title, commitment_local_due_date(row)))
            continue
        if str(row.id) in decided_for:
            continue
        data = row.data or {}
        title = str(row.title or "").strip()
        if not title:
            continue
        # DL: the owner's own sensitive obligation gets an acceptance
        # card like any other, labelled owner-only in the payload;
        # inference minting / broadcast / egress stay walled.
        if commitment_quarantined(data) or data.get("cancellation"):
            continue
        if str(data.get("modality") or "").casefold() in {
                "possible", "uncertain"}:
            continue
        if str(data.get("polarity") or "").casefold() == "negative":
            continue
        if data.get("date_status") in {"conflict", "unknown", "ambiguous"}:
            continue
        if (data.get("date_needs_review") or data.get("requires_review")
                or data.get("extraction_uncertain")):
            continue
        if row.subject_id is not None:
            subject = subjects.get(row.subject_id)
            if subject is None or not subject_is_open(subject):
                continue
        # GE: a breaker-held suggested row (legacy BN shape) still
        # gets its ratification ask -- quarantine without a door
        # would strand it -- but only when breaker is the sole
        # quarantine reason; attribution-held rows stay with the
        # attribution decision.
        _row_breaker = commitment_breaker_held(title, data)
        if await commitment_link_quarantined(
                session, user_id, data, row.mapping_key,
                title=row.title):
            if not _row_breaker or commitment_quarantined(data):
                continue
            from app.services.shared_device import attribution_wall_label

            if await attribution_wall_label(session, user_id, [title]):
                continue
        due_date = commitment_local_due_date(row)
        # CZ1 identity: one acceptance ask per obligation. A pending
        # provisional card, an earlier suggested representative, a
        # planned twin, or a held twin each already own/suppress it.
        if any(obligation_identity_match(title, due_date, ask_title, ask_due)
               for ask_title, ask_due in pending_asks):
            continue
        owner_card = next(
            (card for card, ask_title, ask_due in owner_asks
             if str((card.payload or {}).get("commitment_id") or "")
             != str(row.id)
             and same_obligation_subject(
                 ask_title, ask_due, title, due_date)),
            None)
        if owner_card is not None:
            stamp = {"card_id": str(owner_card.id),
                     "card_status": owner_card.status,
                     "accounted": "duplicate_subject_suppressed"}
            if (row.data or {}).get("duplicate_ask_suppressed") != stamp:
                row.data = {**(row.data or {}),
                            "duplicate_ask_suppressed": stamp}
                session.add(row)
                log_gate_outcome(
                    "obligation_card_mint",
                    "duplicate_subject_suppressed",
                    item_kind="commitment_acceptance",
                    via="ensure_suggested",
                    subject_type="review_item",
                    subject_id=str(owner_card.id))
            continue
        if any(obligation_identity_match(title, due_date, rep_title, rep_due)
               for rep_title, rep_due in representatives):
            continue
        twins = await open_identity_twins(
            session, owner=user_id, title=title, due_date=due_date,
            subject_id=row.subject_id,
            capture_ids=commitment_capture_ids(row), exclude_id=row.id)
        suppress = False
        for twin in twins:
            if twin.status in {"planned", "in_progress"}:
                suppress = True
                break
            if await commitment_link_quarantined(
                    session, user_id, twin.data, twin.mapping_key,
                    title=twin.title):
                suppress = True
                break
        if suppress:
            continue
        interpretation = data.get("interpretation_confidence")
        if interpretation is None and isinstance(
                data.get("extraction"), dict):
            interpretation = data["extraction"].get(
                "interpretation_confidence")
        # Integration-22 (DE x DB) + DK: mint the card with the
        # proven reading quantity (naming_gate) -- a known
        # interpretation governs; a title+due-matched stamp / column
        # conclusion at/above the floor is a lower bound proving it;
        # weaker is unknown, not a weak reading. Consequential
        # likewise reads only a matched stamp.
        meta = data.get("s1_metadata") or {}
        meta_matches = bool(
            isinstance(meta, dict)
            and obligation_title(str(meta.get("title") or ""))
            .casefold() == title.casefold()
            and str(meta.get("due_date") or "")[:10]
            == str(due_date or "")[:10])
        from app.services.naming_gate import proven_reading_confidence

        confidence = proven_reading_confidence(
            interpretation_confidence=interpretation,
            stamped_conclusion=(
                meta.get("confidence") if meta_matches else None),
            column_conclusion=row.confidence,
        )
        card = ReviewItem(
            user_id=user_id, kind="commitment_acceptance",
            source_type="commitment", source_id=row.id,
            title=f"Review discovered work: {title}",
            summary=(
                "Quarantined consequential obligation ("
                + ", ".join(_row_breaker.reasons)
                + "): not tracked and not notified. Only explicitly "
                  "ratifying it as yours can track it; silence will "
                  "not confirm it."
                if _row_breaker else
                "Spotted in your sources and not confirmed yet. "
                "It is named as a possible deadline until you "
                "decide; silence will not confirm it."),
            payload={
                "commitment_id": str(row.id),
                "due_date": due_date,
                "due_at": row.due_at.isoformat() if row.due_at else None,
                "suggested_surface": True,
                **({"breaker": _row_breaker.as_data()}
                   if _row_breaker else {}),
                **owner_sensitive_annotation(title),
            },
            consequential=bool(
                data.get("consequential")
                or (meta_matches and meta.get("consequential"))),
            confidence=confidence, priority="normal",
            choices=(
                [{"id": RATIFY_DECISION,
                  "label": "I confirm this is mine — track it"},
                 {"id": "reject", "label": "Not my work"},
                 {"id": "dismiss", "label": "Decide later"}]
                if _row_breaker else
                [{"id": "accept", "label": "Track this"},
                 {"id": "reject", "label": "Not my work"},
                 {"id": "dismiss", "label": "Decide later"}]))
        session.add(card)
        await session.flush()
        await _retire_uncertain_twins(
            session, card, title=title, due=due_date)
        await charge_review_item_ask(session, card, now=now)
        ensured.append(card)
        representatives.append((title, due_date))
        pending_asks.append((title, due_date))
    await session.flush()
    return ensured


def _bulk_reasons(preview: dict) -> list[str]:
    """Why bulk accept must skip this item (empty = accept).

    A pending-vs-pending date conflict blocks every sibling except the
    newest source, whose date is the one bulk may take; the rest stay
    pending with the conflict visible. A confident moved-deadline redate
    of existing work is never a bulk decision.
    """
    reasons = list(preview.get("blockers") or [])
    conflict = preview.get("pending_conflict") or {}
    conflict_only = False
    if conflict.get("this_is_newest_source"):
        conflict_only = reasons == ["pending_conflict"]
        reasons = [reason for reason in reasons if reason != "pending_conflict"]
    moved = preview.get("moved_deadline") or {}
    if moved.get("match") == "confident" and moved.get("date_changed"):
        reasons.append("moved_deadline_redate")
    # I15 CAxbulk: the stamp now fills payload due dates at charge
    # time, so sibling conflicts surface for every sibling; the
    # newest source's preview is confident=False solely for that
    # conflict, which bulk is documented to take.
    if not preview.get("confident") and not reasons and not conflict_only:
        reasons = ["not_confident"]
    return list(dict.fromkeys(reasons))


async def bulk_accept_confident(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    item_ids: list[uuid.UUID] | None = None,
    capture_id: uuid.UUID | None = None,
    limit: int = 100,
) -> dict:
    """Accept every confident pending source obligation; report the rest.

    Confident means: source available, a resolved non-past due date, no
    ambiguity/conflict flags, and confidence at or above
    CONFIDENT_CONFIDENCE_THRESHOLD when present. Anything else is skipped
    with reasons, never silently accepted. Each accept is isolated in a
    savepoint so one failure cannot roll back its neighbours.
    """
    statement = select(ReviewItem).where(ReviewItem.user_id == user_id)
    if item_ids is not None:
        statement = statement.where(col(ReviewItem.id).in_(item_ids))
    else:
        statement = statement.where(
            ReviewItem.kind == "source_obligation", ReviewItem.status == "pending",
        )
        if capture_id is not None:
            statement = statement.where(ReviewItem.capture_id == capture_id)
        statement = statement.order_by(col(ReviewItem.created_at).asc()).limit(limit)
    found = {item.id: item for item in (await session.execute(statement)).scalars().all()}
    if item_ids is not None:
        ordered_ids = list(dict.fromkeys(item_ids))
    else:
        ordered_ids = [item.id for item in sorted(found.values(), key=lambda row: row.created_at)]
    # Ask-budget gate: bulk accept must never accept a card the budget
    # kept invisible. Digest members proceed; deferred items skip.
    from app.services.amendments import charge_review_item_ask

    for item in found.values():
        if item.kind in {"source_obligation", "commitment_acceptance"} \
                and item.status == "pending":
            await charge_review_item_ask(session, item)
    previews = await obligation_previews(
        session, [found[item_id] for item_id in ordered_ids if item_id in found],
    )
    # DB: explicit expansion bulk-accept for suggested-commitment
    # digest members. The owner expanded the one digest card and
    # named these ids; gates are the surfacing walls (held /
    # conditional / negated / unresolved date), not the
    # source-obligation confidence bar -- the card itself was the
    # ask, already charged. Default (no ids) bulk stays source-only.
    acceptance_plan: dict[uuid.UUID, dict] = {}
    if item_ids is not None:
        from app.models.files import Commitment
        from app.services.commitments import commitment_local_due_date
        from app.services.shared_device import (
            commitment_link_quarantined,
            commitment_quarantined,
        )

        for item in found.values():
            if item.kind != "commitment_acceptance":
                continue
            reasons: list[str] = []
            raw = (item.payload or {}).get("commitment_id") or (
                str(item.source_id)
                if item.source_type == "commitment" else None)
            try:
                row = await session.get(Commitment, uuid.UUID(str(raw)))
            except (ValueError, TypeError):
                row = None
            if row is None or row.owner_user_id != user_id:
                reasons.append("commitment_missing")
                acceptance_plan[item.id] = {"reasons": reasons}
                continue
            data = row.data or {}
            if row.status != "suggested":
                reasons.append("not_suggested")
            if commitment_breaker_held(row.title, data):
                # GE: bulk expansion is not explicit ratification.
                reasons.append("consequential_breaker")
            if commitment_quarantined(data) or await \
                    commitment_link_quarantined(
                        session, user_id, data, row.mapping_key,
                        title=row.title):
                reasons.append("attribution_quarantined")
            if str(data.get("modality") or "").casefold() in {
                    "possible", "uncertain"}:
                reasons.append("conditional")
            if str(data.get("polarity") or "").casefold() == "negative":
                reasons.append("negated")
            # DL: explicit owner expansion may accept the owner's own
            # sensitive obligation; silence/corroboration may not
            # (that auto-accept wall stays in corroboration above).
            if data.get("date_status") in {
                    "conflict", "unknown", "ambiguous"} or \
                    data.get("date_needs_review") or \
                    data.get("requires_review"):
                reasons.append("date_unresolved")
            if (item.payload or {}).get("ask_deferred"):
                reasons.append("ask_budget_deferred")
            acceptance_plan[item.id] = {
                "reasons": list(dict.fromkeys(reasons)),
                "title": row.title,
                "due_date": commitment_local_due_date(row),
                "due_at": row.due_at.isoformat() if row.due_at else None,
                "score": item.confidence,
            }
    # Plain data only from here: savepoint rollbacks expire ORM objects.
    plan = []
    for item_id in ordered_ids:
        item = found.get(item_id)
        if item is None:
            plan.append({"item_id": item_id, "reasons": ["not_found"]})
        elif item.kind == "attribution_correction":
            # EM: bulk accept never decides attribution.
            plan.append({"item_id": item_id,
                         "reasons": ["attribution_quarantined"]})
        elif item.kind not in {"source_obligation", "commitment_acceptance"}:
            plan.append({"item_id": item_id, "reasons": ["not_source_obligation"]})
        elif item.status != "pending":
            plan.append({"item_id": item_id, "reasons": ["not_pending"]})
        elif item.kind == "commitment_acceptance":
            entry = acceptance_plan.get(item_id) or {
                "reasons": ["not_source_obligation"]}
            plan.append({"item_id": item_id, "flags": [], **entry})
        else:
            preview = previews.get(item_id) or {}
            moved = preview.get("moved_deadline") or {}
            reasons = _bulk_reasons(preview)
            if (item.payload or {}).get("ask_deferred"):
                reasons = [*reasons, "ask_budget_deferred"]
            plan.append({
                "item_id": item_id,
                "reasons": reasons,
                "flags": preview.get("flags") or [],
                "score": preview.get("interpretation_confidence")
                if preview.get("interpretation_confidence") is not None
                else preview.get("confidence"),
                "title": preview.get("title"), "due_date": preview.get("due_date"),
                "due_at": preview.get("due_at"),
                "moved_commitment_id": (
                    moved.get("commitment_id") if moved.get("match") == "confident" else None),
            })
    accepted: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    merged_into: set[str] = set()
    for entry in plan:
        item_id = entry["item_id"]
        if entry["reasons"]:
            # Gate outcome for calibration: which blockers actually
            # keep cards out of bulk, at what confidence.
            log_gate_outcome(
                "bulk_accept", "skipped", score=entry.get("score"),
                threshold=CONFIDENT_CONFIDENCE_THRESHOLD,
                blockers=entry["reasons"], flags=entry.get("flags") or [],
                item_kind="source_obligation", via="bulk",
            )
            skipped.append({"item_id": str(item_id), "reasons": entry["reasons"]})
            continue
        # Recheck against current state: an earlier accept in this same
        # bulk run may have created (or moved) the commitment this item
        # would now merge into — a merge the preview never showed. That
        # is a possible duplicate for the user to decide, not a bulk merge.
        current_item = await session.get(ReviewItem, item_id)
        if current_item is not None and current_item.status == "pending" \
                and current_item.kind == "source_obligation":
            fresh = (await obligation_previews(session, [current_item])).get(item_id) or {}
            fresh_moved = fresh.get("moved_deadline") or {}
            fresh_target = (
                fresh_moved.get("commitment_id")
                if fresh_moved.get("match") == "confident" else None)
            fresh_reasons = _bulk_reasons(fresh)
            if fresh_reasons:
                log_gate_outcome(
                    "bulk_accept", "skipped", score=entry.get("score"),
                    threshold=CONFIDENT_CONFIDENCE_THRESHOLD,
                    blockers=fresh_reasons, flags=fresh.get("flags") or [],
                    item_kind="source_obligation", via="bulk_recheck",
                )
                skipped.append({"item_id": str(item_id), "reasons": fresh_reasons})
                continue
            if fresh_target and (
                fresh_target != entry.get("moved_commitment_id")
                or fresh_target in merged_into
            ):
                # Exact duplicate auto-merge (c4): same normalized title
                # and same due date as the commitment an earlier item in
                # this run just created/merged is the same obligation
                # restated, not a decision. Anything else (renamed,
                # re-dated, merely similar) stays possible_duplicate.
                from app.services.commitments import (
                    commitment_identity_tokens,
                    obligation_identity_match,
                )

                exact_duplicate = (
                    not fresh_moved.get("date_changed")
                    and fresh.get("title") and fresh_moved.get("title")
                    and (commitment_identity_tokens(str(fresh["title"]))
                         == commitment_identity_tokens(
                             str(fresh_moved["title"]))
                         or obligation_identity_match(
                             str(fresh_moved["title"]),
                             fresh_moved.get("from_due_date"),
                             str(fresh["title"]),
                             fresh_moved.get("to_due_date")
                             or fresh.get("due_date")))
                )
                if not exact_duplicate:
                    skipped.append({"item_id": str(item_id),
                                    "reasons": ["possible_duplicate"]})
                    continue
        try:
            async with session.begin_nested():
                item = await session.get(ReviewItem, item_id)
                if item is None or item.user_id != user_id or item.status != "pending":
                    raise ValueError("Review item is no longer pending")
                await decide_review_item(
                    session, item, "accept", {},
                    gate_context={"blockers": [], "flags": entry.get("flags") or [],
                                  "score": entry.get("score"), "via": "bulk"})
                commitment_id = (item.payload or {}).get("commitment_id")
            if entry.get("moved_commitment_id"):
                merged_into.add(str(entry["moved_commitment_id"]))
            elif commitment_id:
                merged_into.add(str(commitment_id))
            accepted.append({
                "item_id": str(item_id), "commitment_id": commitment_id,
                "title": entry.get("title"), "due_date": entry.get("due_date"),
                "due_at": entry.get("due_at"),
            })
        except Exception as exc:  # per-item isolation is the contract
            session.expire_all()
            failed.append({"item_id": str(item_id), "error": str(exc)})
    return {"accepted": accepted, "skipped": skipped, "failed": failed}


async def bulk_confirm_duplicates(
    session: AsyncSession, *, user_id: uuid.UUID, limit: int = 500,
) -> dict:
    """One group decision for every possible-duplicate card (c4).

    Cards whose only bulk blocker is ``possible_duplicate`` are accepted
    together: exact restatements merge into the existing commitment,
    uncertain ones become separate commitments still flagged
    ``possible_duplicate_of``. Cards with any other blocker (past date,
    conflict, coverage hint, low confidence...) are skipped with
    reasons — group-confirming duplicates must not wave those through.
    This replaces the forced one-by-one decision the c3 scale run
    measured at 1/day forever.
    """
    statement = select(ReviewItem).where(
        ReviewItem.user_id == user_id,
        ReviewItem.kind == "source_obligation",
        ReviewItem.status == "pending",
    ).order_by(col(ReviewItem.created_at).asc()).limit(limit)
    items = list((await session.execute(statement)).scalars())
    previews = await obligation_previews(session, items)
    accepted: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    for item in items:
        preview = previews.get(item.id) or {}
        reasons = _bulk_reasons(preview)
        if reasons != ["possible_duplicate"]:
            if reasons:
                skipped.append({"item_id": str(item.id), "reasons": reasons})
            continue
        try:
            async with session.begin_nested():
                current = await session.get(ReviewItem, item.id)
                if current is None or current.status != "pending":
                    raise ValueError("Review item is no longer pending")
                await decide_review_item(session, current, "accept", {})
                commitment_id = (current.payload or {}).get("commitment_id")
            accepted.append({"item_id": str(item.id),
                             "commitment_id": commitment_id,
                             "title": preview.get("title")})
        except Exception as exc:  # per-item isolation, as bulk-accept
            session.expire_all()
            failed.append({"item_id": str(item.id), "error": str(exc)})
    return {"accepted": accepted, "skipped": skipped, "failed": failed}


async def bulk_triage(
    session: AsyncSession, *, user_id: uuid.UUID, limit: int = 500,
    confirm_duplicates: bool = False, dismiss_missed: bool = False,
) -> dict:
    """The whole daily Inbox triage as one user action (c4 admin floor).

    Bulk-accept confident obligations, optionally group-confirm the
    possible-duplicate cards, optionally dismiss missed-reminder
    catch-ups (reminder too, matching the per-item dismiss choice).
    The c3 scale persona needed bulk + forced-individual + individual
    missed dismissals = 28 actions/14d steady; this is 1/day = 14/14d
    with every skip still reported by reason.
    """
    result: dict = {"bulk_accept": await bulk_accept_confident(
        session, user_id=user_id, limit=limit)}
    if confirm_duplicates:
        result["confirm_duplicates"] = await bulk_confirm_duplicates(
            session, user_id=user_id, limit=limit)
    if dismiss_missed:
        items = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == user_id,
            ReviewItem.kind == "missed_reminder",
            ReviewItem.status == "pending",
        ).order_by(col(ReviewItem.created_at).asc()).limit(limit))).scalars())
        dismissed: list[str] = []
        failed: list[dict] = []
        for item in items:
            try:
                async with session.begin_nested():
                    current = await session.get(ReviewItem, item.id)
                    if current is None or current.status != "pending":
                        continue
                    await decide_review_item(session, current, "dismiss", {})
                dismissed.append(str(item.id))
            except Exception as exc:
                session.expire_all()
                failed.append({"item_id": str(item.id), "error": str(exc)})
        result["dismiss_missed"] = {"dismissed": dismissed,
                                    "dismissed_count": len(dismissed),
                                    "failed": failed}
    return result


def _titles_cover(accepted_title: str, pending_title: str) -> bool:
    """A dated/accepted title covers a pending card for the same work.

    BO/BJ: exact identity only. Dismissing a pending card is a merge
    by another name — similarity/containment/rename resemblance
    ("Final project" vs "Final project part 1 outline", PS7 vs
    Problem set 7) may be distinct work, so those cards stay pending
    as candidate pairs for adjudication instead of being silently
    retired.
    """
    from app.services.commitments import commitment_identity_tokens

    return commitment_identity_tokens(accepted_title) == \
        commitment_identity_tokens(pending_title)


async def _dismiss_pending_cards_for_title(
    session: AsyncSession, decided: ReviewItem, title: str, *, reason: str,
    dateless_only: bool = False,
    only_other_captures_from: uuid.UUID | None = None,
) -> int:
    """Retire pending source-obligation cards the decided item supersedes.

    Split boards leave a dateless card pending forever next to the dated
    accepted one; a cancellation leaves dated cards that could resurrect
    cancelled work on a later bulk-accept. Dismissed, not deleted: the
    payload records why and what superseded it.
    """
    from app.models.claims import MemoryClaim

    pending = list((await session.execute(
        select(ReviewItem).where(
            ReviewItem.user_id == decided.user_id,
            ReviewItem.kind == "source_obligation",
            ReviewItem.status == "pending",
            ReviewItem.id != decided.id,
        )
    )).scalars())
    if not pending:
        return 0
    claims = {
        claim.id: claim
        for claim in (await session.execute(select(MemoryClaim).where(
            col(MemoryClaim.id).in_([row.source_id for row in pending]),
        ))).scalars()
    }
    dismissed = 0
    for row in pending:
        if (row.payload or {}).get("cancellation"):
            continue
        if only_other_captures_from is not None \
                and row.capture_id == only_other_captures_from:
            continue
        claim = claims.get(row.source_id)
        action = ((claim.data or {}).get("proposed_action") or {}) \
            if claim is not None else {}
        if dateless_only and (
            any((row.payload or {}).get(key) for key in
                ("due_date", "due_local_date", "due_at", "due_expression"))
            # A dated card whose payload never recorded the resolved date
            # is not dateless: the claim still carries its due phrase.
            # Dismissing it would silently lose a distinct obligation
            # (same-title bulk run, different dates).
            or action.get("due_expression")
        ):
            continue
        pending_title = action.get("title")
        if not pending_title or not _titles_cover(title, str(pending_title)):
            continue
        row.status = "dismissed"
        row.decided_at = _now()
        row.updated_at = _now()
        row.payload = {
            **(row.payload or {}),
            "superseded_reason": reason,
            "superseded_by_review_item": str(decided.id),
        }
        session.add(row)
        dismissed += 1
    if dismissed:
        await session.flush()
    return dismissed


async def _mark_obligation_decision(session: AsyncSession, item: ReviewItem, decision: str) -> None:
    """Record the owner's obligation decision on the claim itself.

    Rejecting used to flip only the ReviewItem; the claim kept surfacing as
    an "active thread" in the wake brief (the club-announcement lemons bug).
    The fact stays as memory/searchable — it just stops being unprompted.
    """
    if item.kind != "source_obligation":
        return
    from app.models.claims import MemoryClaim

    claim = await session.get(MemoryClaim, item.source_id)
    if claim is not None and claim.owner_user_id == item.user_id:
        claim.data = {**(claim.data or {}), "obligation_decision": decision}
        session.add(claim)


async def _settle_duplicate_structure_asks(
    session: AsyncSession, item: ReviewItem, structure_id: object,
) -> int:
    """Auto-retire other pending cards asking the same structure.

    ED: one verdict settles the subject. The det card, LLM card and
    ask-lane twin must not each demand their own tap (c28 admin +
    already-decided 409s when the stale twin was decided next).
    Retired rows carry resolved_by and no owner verdict, so a stale
    re-post is the idempotent no-op above.
    """
    if not structure_id:
        return 0
    rows = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == item.user_id,
        ReviewItem.status == "pending",
        ReviewItem.id != item.id))).scalars())
    settled = 0
    for row in rows:
        payload = row.payload or {}
        same = (
            (row.kind == "inferred_structure"
             and str(row.source_id) == str(structure_id))
            or str(payload.get("structure_id") or "") == str(structure_id)
            or (row.kind == "ask_pipeline"
                and str(payload.get("subject_id") or "")
                == str(structure_id)))
        if not same:
            continue
        row.status = "dismissed"
        row.decided_at = _now()
        row.updated_at = _now()
        row.payload = {**payload,
                       "resolved_by": "duplicate_of_decided",
                       "decided_via": str(item.id)}
        session.add(row)
        settled += 1
    if settled:
        await session.flush()
    return settled


_RATIFYING_DECISIONS = frozenset({
    "accept", "yes", "ratify", "confirm", "acknowledge",
    "cluster_only", "still_there", RATIFY_DECISION})


async def _breaker_reasons_for_item(
        session: AsyncSession, item: ReviewItem) -> tuple[str, ...]:
    """GE: breaker verdict for a pending card, recomputed live.

    The mint-time payload stamp is advisory; enforcement reads the
    claim/commitment/capture as they stand now, so legacy cards
    minted before the breaker (generic accept choice, no stamp)
    are walled identically. Closure/reinstatement cards are the
    safe direction (cancelling tracked work) and never walled.
    """
    payload = item.payload or {}
    if payload.get("cancellation") or payload.get("reinstatement"):
        return ()
    stamped = (payload.get("breaker") or {}).get("reasons") or []
    reasons: list[str] = [str(r) for r in stamped]
    if item.kind == "source_obligation":
        from app.models.captures import Capture
        from app.models.claims import MemoryClaim

        claim = await session.get(MemoryClaim, item.source_id)
        if claim is not None and claim.owner_user_id == item.user_id:
            proposal = (claim.data or {}).get("proposed_action") or {}
            capture = None
            raw_cap = item.capture_id or (claim.data or {}).get(
                "capture_id")
            try:
                capture = await session.get(
                    Capture, uuid.UUID(str(raw_cap))) if raw_cap else None
            except (ValueError, TypeError):
                capture = None
            verdict = classify_obligation(
                proposal.get("title"),
                quote=(claim.data or {}).get("quote"),
                source_text=(capture.text_content
                             if capture is not None
                             and capture.user_id == item.user_id
                             else None))
            reasons.extend(verdict.reasons)
    elif item.kind in {"commitment_acceptance", "commitment_update"}:
        from app.models.files import Commitment

        raw = payload.get("commitment_id") or (
            str(item.source_id)
            if item.source_type == "commitment" else None)
        try:
            row = await session.get(Commitment, uuid.UUID(str(raw)))
        except (ValueError, TypeError):
            row = None
        if row is not None and row.owner_user_id == item.user_id:
            reasons.extend(
                commitment_breaker_held(row.title, row.data).reasons)
    elif item.kind == "proposed_action":
        action = payload.get("action") or {}
        if action.get("type") in {"create_commitment", None} or \
                item.source_type == "quick_intake":
            verdict = classify_obligation(
                action.get("title") or payload.get("title"))
            reasons.extend(verdict.reasons)
    elif item.kind == "reader_abstention":
        for rescue in payload.get("rescue_obligations") or []:
            verdict = classify_obligation(
                rescue.get("title"), quote=rescue.get("line"))
            reasons.extend(verdict.reasons)
    elif item.kind == "commitment_revision":
        from app.models.files import Commitment

        row = await session.get(Commitment, item.source_id)
        if row is not None and row.owner_user_id == item.user_id:
            reasons.extend(
                commitment_breaker_held(row.title, row.data).reasons)
    elif item.kind == "note_actions":
        from app.models.captures import Capture
        from app.models.intelligence import MemoryReading

        reading = await session.get(MemoryReading, item.source_id)
        capture = await session.get(Capture, item.capture_id) \
            if item.capture_id else None
        source_text = (capture.text_content
                       if capture is not None
                       and capture.user_id == item.user_id else None)
        for obs in (reading.observations if reading else []) or []:
            action = obs.get("action") or {}
            if action.get("title"):
                verdict = classify_obligation(
                    action["title"], quote=obs.get("quote"),
                    source_text=source_text)
                reasons.extend(verdict.reasons)
    elif item.kind == "memory_proposal":
        verdict = classify_obligation(
            payload.get("title") or item.title)
        reasons.extend(verdict.reasons)
    elif item.kind == "claim_confirmation":
        from app.models.claims import MemoryClaim

        claim = await session.get(MemoryClaim, item.source_id)
        if claim is not None and claim.owner_user_id == item.user_id:
            proposal = (claim.data or {}).get("proposed_action") or {}
            title = (proposal.get("title")
                     or (claim.value or {}).get("title"))
            verdict = classify_obligation(
                title, quote=(claim.data or {}).get("quote"))
            reasons.extend(verdict.reasons)
    return tuple(dict.fromkeys(reasons))


async def _attribution_wall_for_item(
        session: AsyncSession, item: ReviewItem) -> str | None:
    """EM: why this card's subject is attribution-held, else None.

    A pending-attribution name in the card/structure/commitment
    title or label, a quarantined linked capture (incl. model-card
    source_refs), or a held commitment behind the card. Generic
    ratifying decisions must not settle any of these; only the
    explicit attribution_mine choice on the attribution card (or
    an explicit correction door) releases the pile.
    """
    from app.services.shared_device import attribution_wall_label

    payload = item.payload or {}
    texts = [item.title, payload.get("label"),
             payload.get("obligation_title")]
    if item.kind == "inferred_structure" \
            and item.source_type != "model_layer":
        from app.models.inference import InferredStructure

        row = await session.get(InferredStructure, item.source_id)
        if row is not None and row.owner_user_id == item.user_id:
            texts.append(row.label)
            pattern = row.pattern or {}
            texts.extend(str(v) for v in (
                pattern.get("seed_features") or []))
    if item.kind in {"commitment_acceptance", "commitment_update"}:
        from app.models.files import Commitment

        raw = payload.get("commitment_id")
        try:
            row = await session.get(Commitment, uuid.UUID(str(raw)))
        except (ValueError, TypeError):
            row = None
        if row is not None and row.owner_user_id == item.user_id:
            texts.append(row.title)
            from app.services.shared_device import (
                commitment_link_quarantined,
                commitment_quarantined,
            )

            if await commitment_link_quarantined(
                    session, item.user_id, row.data, row.mapping_key,
                    title=row.title):
                # GE: breaker-only quarantine is not attribution;
                # the breaker wall in decide_review_item owns it
                # (generic accept refused, ratify_consequential
                # is the door). Attribution flags, a pending-
                # attribution name, or a quarantined linked
                # capture still belong to attribution.
                _breaker_only = bool(
                    commitment_breaker_held(row.title, row.data)
                    and not commitment_quarantined(row.data)
                    and not await attribution_wall_label(
                        session, item.user_id, [row.title]))
                if _breaker_only:
                    from app.models.captures import Capture
                    from app.services.commitments import (
                        commitment_capture_ids,
                    )
                    from app.services.shared_device import (
                        capture_quarantined,
                    )

                    for _raw_cap in commitment_capture_ids(row):
                        try:
                            _cap = await session.get(
                                Capture, uuid.UUID(str(_raw_cap)))
                        except (ValueError, TypeError):
                            _cap = None
                        if _cap is not None and \
                                _cap.user_id == item.user_id and \
                                capture_quarantined(_cap):
                            _breaker_only = False
                            break
                if not _breaker_only:
                    return "held commitment"
    label = await attribution_wall_label(session, item.user_id, texts)
    if label:
        return f"pending attribution for {label}"
    # Quarantined linked captures, however referenced.
    from app.models.captures import Capture
    from app.services.shared_device import capture_quarantined

    raw_ids = [item.capture_id, payload.get("capture_id"),
               payload.get("source_capture_id")]
    for ref in payload.get("source_refs") or []:
        raw_ids.append(str(ref).split(":", 1)[-1])
    for raw in raw_ids:
        if not raw:
            continue
        try:
            capture_id = raw if isinstance(raw, uuid.UUID) \
                else uuid.UUID(str(raw))
        except (ValueError, TypeError):
            continue
        capture = await session.get(Capture, capture_id)
        if capture is not None and capture.user_id == item.user_id \
                and capture_quarantined(capture):
            return "quarantined source capture"
    from app.services.amendments import review_item_quarantined

    if await review_item_quarantined(session, item):
        return "quarantined review item"
    return None


async def decide_review_item(
    session: AsyncSession,
    item: ReviewItem,
    decision: str,
    value: dict | None = None,
    *,
    gate_context: dict | None = None,
) -> None:
    # FJ: undo is the one decision allowed on a decided
    # attribution card -- it reverses the recorded decision
    # (re-quarantine + alias removal) instead of re-deciding it.
    # GM: also allowed on the resurrected pending card (new
    # captures joined a claimed pile and re-asked it): the
    # live claim's undoable_decision_id rides the card, and
    # refusing undo there (c37B: 14 attempts, 5 completions)
    # left re-claiming the enlarged pile as the only move.
    if item.kind == "attribution_correction" \
            and decision == "attribution_undo" \
            and item.status in {"accepted", "rejected", "pending"}:
        from app.services.shared_device import undo_attribution_decision

        payload = item.payload or {}
        decision_id = str(
            (value or {}).get("decision_id")
            or payload.get("undoable_decision_id")
            or (payload.get("batch_result") or {}).get("decision_id")
            or "")
        if item.status == "pending" and not decision_id:
            raise ValueError(
                "No recorded attribution decision to undo on this card")
        if not decision_id:
            raise ValueError(
                "No recorded attribution decision to undo on this card")
        result = await undo_attribution_decision(
            session, item.user_id, decision_id)
        # GF: undo recycles this same card back to pending
        # resting (held restored, re-claim cooldown-gated).
        # Do not re-dismiss the resurrected card -- that would
        # mint a twin on the next ensure and restart the churn
        # doubling. Only a card undo left decided (pile gone)
        # settles dismissed here.
        await session.refresh(item)
        if item.status == "pending":
            item.payload = {
                **{k: v for k, v in (item.payload or {}).items()
                   if k != "undoable_decision_id"},
                "undo_result": result}
        else:
            item.payload = {
                **{k: v for k, v in payload.items()
                   if k != "undoable_decision_id"},
                "resolved_by": "attribution_undone",
                "undo_result": result,
                "capture_ids": []}
            item.status = "dismissed"
            item.decided_at = _now()
        item.updated_at = _now()
        session.add(item)
        await session.flush()
        return
    if item.status != "pending":
        # ED idempotent decide (c28: 19/8 http_409 already-decided).
        # A triage list is a snapshot: deciding one card settles its
        # duplicates, and the same tap can be retried. Re-posting the
        # outcome already recorded -- or any decision on a card the
        # system auto-retired (no owner verdict row) because its
        # subject was decided on a sibling card -- is a no-op
        # success returning current state, never a 409 loop. A
        # *conflicting* owner verdict still 409s: first verdict wins
        # and changing it is a different, explicit act.
        outcome = {
            "accept": "accepted", "yes": "accepted",
            RATIFY_DECISION: "accepted",
            "acknowledge": "accepted", "ratify": "accepted",
            "confirm": "accepted", "still_there": "accepted",
            "reject": "rejected", "no": "rejected",
            "not_real": "rejected", "keep_existing": "rejected",
            "dismiss": "dismissed", "defer": "dismissed",
            "attribution_mine": "accepted",
            "attribution_not_mine": "rejected",
            "attribution_later": "dismissed",
            "not_now": "dismissed", "not_quite": "dismissed",
        }.get(decision)
        if outcome is not None and outcome == item.status:
            return
        owner_verdict = (await session.execute(
            select(ReviewDecision).where(
                ReviewDecision.review_item_id == item.id))).scalars().first()
        if owner_verdict is None and item.status == "dismissed":
            return  # auto-retired duplicate/stale; subject settled
        raise ValueError("Review item has already been decided")
    # Sealed since surfacing: retire+scrub instead of deciding, so no
    # accept path can act on (or echo) a withdrawn subject's content.
    from app.services.subjects import _scrub_retired_card, review_item_sealed_subject

    if await review_item_sealed_subject(session, item) is not None:
        _scrub_retired_card(item)
        session.add(item)
        await session.flush()
        raise ValueError(
            "This item belongs to a sealed subject partition and was retired")
    value = value or {}
    # EM (c29 shared seed7): attribution is an explicit distinct
    # decision. Generic accept/reject/dismiss on the pile card --
    # the accept-all tap that released Robin Ashford's pile,
    # learned her name as the owner's alias, and lifted brief/push
    # -- settles nothing; the card stays pending and held.
    if item.kind == "attribution_correction":
        from app.services.shared_device import ATTRIBUTION_DECISIONS

        if decision not in ATTRIBUTION_DECISIONS:
            raise ValueError(
                "Attribution needs its explicit choice "
                "(attribution_mine / attribution_not_mine / "
                "attribution_later); a generic "
                f"{decision!r} leaves these items held")
    elif decision in _RATIFYING_DECISIONS \
            or decision.startswith("choose:"):
        # Other-person structures/commitments cannot ratify or
        # commit via generic accept (single, bulk, or
        # corroboration -- all land here). Reject/defer stay open;
        # release is the explicit attribution decision, after
        # which this wall no longer fires.
        wall = await _attribution_wall_for_item(session, item)
        if wall is not None:
            raise ValueError(
                f"Held for attribution ({wall}): decide whose "
                "this is explicitly before it can be accepted; "
                "it stays held and out of brief/push until then")
    # GE circuit-breaker wall (commit): a quarantined consequential
    # obligation cannot commit on any generic ratifying tap --
    # single, bulk, and corroboration all land here with "accept".
    # Only the distinct ratify_consequential decision, which no
    # bulk/corroboration/actor-generic path emits, commits it.
    # Reject/dismiss stay open; the card stays pending and held
    # out of brief/push until then.
    if decision in _RATIFYING_DECISIONS and item.kind in {
            "source_obligation", "commitment_acceptance",
            "commitment_update", "claim_confirmation",
            "proposed_action", "reader_abstention",
            "commitment_revision", "note_actions",
            "memory_proposal"}:
        _breaker_reasons = await _breaker_reasons_for_item(session, item)
        if _breaker_reasons and decision != RATIFY_DECISION:
            raise ValueError(
                "Quarantined consequential obligation ("
                + ", ".join(_breaker_reasons)
                + "): a generic accept cannot track or notify it. "
                  "Explicitly ratify it as yours with decision "
                  "ratify_consequential, or reject it; it stays "
                  "held and out of brief/push until then")
    # Calibration (audit G3): record what the gates said at decision
    # time vs what the owner did — accepting despite a blocker is the
    # signal that demotes or keeps that blocker. Best-effort: logging
    # must never break a decision. Bulk passes its full preview as
    # gate_context; single decisions compute a light preview.
    if gate_context is None and item.kind == "source_obligation":
        try:
            preview = (await obligation_previews(
                session, [item], include_moved=False)).get(item.id) or {}
            gate_context = {
                "blockers": preview.get("blockers") or [],
                "flags": preview.get("flags") or [],
                "score": preview.get("interpretation_confidence")
                if preview.get("interpretation_confidence") is not None
                else preview.get("confidence"),
                "via": "single",
            }
        except Exception:
            gate_context = None
    choice_ids = [
        str(choice["id"])
        for choice in (item.choices or [])
        if choice.get("id") is not None
    ]
    # Legacy abstention hints stored only manual_entry/dismiss; accept
    # ("checked, nothing to track") is a clean acknowledgement, not a
    # 409 loop for accept-style triage (sim-final: 208 retries).
    # ED: legacy ask_pipeline cards stored yes/not_quite/no choice
    # ids; accept/reject are the same taps in the shared vocabulary.
    _choice_alias = {"accept": "yes", "reject": "no",
                     "yes": "accept", "no": "reject"}
    if choice_ids and decision not in choice_ids and not (
            decision == RATIFY_DECISION) and not (
            item.kind == "reader_abstention" and decision == "accept") \
            and _choice_alias.get(decision) not in choice_ids:
        raise ValueError(f"decision must be one of {choice_ids}")
    if item.kind == "missed_reminder" and decision in {"accept", "dismiss"}:
        # Decoupled, and the coupling that remains is explicit in the
        # item's summary/choice labels: "accept" (Got it) only
        # acknowledges the catch-up — the reminder stays live so the
        # phone still late-fires it on next sync. Only "dismiss"
        # ("Dismiss reminder too") also dismisses the reminder itself.
        # Previously either decision silently killed the late alert.
        from app.models.files import Notification
        from app.services.reminder_reliability import record_event

        item.status = "accepted" if decision == "accept" else "dismissed"
        item.decided_at = _now()
        if decision == "dismiss":
            notice = await session.get(Notification, item.source_id)
            if notice is not None and notice.owner_user_id == item.user_id \
                    and notice.status in {"pending", "delivered"}:
                notice.status = "dismissed"
                notice.dismissed_at = _now()
                record_event(notice, "dismissed", reason="missed_catchup_dismissed")
                session.add(notice)
    elif item.kind == "device_binding":
        # Loud TOFU / binding-mismatch surfacing (AY): informational.
        # Accept acknowledges; the binding itself is changed only via
        # PATCH /devices, never from a card a device caused to exist.
        if decision in {"accept", "acknowledge"}:
            item.status = "accepted"
        elif decision == "dismiss":
            item.status = "dismissed"
        else:
            raise ValueError("Device binding cards are acknowledged or dismissed")
    elif item.kind in {"structure_merge", "commitment_merge",
                       "identity_conflict"}:
        # BO adjudication cards: model proposed, user decides. The
        # handler merges / records known-different / resolves the
        # first-class conflict state and closes the ask row.
        from app.services.merge_adjudication import decide_merge_card

        item.status = await decide_merge_card(session, item, decision)
    elif item.kind == "inferred_structure" \
            and item.source_type == "model_layer":
        # BF/BO model-layer card: source_id is a packet-hash uuid,
        # not a structure. Accept ratifies/creates the structure,
        # reject feeds the correction ledger.
        from app.services.model_layer import decide_model_card

        await decide_model_card(session, item, decision)
        item.status = (
            "accepted" if decision == "accept"
            else "rejected" if decision == "reject" else "dismissed")
    elif item.kind == "inferred_structure":
        # One code path, two surfaces: Inbox card and /inference decision
        # both land in decide_structure, which writes the durable
        # constraint. Defer/dismiss is not ratification.
        from app.services.inference import (
            decide_structure,
            surface_dormant_asks,
            surface_proposals,
        )

        await decide_structure(
            session, owner_user_id=item.user_id, structure_id=item.source_id,
            decision=decision, value=value, review_item_id=item.id,
        )
        item.status = (
            "rejected" if decision in {"not_real", "reject", "dont_infer_kind"}
            else "dismissed" if decision in {"defer", "not_now", "dismiss"}
            else "accepted"
        )
        item.decided_at = _now()
        item.updated_at = _now()
        session.add(item)
        await session.flush()
        await surface_proposals(session, item.user_id)
        await surface_dormant_asks(session, item.user_id)
        # ED: the verdict settles the subject -- retire ask-lane /
        # duplicate twins instead of re-asking them tomorrow.
        await _settle_duplicate_structure_asks(
            session, item, item.source_id)
    elif item.kind == "shape_proposal":
        # Extracted commitment shape (megaloop AA): accept ratifies via
        # the same re-extraction path as the any-life scan UI (client
        # payload shape is never trusted); dismiss/reject leaves this
        # item as the tombstone so reprocessing never resurrects it.
        from app.services.anylife_surface import accept_shape_proposal

        payload = item.payload or {}
        if decision == "accept":
            if value:
                raise ValueError(
                    "Corrections do not apply to a shape proposal; "
                    "accept it as extracted or dismiss it")
            commitment, _created = await accept_shape_proposal(
                session, item.user_id,
                capture_id=uuid.UUID(str(payload["capture_id"])),
                proposal_key_value=str(payload["proposal_key"]),
                commit=False,
            )
            item.payload = {**payload,
                            "commitment_id": str(commitment.id)}
            item.status = "accepted"
        elif decision == "reject":
            item.status = "rejected"
        elif decision == "dismiss":
            item.status = "dismissed"
        else:
            raise ValueError(
                "Shape proposals must be accepted, rejected, or dismissed")
    elif item.kind == "attribution_correction":
        # DA: the one explicit attribution decision for a held pile.
        # Accept releases it to the owner (held suggested promotes
        # to planned + reminder re-armed, greeting alias learned);
        # reject keeps it held as someone else's; dismiss leaves it
        # held and the pile is not re-asked until new captures join.
        from app.services.shared_device import batch_correct

        payload = item.payload or {}
        capture_ids = []
        for raw in payload.get("capture_ids") or []:
            try:
                capture_ids.append(uuid.UUID(str(raw)))
            except (ValueError, TypeError):
                continue
        if decision in {"attribution_mine",
                        "attribution_not_mine"} and capture_ids:
            # Integration-18 (DA x CV): the card payload is a snapshot.
            # A capture in the pile may since have been explicitly
            # corrected on the ratification surface (or another door);
            # that correction sticks and a stale pile decision must
            # never flip it. Only still-undecided captures -- the
            # same predicate ensure_attribution_review_cards piles
            # by -- follow this card's decision.
            from app.models.captures import Capture

            rows = list((await session.execute(select(Capture).where(
                Capture.user_id == item.user_id,
                Capture.id.in_(capture_ids),  # type: ignore[attr-defined]
            ).execution_options(populate_existing=True))).scalars())
            undecided = {
                c.id for c in rows
                if c.actor_kind == "unknown"
                and c.subject_id is None
                and c.attribution_source != "explicit"}
            skipped = [str(i) for i in capture_ids if i not in undecided]
            if skipped:
                payload = {**payload,
                           "skipped_already_decided": skipped}
            capture_ids = [i for i in capture_ids if i in undecided]
        if decision == "attribution_mine":
            # FJ: value.claim_confirmation carries type-the-name /
            # consequence ack for a named-other pile; without it
            # batch_correct raises and the pile stays held.
            result = await batch_correct(
                session, item.user_id, capture_ids, actor_kind="owner",
                claim_confirmation=value.get("claim_confirmation"),
                learn_alias=value.get("learn_alias", True) is not False)
            item.payload = {**payload, "resolved_by": "attribution_owner",
                            "batch_result": result}
            item.status = "accepted"
        elif decision == "attribution_not_mine":
            label = payload.get("guessed_label")
            result = await batch_correct(
                session, item.user_id, capture_ids, actor_kind="other",
                actor_label=label, subject_kind="other",
                subject_label=label)
            item.payload = {**payload, "resolved_by": "attribution_other",
                            "batch_result": result}
            item.status = "rejected"
        elif decision == "attribution_later":
            # Default held: deciding later decides nothing.
            item.status = "dismissed"
        else:
            raise ValueError(
                "Attribution needs its explicit choice "
                "(attribution_mine / attribution_not_mine / "
                "attribution_later)")
    elif item.kind == "ask_pipeline":
        # ED: ask-lane cards had NO decide handler -- yes/no fell to
        # "Unsupported review kind" 409 and the card stayed pending,
        # re-asked and re-409ed every triage (c28). The verdict now
        # routes to the subject the card names; a subject already
        # decided on a sibling card closes this card cleanly.
        payload = item.payload or {}
        verdict = {"yes": "accept", "no": "reject"}.get(decision, decision)
        subject_type = str(payload.get("subject_type") or "")
        subject_id = str(payload.get("subject_id") or "")
        if verdict in {"not_quite", "dismiss", "defer", "not_now"}:
            item.status = "dismissed"
        elif verdict in {"accept", "reject"}:
            item.status = "accepted" if verdict == "accept" else "rejected"
            try:
                subject_uuid = uuid.UUID(subject_id)
            except (ValueError, TypeError):
                subject_uuid = None
            if subject_type == "inferred_structure" and subject_uuid:
                from app.models.inference import InferredStructure
                from app.services.inference import decide_structure

                row = await session.get(InferredStructure, subject_uuid)
                if row is None or row.owner_user_id != item.user_id:
                    item.status = "dismissed"
                    item.payload = {**payload, "resolved_by": "subject_gone"}
                elif row.state in {"candidate", "proposed"}:
                    await decide_structure(
                        session, owner_user_id=item.user_id,
                        structure_id=subject_uuid, decision=verdict,
                        value=value, review_item_id=item.id)
                else:
                    # Already ratified/rejected elsewhere: don't
                    # re-ask, don't resurrect, don't 409.
                    item.payload = {
                        **payload,
                        "resolved_by": f"subject_already_{row.state}"}
                    if row.state not in {"ratified"}:
                        item.status = "dismissed"
                await _settle_duplicate_structure_asks(
                    session, item, subject_uuid)
            elif subject_type == "commitment" and subject_uuid:
                from app.models.files import Commitment

                row = await session.get(Commitment, subject_uuid)
                if row is None or row.owner_user_id != item.user_id \
                        or row.status in {"completed", "cancelled"}:
                    item.status = "dismissed"
                    item.payload = {**payload, "resolved_by": "subject_closed"}
                elif verdict == "accept" and payload.get("claimed_date"):
                    # Owner confirmed the claimed date: it becomes
                    # the date, uncertainty cleared, provenance kept.
                    data = dict(row.data or {})
                    extraction = dict(data.get("extraction") or {})
                    extraction["uncertain"] = False
                    extraction["user_confirmed_date"] = str(
                        payload["claimed_date"])
                    data["extraction"] = extraction
                    data["due_date"] = str(payload["claimed_date"])
                    row.data = data
                    row.updated_at = _now()
                    session.add(row)
                    await session.flush()
            # Legacy subjectless cards: the verdict itself is the
            # record (ReviewDecision below); nothing to route to.
        else:
            raise ValueError(
                "Ask cards are accepted, rejected, or dismissed")
    elif decision == "dismiss":
        if item.kind == "source_obligation" and value:
            raise ValueError("Corrections only apply when accepting an obligation")
        item.status = "dismissed"
        await _mark_obligation_decision(session, item, "dismissed")
        if item.kind == "entity_merge":
            item.expires_at = _now() + timedelta(days=30)
    elif item.kind in {"commitment_acceptance", "commitment_update"}:
        from app.models.files import Commitment
        from app.services.commitments import ensure_due_reminder, record_schedule_change
        from app.services.planning import regenerate_current_plan

        record = await session.get(Commitment, uuid.UUID(str(item.payload["commitment_id"])))
        if record is None or record.owner_user_id != item.user_id:
            raise ValueError("Commitment no longer exists")
        if record.status in {"completed", "cancelled"}:
            raise ValueError("This task is already closed")
        if decision in {"accept", RATIFY_DECISION}:
            if decision == RATIFY_DECISION:
                # GE: stamp explicit ratification before promotion;
                # commitment_held reads this stamp, generic accept
                # never writes it.
                record.data = {**(record.data or {}),
                               "breaker_ratified": True}
                session.add(record)
                await session.flush()
            old_due, old_before = record.due_at, record.not_before
            changes = item.payload.get("changes", {}) if item.kind == "commitment_update" else {}
            changes = {**changes, **{key: field for key, field in value.items() if key in {
                "title", "description", "due_at", "not_before",
            }}}
            for key, field in changes.items():
                if key in {"title", "description", "status", "due_at", "not_before"}:
                    if key == "status" and field != "cancelled":
                        continue  # A source revision must not reset the user's progress.
                    setattr(record, key, _parse_action_datetime(field) if field and key in {
                        "due_at", "not_before",
                    } else field)
            if record.due_at and record.not_before and record.due_at < record.not_before:
                raise ValueError("Due time must be on or after the available time")
            from app.services.commitments import commitment_held

            if commitment_held(record):
                # DA/BX: held never promotes by an obligation-card
                # accept and is not stamped user-confirmed; only an
                # explicit attribution decision releases it. The
                # card closes, the row stays suggested + held, and
                # brief/push keep excluding it.
                pass
            elif item.kind == "commitment_acceptance":
                # DB: same DA promotion as every accept path
                # (planned + confirmed + deadline default + reminder),
                # not a bare status flip that can leave due_at unset.
                from app.services.commitments import (
                    promote_accepted_commitment,
                )

                await promote_accepted_commitment(
                    session, record, via=str(item.id))
            else:
                record.data = {**record.data, "user_confirmed": True, "confirmed_via": str(item.id)}
            await record_schedule_change(session, record, old_due, old_before)
            item.status = "accepted"
        elif decision == "reject":
            from app.services.commitments import commitment_held

            # Integration-19 (DB x DA): rejecting an acceptance card
            # minted before quarantine must not cancel held work;
            # only the attribution decision decides a held row.
            if item.kind == "commitment_acceptance" \
                    and not commitment_held(record):
                record.status = "cancelled"
            item.status = "rejected"
        else:
            raise ValueError("Accept or reject this commitment decision")
        record.updated_at = _now()
        session.add(record)
        await ensure_due_reminder(session, record)
        await regenerate_current_plan(session, item.user_id)
    elif item.kind == "classification":
        from app.models.captures import Capture
        from app.services.jobs import refresh_capture_status

        capture = await session.get(Capture, item.source_id)
        if capture is None:
            raise ValueError("Capture no longer exists")
        if decision == "accept":
            label = str(value.get("label") or capture.classification.get("label") or "").strip()
            if not label:
                raise ValueError("Classification requires a label")
            capture.classification = {
                **capture.classification,
                "label": label,
                "confidence": 1.0,
                "needs_review": False,
                "source": "user_confirmation",
            }
            item.status = "accepted"
        elif decision == "reject":
            capture.classification = {
                **capture.classification,
                "needs_review": False,
                "rejected": True,
                "source": "user_rejection",
            }
            item.status = "rejected"
        else:
            raise ValueError("decision must be accept, reject, or dismiss")
        capture.updated_at = _now()
        session.add(capture)
        await refresh_capture_status(session, capture.id)
    elif item.kind == "memory_proposal":
        from app.services.artifacts import review_memory_proposal

        if decision not in ("accept", "reject", RATIFY_DECISION):
            raise ValueError("Memory proposals must be accepted or rejected")
        await review_memory_proposal(
            session, item.source_id,
            "accept" if decision == RATIFY_DECISION else decision,
            overrides=value)
        if decision == RATIFY_DECISION:
            from app.models.files import Commitment, MemoryProposal

            proposal = await session.get(MemoryProposal, item.source_id)
            if proposal is not None and proposal.promoted_id:
                row = await session.get(Commitment, proposal.promoted_id)
                if row is not None and row.owner_user_id == item.user_id:
                    row.data = {**(row.data or {}),
                                "breaker_ratified": True}
                    session.add(row)
                    await session.flush()
                    from app.services.commitments import (
                        ensure_due_reminder,
                    )

                    await ensure_due_reminder(session, row)
        item.status = "accepted" if decision in {
            "accept", RATIFY_DECISION} else "rejected"
    elif item.kind == "entity_merge":
        from app.services.kernel import merge_entities

        if decision == "accept":
            survivor_id = uuid.UUID(str(item.payload.get("survivor_id")))
            merged_id = uuid.UUID(str(item.payload.get("merged_id") or item.source_id))
            await merge_entities(
                session,
                survivor_id=survivor_id,
                merged_id=merged_id,
                decided_by_user_id=item.user_id,
                review_item_id=item.id,
            )
            item.status = "accepted"
            involved = {str(merged_id), str(survivor_id)}
            pending_merges = (
                await session.execute(
                    select(ReviewItem).where(
                        ReviewItem.kind == "entity_merge",
                        ReviewItem.status == "pending",
                        ReviewItem.user_id == item.user_id,
                    )
                )
            ).scalars().all()
            for other in pending_merges:
                if other.id == item.id:
                    continue
                other_merged = str(other.payload.get("merged_id") or other.source_id)
                if involved & {other_merged, str(other.payload.get("survivor_id"))}:
                    other.status = "dismissed"
                    other.decided_at = _now()
                    other.updated_at = _now()
                    session.add(other)
        elif decision == "reject":
            item.status = "rejected"
        else:
            raise ValueError("entity_merge decisions must be accept, reject, or dismiss")
    elif item.kind == "subject_continuity":
        from app.models.claims import MemoryClaim
        from app.services.subject_continuity import reconcile_subject_continuity

        claim = await session.get(MemoryClaim, uuid.UUID(item.payload["claim_id"]))
        if claim is None or claim.owner_user_id != item.user_id:
            raise ValueError("Subject observation no longer exists")
        if decision == "accept":
            if not await reconcile_subject_continuity(session, claim, confirmed=True):
                raise ValueError("Subject evidence changed or these established subjects cannot be merged")
            item.status = "accepted"
        elif decision == "reject":
            claim.data = {**claim.data, "continuity_status": "rejected"}
            session.add(claim)
            item.status = "rejected"
        else:
            raise ValueError("Choose same subject, different subjects, or later")
    elif item.kind == "entity_resolution":
        from app.services.entity_resolution import accept_candidate, reject_mention

        if decision != "reject":
            candidate_id = value.get("entity_id") or decision
            resolved = await accept_candidate(
                session,
                owner_user_id=item.user_id,
                mention_id=item.source_id,
                candidate_entity_id=uuid.UUID(str(candidate_id)),
            )
            if resolved is None:
                raise ValueError("Entity candidate no longer exists")
            item.status = "accepted"
        else:
            if not await reject_mention(
                session,
                owner_user_id=item.user_id,
                mention_id=item.source_id,
            ):
                raise ValueError("Entity mention no longer exists")
            item.status = "rejected"
    elif item.kind == "claim_confirmation":
        from app.services.reconciliation import decide_claim_confirmation

        await decide_claim_confirmation(
            session,
            owner_user_id=item.user_id,
            claim_id=item.source_id,
            decision="accept" if decision == RATIFY_DECISION else decision,
            explicit_ratification=decision == RATIFY_DECISION,
        )
        item.status = "accepted" if decision in {
            "accept", "accept_new", "confirm", RATIFY_DECISION} else "rejected"
    elif item.kind == "claim_conflict":
        from app.services.reconciliation import decide_claim_conflict

        peer_ids = [
            uuid.UUID(str(peer_id))
            for peer_id in item.payload.get("conflicting_claim_ids", [])
        ]
        await decide_claim_conflict(
            session,
            owner_user_id=item.user_id,
            claim_id=item.source_id,
            decision=decision,
            conflicting_claim_ids=peer_ids,
        )
        item.status = "rejected" if decision == "keep_existing" else "accepted"
    elif item.kind == "proposed_action":
        action = item.payload.get("action") or {}
        action_type = action.get("type")
        if decision in {"accept", RATIFY_DECISION} and \
                (item.payload or {}).get("grant_id"):
            from app.models.client_grants import ClientAccessGrant
            from app.services.client_grants import grant_is_expired, resolve_grant_areas

            try:
                grant = await session.get(
                    ClientAccessGrant, uuid.UUID(str(item.payload["grant_id"])))
            except ValueError:
                grant = None
            if grant is None or grant.owner_user_id != item.user_id \
                    or not grant.is_active or grant.revoked_at is not None:
                raise ValueError(
                    "This proposal came from an agent whose access was "
                    "revoked; it was invalidated and will not run.")
            # Re-check the grant as it stands NOW, not as it stood when
            # the proposal was staged: expiry (incl. the lifetime cap),
            # propose capability, and current area scope.
            if grant_is_expired(grant):
                raise ValueError(
                    "This proposal came from an agent whose access has "
                    "expired; it was invalidated and will not run.")
            if "propose" not in (grant.capabilities or []):
                raise ValueError(
                    "This proposal came from an agent that no longer has "
                    "propose access; it was invalidated and will not run.")
            areas, area_error = await resolve_grant_areas(session, grant, None)
            if area_error:
                raise ValueError(
                    "This proposal came from an agent whose area access "
                    "is no longer valid; it was invalidated and will not run.")
            if areas is not None:
                action_area = action.get("life_area_id")
                if item.life_area_id is not None and item.life_area_id not in areas:
                    raise ValueError(
                        "This proposal is outside its agent's current "
                        "authorized areas; it will not run.")
                if action_area is not None:
                    try:
                        parsed_area = uuid.UUID(str(action_area))
                    except (ValueError, TypeError):
                        parsed_area = None
                    if parsed_area not in areas:
                        raise ValueError(
                            "This proposal targets an area outside its "
                            "agent's current authorized areas; it will not run.")
                if item.life_area_id is None and action_area is None \
                        and action_type in {"create_commitment", "save_user_context",
                                            "create_schoolwork"}:
                    raise ValueError(
                        "This proposal has no area within its agent's "
                        "current authorized areas; it will not run.")
                if action.get("commitment_id"):
                    from app.services.context import target_visible

                    try:
                        target_id = uuid.UUID(str(action["commitment_id"]))
                    except (ValueError, TypeError):
                        target_id = None
                    visible = target_id is not None and any([
                        await target_visible(
                            session, user_id=item.user_id,
                            target_type="commitment", target_id=target_id,
                            area_id=aid)
                        for aid in areas
                    ])
                    if not visible:
                        raise ValueError(
                            "This proposal targets work outside its agent's "
                            "current authorized areas; it will not run.")
        if decision in {"accept", RATIFY_DECISION}:
            if item.source_type == "quick_intake":
                from app.services.intake import resolve_intake_review

                await resolve_intake_review(session, item, value)
            else:
                handler = _ACTION_HANDLERS.get(action_type)
                if handler is None:
                    raise ValueError(f"unsupported proposed action: {action_type!r}")
                corrected = {key: field for key, field in value.items() if key in {
                    "title", "description", "due_at", "due_date", "deadline_timezone", "not_before",
                    "kind", "course_section_id", "estimate_min_minutes", "estimate_max_minutes",
                    "new_due_at", "new_due_date", "commitment_title", "commitment_id",
                    "reminder_at", "reminder_lead_days", "reminder_lead_minutes", "reminder_local_hour",
                    "reminder_phrase", "content", "key",
                }}
                await handler(session, {**action, **corrected}, item.user_id)
            if decision == RATIFY_DECISION:
                # Stamp the row this ratification just created/
                # updated so held surfaces release exactly it.
                from app.models.files import Commitment

                _title = str((value.get("title")
                              or action.get("title")
                              or (item.payload or {}).get("title")
                              or "")).strip()
                if _title:
                    _rows = list((await session.execute(
                        select(Commitment).where(
                            Commitment.owner_user_id == item.user_id,
                            Commitment.title == _title,
                            col(Commitment.status).in_(
                                ["planned", "in_progress", "suggested"]),
                        ).order_by(
                            col(Commitment.created_at).desc())
                    )).scalars())
                    if _rows:
                        _rows[0].data = {
                            **(_rows[0].data or {}),
                            "breaker_ratified": True}
                        session.add(_rows[0])
                        await session.flush()
                        from app.services.commitments import (
                            ensure_due_reminder,
                        )

                        await ensure_due_reminder(session, _rows[0])
            item.status = "accepted"
        elif decision == "reject":
            item.status = "rejected"
        else:
            item.status = "dismissed"
    elif item.kind == "commitment_revision":
        from app.models.files import Commitment
        from app.services.commitments import ensure_due_reminder

        replacement = await session.get(Commitment, item.source_id)
        previous_id = item.payload.get("previous_commitment_id")
        previous = await session.get(Commitment, uuid.UUID(previous_id)) if previous_id else None
        if replacement is None or replacement.owner_user_id != item.user_id:
            raise ValueError("Replacement commitment no longer exists")
        if previous is not None and previous.owner_user_id != item.user_id:
            raise ValueError("Previous commitment no longer exists")
        if decision in {"accept", RATIFY_DECISION}:
            replacement.status = item.payload.get("previous_status") or "planned"
            replacement.data = {
                **replacement.data, "requires_review": False,
                **({"breaker_ratified": True}
                   if decision == RATIFY_DECISION else {})}
            await ensure_due_reminder(session, replacement,
                                      payload={"type": "commitment_reminder", "revision_reviewed": True})
            item.status = "accepted"
        elif decision == "reject":
            replacement.status = "cancelled"
            if previous is not None:
                previous.status = item.payload.get("previous_status") or "suggested"
                previous.superseded_by = None
                previous.updated_at = _now()
                session.add(previous)
            source_link_id = item.payload.get("academic_source_link_id")
            previous_work_id = item.payload.get("previous_academic_work_id")
            if source_link_id and previous_work_id:
                from app.models.school import AcademicSourceLink

                source_link = await session.get(AcademicSourceLink, uuid.UUID(source_link_id))
                if source_link is None or source_link.owner_user_id != item.user_id:
                    raise ValueError("School source link no longer exists")
                source_link.object_id = uuid.UUID(previous_work_id)
                source_link.updated_at = _now()
                session.add(source_link)
            item.status = "rejected"
        else:
            raise ValueError("Commitment revisions must be accepted or rejected")
        replacement.updated_at = _now()
        session.add(replacement)
    elif item.kind == "progress_inference":
        from app.models.files import CommitmentProgress

        progress = await session.get(CommitmentProgress, item.source_id)
        if progress is None or progress.owner_user_id != item.user_id:
            raise ValueError("Progress observation no longer exists")
        if decision == "accept":
            progress.confirmation_state = "confirmed"
            item.status = "accepted"
        elif decision == "reject":
            progress.confirmation_state = "rejected"
            item.status = "rejected"
        else:
            raise ValueError("Progress inference must be accepted or rejected")
        session.add(progress)
    elif item.kind == "academic_result":
        if decision == "accept":
            item.status = "accepted"
        elif decision == "reject":
            item.status = "rejected"
        else:
            raise ValueError("Academic results must be accepted or rejected")
    elif item.kind in {"processing_quality", "capture_processing_failure", "reader_abstention"}:
        # Loud-failure item: retry the read, type obligations in by hand, or
        # (legacy quality items) acknowledge and keep the original as is.
        from app.models.captures import Capture, CaptureArtifact
        from app.services.capture_failures import (
            add_manual_obligations,
            retry_artifact_processing,
        )

        capture = await session.get(Capture, item.capture_id) if item.capture_id else None
        if capture is None and item.source_type == "capture_failure":
            capture = await session.get(Capture, item.source_id)
        if capture is None and (item.payload or {}).get("file_id"):
            link = (await session.execute(select(CaptureArtifact).where(
                CaptureArtifact.file_id == uuid.UUID(str(item.payload["file_id"])),
            ))).scalars().first()
            capture = await session.get(Capture, link.capture_id) if link else None
        rescues = (item.payload or {}).get("rescue_obligations") or []
        if decision in {"accept", RATIFY_DECISION} and \
                item.kind == "reader_abstention" and rescues:
            # Coverage rescue (AR): accept tracks the verbatim dated
            # line(s) the reader missed, through the same manual-entry
            # path (dedupe, privacy policy, reminders) as typing them in.
            if capture is None or capture.user_id != item.user_id:
                raise ValueError("Source capture is no longer available")
            results = await add_manual_obligations(session, capture, [
                {"title": r["title"], "due_date": r["due_date"],
                 "description": r.get("line") or r["title"]}
                for r in rescues if r.get("title") and r.get("due_date")])
            for result in results:
                record = result["commitment"]
                if (record.data or {}).get("source") == "manual_entry":
                    record.data = {**(record.data or {}),
                                   "source": "coverage_rescue",
                                   **({"breaker_ratified": True}
                                      if decision == RATIFY_DECISION
                                      else {})}
                    session.add(record)
            await session.flush()
            for result in results:
                from app.services.commitments import ensure_due_reminder

                await ensure_due_reminder(session, result["commitment"])
            item.payload = {
                **(item.payload or {}),
                "resolved_by": "coverage_rescue",
                "commitment_id": (str(results[0]["commitment"].id)
                                  if results else None),
                "manual_commitment_ids": [
                    str(r["commitment"].id) for r in results],
            }
            item.status = "accepted"
        elif decision == "accept" and item.kind in {
                "processing_quality", "reader_abstention"}:
            # Acknowledged: original stays saved, nothing tracked by hand.
            # (capture_processing_failure keeps retry/manual/dismiss only —
            # an unreadable photo must not be accept-cleared silently.)
            item.payload = {**(item.payload or {}), "resolved_by": "acknowledged"}
            item.status = "accepted"
        elif decision == "retry":
            if capture is None or capture.user_id != item.user_id:
                raise ValueError("Source capture is no longer available to retry")
            try:
                await retry_artifact_processing(session, capture)
            except ValueError:
                # No artifact to re-read (e.g. interpretation of a note):
                # queue a fresh interpretation of the preserved evidence.
                from app.core.config import settings

                if capture.kind == "note" and not settings.INCREMENTAL_INTELLIGENCE_ENABLED:
                    from app.services.note_reading import ensure_note_reading_job

                    # Clear the unavailable marker so the reader runs again.
                    capture.classification = {
                        **capture.classification,
                        "reading": {"status": "pending"},
                        "actions": {"status": "waiting_for_understanding"},
                    }
                    session.add(capture)
                    await ensure_note_reading_job(session, capture)
                else:
                    from app.services.incremental import queue_mature_scopes, request_reconsideration

                    await request_reconsideration(
                        session, owner=item.user_id, area=None,
                        sources=[("capture", capture.id)], mode="incremental",
                        request_key=f"inbox-retry:{item.id}:{uuid.uuid4()}",
                    )
                    await queue_mature_scopes(session)
            item.payload = {**item.payload, "resolved_by": "retry_requested"}
            item.status = "accepted"
        elif decision == "manual_entry":
            if capture is None or capture.user_id != item.user_id:
                raise ValueError("Source capture is no longer available for manual entry")
            obligations = value.get("obligations")
            if not obligations and value.get("title"):
                obligations = [{key: value[key] for key in
                                ("title", "due_date", "due_at", "description", "deadline_timezone")
                                if value.get(key)}]
            if not isinstance(obligations, list) or not obligations:
                raise ValueError(
                    "manual_entry requires value.obligations: [{title, due_date?, due_at?}]"
                )
            results = await add_manual_obligations(session, capture, obligations)
            item.payload = {
                **item.payload,
                "resolved_by": "manual_entry",
                "manual_commitment_ids": [str(r["commitment"].id) for r in results],
            }
            item.status = "accepted"
        else:
            raise ValueError("Choose retry, manual_entry, accept, or dismiss")
    elif item.kind == "calendar_course_resolution":
        from app.models.ingest import Event
        from app.models.school import CourseSection
        from app.services.school import create_class_meeting

        try:
            course_id = uuid.UUID(decision)
        except ValueError as exc:
            raise ValueError("Choose one of the suggested courses") from exc
        course = await session.get(CourseSection, course_id)
        event = await session.get(Event, item.source_id)
        if course is None or course.owner_user_id != item.user_id:
            raise ValueError("Course no longer exists")
        if event is None or event.owner_user_id != item.user_id:
            raise ValueError("Calendar event no longer exists")
        await create_class_meeting(
            session,
            owner_user_id=item.user_id,
            course_section_id=course.id,
            scheduled_start_at=event.start_time,
            scheduled_end_at=event.end_time,
            source_event_id=event.id,
            data={"calendar_title": (event.data or {}).get("title"), "matching_method": "user"},
        )
        item.status = "accepted"
    elif item.kind == "source_obligation":
        from app.services.commitments import confirm_source_obligation

        if decision == "accept" and (item.payload or {}).get("cancellation"):
            if value:
                raise ValueError("Corrections do not apply to a cancellation")
            from app.models.files import Commitment
            from app.services.commitments import ensure_due_reminder

            target_id = uuid.UUID(str(item.payload["cancellation"]["commitment_id"]))
            record = await session.get(Commitment, target_id)
            if record is None or record.owner_user_id != item.user_id:
                raise ValueError("Commitment no longer exists")
            if record.subject_id is not None:
                # Sealed since the card surfaced: consent withdrawal
                # stops writes into the partition, cancellation
                # included (Y wall; shape/inbox accept re-checks too).
                from app.services.subjects import require_open_subject

                await require_open_subject(
                    session, item.user_id, record.subject_id)
            if record.status not in {"completed", "cancelled"}:
                from app.services.commitments import append_status_event

                record.status = "cancelled"
                record.data = {
                    **(record.data or {}),
                    "cancelled_via_review_item": str(item.id),
                    "cancellation_quote": item.summary,
                }
                append_status_event(
                    record, "cancelled",
                    observed_at=(item.payload.get("cancellation") or {})
                    .get("observed_at") or _now().isoformat(),
                    source="cancellation_card_accepted",
                    quote=item.summary)
                record.updated_at = _now()
                session.add(record)
                await session.flush()
                # Terminal status retires the armed reminder.
                await ensure_due_reminder(session, record)
            item.payload = {**item.payload, "commitment_id": str(record.id)}
            item.status = "accepted"
            await _mark_obligation_decision(session, item, "accepted")
            await _dismiss_pending_cards_for_title(
                session, item, record.title, reason="cancelled")
        elif decision == "accept" and (item.payload or {}).get("reinstatement"):
            if value:
                raise ValueError("Corrections do not apply to a reinstatement")
            from app.models.files import Commitment
            from app.services.commitments import (
                append_status_event,
                ensure_due_reminder,
            )

            target_id = uuid.UUID(
                str(item.payload["reinstatement"]["commitment_id"]))
            record = await session.get(Commitment, target_id)
            if record is None or record.owner_user_id != item.user_id:
                raise ValueError("Commitment no longer exists")
            if record.subject_id is not None:
                from app.services.subjects import require_open_subject

                await require_open_subject(
                    session, item.user_id, record.subject_id)
            if record.status == "cancelled":
                record.status = "planned"
                append_status_event(
                    record, "reinstated",
                    observed_at=(item.payload.get("reinstatement") or {})
                    .get("observed_at") or _now().isoformat(),
                    source="reinstatement_card_accepted",
                    quote=item.summary)
                record.updated_at = _now()
                session.add(record)
                await session.flush()
                await ensure_due_reminder(session, record)
            item.payload = {**item.payload, "commitment_id": str(record.id)}
            item.status = "accepted"
            await _mark_obligation_decision(session, item, "accepted")
        elif decision in {"accept", RATIFY_DECISION}:
            value = dict(value)
            acknowledged = bool(value.pop("acknowledge_pending_conflict", False))
            correction = validate_obligation_correction(value)
            if not acknowledged and not correction:
                # A stale source must not silently redate work a newer
                # source already set (pending sibling or accepted move).
                preview = (await obligation_previews(session, [item])).get(item.id) or {}
                conflict = preview.get("pending_conflict") or {}
                if conflict and not conflict.get("this_is_newest_source"):
                    siblings = ", ".join(
                        f"{sibling['due_date']} (observed {sibling.get('observed_at')})"
                        for sibling in conflict.get("siblings") or [])
                    raise ValueError(
                        f"Conflicting pending sources for this obligation: this "
                        f"source says {preview.get('due_date')}, newer source(s) "
                        f"say {siblings}. Accept the newest source, correct the "
                        f"date, or resend with "
                        f"value.acknowledge_pending_conflict=true to use this date.")
                moved = preview.get("moved_deadline") or {}
                if moved.get("match") == "confident" and moved.get("date_changed"):
                    from app.models.files import Commitment

                    record_row = await session.get(
                        Commitment, uuid.UUID(str(moved["commitment_id"])))
                    source_observed = (record_row.data or {}).get(
                        "deadline_observed_at") or (record_row.data or {}).get(
                        "observed_at") if record_row else None
                    if source_observed and preview.get("observed_at") and \
                            str(preview["observed_at"]) < str(source_observed):
                        raise ValueError(
                            f"This source (observed {preview['observed_at']}, due "
                            f"{preview.get('due_date')}) is older than the source "
                            f"that set the current deadline {moved.get('from_due_date')} "
                            f"(observed {source_observed}). Accepting would move it "
                            f"back. Correct the date, or resend with "
                            f"value.acknowledge_pending_conflict=true to use this date.")
            # Deliberate single accept is the owner confirming a flagged
            # fuzzy/intent-misclassified card; bulk-accept never reaches
            # here for those (preview blockers). Record the override on
            # the claim so confirm can distinguish it from reader output.
            from app.models.claims import MemoryClaim

            claim = await session.get(MemoryClaim, item.source_id)
            if claim is not None and claim.owner_user_id == item.user_id:
                proposal = dict((claim.data or {}).get("proposed_action") or {})
                if proposal and (
                    proposal.get("intent") != "obligation"
                    or proposal.get("operation", "track") != "track"
                    or not (claim.data or {}).get("grounding_exact")
                ):
                    proposal["intent"] = "obligation"
                    proposal["operation"] = "track"
                    claim.data = {
                        **claim.data, "proposed_action": proposal,
                        "user_confirmed_obligation": True,
                    }
                    session.add(claim)
                    await session.flush()
            record = await confirm_source_obligation(
                session, owner=item.user_id, claim_id=item.source_id,
                area_id=item.life_area_id, correction=correction or None,
                explicit_ratification=decision == RATIFY_DECISION,
            )
            payload = {**item.payload, "commitment_id": str(record.id)}
            if correction:
                # Audit: what the user changed and what extraction had said.
                payload["correction"] = (record.data or {}).get("user_correction") or correction
            item.payload = payload
            item.status = "accepted"
            await _mark_obligation_decision(session, item, "accepted")
            if record.due_at is not None or (record.data or {}).get("due_date"):
                # A dated acceptance covers the dateless split-board card
                # for the same work; it must not linger pending forever.
                await _dismiss_pending_cards_for_title(
                    session, item, record.title,
                    reason="superseded_by_dated_card", dateless_only=True)
        elif decision == "reject":
            if value:
                raise ValueError("Corrections only apply when accepting an obligation")
            item.status = "rejected"
            await _mark_obligation_decision(session, item, "rejected")
        else:
            raise ValueError(
                "Source obligations must be accepted, explicitly "
                "ratified (ratify_consequential), or rejected")
    elif item.kind == "note_actions":
        from app.models.captures import Capture
        from app.models.intelligence import MemoryReading
        from app.services.reading_memory import reconcile_reading_actions

        reading = await session.get(MemoryReading, item.source_id)
        capture = await session.get(Capture, item.capture_id) if item.capture_id else None
        if reading is None or capture is None or reading.is_superseded or capture.user_id != item.user_id:
            raise ValueError("The source note is no longer available")
        if decision in {"accept", RATIFY_DECISION}:
            await reconcile_reading_actions(session, reading=reading, capture=capture, approved=True)
            item.status = "accepted"
        else:
            item.status = "rejected" if decision == "reject" else "dismissed"
    elif item.kind == "note_reading":
        from app.services.note_reading import apply_reading_review

        if decision in {"acknowledge", "accept"}:
            await apply_reading_review(session, item, acknowledge=True)
            item.status = "accepted"
        elif decision in {"dismiss", "reject"}:
            await apply_reading_review(session, item, acknowledge=False)
            item.status = "dismissed"
        else:
            raise ValueError("A note reading review must be acknowledged or dismissed")
    else:
        raise ValueError(f"Unsupported review kind: {item.kind}")

    item.decided_at = _now()
    item.updated_at = _now()
    context = gate_context or {}
    stamp_gate_outcome(item, log_gate_outcome(
        "review_decision", decision,
        score=context.get("score", item.confidence),
        threshold=CONFIDENT_CONFIDENCE_THRESHOLD
        if item.kind == "source_obligation" else None,
        blockers=context.get("blockers") or [],
        flags=context.get("flags") or [],
        item_kind=item.kind,
        via=context.get("via") or "single",
        model=context.get("model"),
        prompt_version=context.get("prompt_version"),
        reader_confidence_raw=context.get("reader_confidence_raw",
                                          context.get("score")),
        subject_type=item.source_type, subject_id=str(item.source_id),
    ))
    session.add(item)
    session.add(ReviewDecision(review_item_id=item.id, decision=decision, value=value))
    await session.flush()
    # Close the ask-ledger row this verdict answers (§1); answering does
    # not refill the rolling budget windows.
    from app.services.amendments import record_ask_verdict, review_ask_class

    if review_ask_class(item) is not None:
        verdict = (
            "ratified" if item.status == "accepted"
            else "rejected" if item.status == "rejected"
            else "deferred"
        )
        await record_ask_verdict(
            session, item.user_id, subject_type="review_item",
            subject_id=item.id, verdict=verdict,
        )
    if item.kind in {"source_obligation", "note_actions"} and item.capture_id:
        # Tracking this capture's obligation retires its abstention hint.
        from app.services.abstention import resolve_abstention

        await resolve_abstention(session, item.capture_id)
    if item.kind in {
        "source_obligation", "claim_confirmation", "commitment_acceptance",
    }:
        # Decided items leave the escalation digest/lead immediately — it
        # must never nag "not yet accepted" about work just decided (AT).
        from app.services.escalation import prune_escalation_digests

        await prune_escalation_digests(
            session, item.user_id, remove_review_item_ids={str(item.id)},
        )


def _parse_action_datetime(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


async def _find_active_commitment(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    commitment_id: object = None,
    commitment_title: object = None,
):
    from app.models.files import Commitment

    if commitment_id:
        record = await session.get(Commitment, uuid.UUID(str(commitment_id)))
        if record is None or record.owner_user_id != owner_user_id:
            raise ValueError("Commitment no longer exists")
        if record.status in {"completed", "cancelled"}:
            raise ValueError("This commitment is already closed")
        return record
    title = str(commitment_title or "").strip()
    if not title:
        raise ValueError("Specify commitment_id or commitment_title")
    matches = (
        await session.execute(
            select(Commitment)
            .where(Commitment.owner_user_id == owner_user_id)
            .where(Commitment.status.in_(["suggested", "planned", "in_progress"]))
            .where(Commitment.title.ilike(f"%{title}%"))
            .order_by(col(Commitment.created_at).desc())
            .limit(2)
        )
    ).scalars().all()
    if not matches:
        raise ValueError(f"no commitment matching {title!r}")
    if len(matches) != 1:
        raise ValueError("More than one active task matches; choose an exact task before updating")
    return matches[0]


def _extract_reminder_fields(action: dict) -> dict:
    from app.services.commitments import parse_reminder_spec

    fields: dict = {}
    phrase = action.get("reminder_phrase") or action.get("reminder_quote")
    if phrase:
        parsed = parse_reminder_spec(str(phrase))
        fields["reminder_quote"] = str(phrase)[:500]
        if "lead_days" in parsed:
            fields["reminder_lead_days"] = parsed["lead_days"]
        if "lead_minutes" in parsed:
            fields["reminder_lead_minutes"] = parsed["lead_minutes"]
        if "local_hour" in parsed:
            fields["reminder_local_hour"] = parsed["local_hour"]
    if action.get("reminder_at"):
        fields["reminder_at"] = _parse_action_datetime(action["reminder_at"]).isoformat()
    if action.get("reminder_lead_days") is not None:
        days = int(action["reminder_lead_days"])
        if not 0 <= days <= 60:
            raise ValueError("reminder_lead_days must be between 0 and 60")
        fields["reminder_lead_days"] = days
    if action.get("reminder_lead_minutes") is not None:
        minutes = int(action["reminder_lead_minutes"])
        if not 0 <= minutes <= 60 * 24 * 60:
            raise ValueError("reminder_lead_minutes must be between 0 and 86400")
        fields["reminder_lead_minutes"] = minutes
    if action.get("reminder_local_hour") is not None:
        hour = int(action["reminder_local_hour"])
        if not 0 <= hour <= 23:
            raise ValueError("reminder_local_hour must be between 0 and 23")
        fields["reminder_local_hour"] = hour
    return fields


def _validate_timezone(value: object) -> str:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    tz_name = str(value or "UTC").strip() or "UTC"
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValueError(f"Unknown timezone: {tz_name!r}") from exc
    return tz_name


async def _create_commitment(
    session: AsyncSession,
    action: dict,
    owner_user_id: uuid.UUID,
) -> None:
    from datetime import date as date_type

    from app.models.files import Commitment
    from app.services.commitments import apply_deadline_default, ensure_due_reminder
    from app.services.context import get_owned_area, link_target
    from app.services.planning import regenerate_current_plan

    title = str(action.get("title") or "").strip()
    if not title:
        raise ValueError("create_commitment requires a title")
    due_at = _parse_action_datetime(action["due_at"]) if action.get("due_at") else None
    due_date = str(action["due_date"]).strip() if action.get("due_date") else None
    if due_date:
        date_type.fromisoformat(due_date)
    not_before = _parse_action_datetime(action["not_before"]) if action.get("not_before") else None
    if due_at and not_before and due_at < not_before:
        raise ValueError("Due time must be on or after the available time")
    reminder_fields = _extract_reminder_fields(action)
    data: dict = {
        "source": "proposed_action",
        "user_confirmed": True,
        "deadline_timezone": _validate_timezone(action.get("deadline_timezone")),
        **reminder_fields,
    }
    if due_date and due_at is None:
        data["due_date"] = due_date
        data["date_precision"] = "date"
    elif due_at is not None:
        data["date_precision"] = "datetime"
    if action.get("fulfillment_action") in {"submit", "send", "deliver", "pay"}:
        data["fulfillment_action"] = action["fulfillment_action"]
    if reminder_fields:
        data["explicit_reminder_requested"] = True
    subject_id = None
    if action.get("subject_id"):
        from app.services.subjects import require_open_subject

        # Consent is re-checked at ratification time, not proposal time:
        # a subject sealed in between must not gain new commitments.
        subject = await require_open_subject(
            session, owner_user_id, uuid.UUID(str(action["subject_id"])))
        subject_id = subject.id
    record = Commitment(
        owner_user_id=owner_user_id,
        subject_id=subject_id,
        title=title[:500],
        description=str(action["description"]).strip()[:4000] if action.get("description") else None,
        status="planned",
        due_at=due_at,
        not_before=not_before,
        data=data,
    )
    session.add(record)
    await session.flush()
    if action.get("life_area_id"):
        area_id = uuid.UUID(str(action["life_area_id"]))
        if await get_owned_area(session, area_id, owner_user_id) is None:
            raise ValueError("Life Area not found")
        await link_target(session, area_id, "commitment", record.id, source="proposed_action")
    await apply_deadline_default(session, record)
    await ensure_due_reminder(session, record)
    await regenerate_current_plan(session, owner_user_id)


async def _set_reminder(
    session: AsyncSession,
    action: dict,
    owner_user_id: uuid.UUID,
) -> None:
    from app.services.commitments import ensure_due_reminder

    commitment = await _find_active_commitment(
        session,
        owner_user_id,
        commitment_id=action.get("commitment_id"),
        commitment_title=action.get("commitment_title"),
    )
    reminder_fields = _extract_reminder_fields(action)
    if not reminder_fields and commitment.due_at is None and not (commitment.data or {}).get("due_date"):
        raise ValueError("set_reminder requires a reminder time/offset or a commitment with a deadline")
    if (
        commitment.due_at is None
        and not (commitment.data or {}).get("due_date")
        and not reminder_fields.get("reminder_at")
    ):
        raise ValueError("Commitment has no deadline; specify an exact reminder_at timestamp")
    data = dict(commitment.data or {})
    for key in (
        "reminder_at",
        "reminder_lead_days",
        "reminder_lead_minutes",
        "reminder_local_hour",
        "reminder_quote",
    ):
        data.pop(key, None)
    data.pop("reminder_disabled", None)
    data.pop("reminder_default", None)
    data.pop("reminder_instruction_id", None)
    data.update(reminder_fields)
    data["explicit_reminder_requested"] = True
    data["user_confirmed"] = True
    if action.get("deadline_timezone"):
        data["deadline_timezone"] = _validate_timezone(action["deadline_timezone"])
    commitment.data = data
    commitment.updated_at = _now()
    session.add(commitment)
    await ensure_due_reminder(session, commitment)


async def _save_user_context(
    session: AsyncSession,
    action: dict,
    owner_user_id: uuid.UUID,
) -> None:
    from app.services.assistant_context import declare_user_context

    kind = str(action.get("kind") or "preference").strip()
    key = str(action.get("key") or "").strip()
    content = str(action.get("content") or "").strip()
    visibility = str(action.get("visibility") or "global").strip()
    area_id = uuid.UUID(str(action["life_area_id"])) if action.get("life_area_id") else None
    await declare_user_context(
        session,
        owner_user_id=owner_user_id,
        kind=kind,
        key=key,
        content=content,
        area_id=area_id,
        visibility=visibility,
    )


async def _cancel_commitment(
    session: AsyncSession,
    action: dict,
    owner_user_id: uuid.UUID,
) -> None:
    from app.services.commitments import ensure_due_reminder

    commitment = await _find_active_commitment(
        session,
        owner_user_id,
        commitment_id=action.get("commitment_id"),
        commitment_title=action.get("commitment_title"),
    )
    commitment.status = "cancelled"
    commitment.updated_at = _now()
    session.add(commitment)
    await ensure_due_reminder(session, commitment)


async def _reschedule_commitment(
    session: AsyncSession,
    action: dict,
    owner_user_id: uuid.UUID,
) -> None:
    from datetime import date as date_type

    from app.services.commitments import ensure_due_reminder, record_schedule_change

    new_due_at = action.get("new_due_at")
    new_due_date = action.get("new_due_date")
    if not new_due_at and not new_due_date:
        raise ValueError("reschedule_commitment requires new_due_at or new_due_date")
    commitment = await _find_active_commitment(
        session,
        owner_user_id,
        commitment_id=action.get("commitment_id"),
        commitment_title=action.get("commitment_title"),
    )
    previous_due_at, previous_not_before = commitment.due_at, commitment.not_before
    previous_due_date = (commitment.data or {}).get("due_date")
    data = {**(commitment.data or {}), "requires_review": False, "rescheduled_by": "proposed_action"}
    if new_due_at:
        commitment.due_at = _parse_action_datetime(new_due_at)
        data.pop("due_date", None)
        data["date_precision"] = "datetime"
    else:
        parsed_date = str(new_due_date).strip()
        date_type.fromisoformat(parsed_date)
        commitment.due_at = None
        data["due_date"] = parsed_date
        data["date_precision"] = "date"
        if action.get("deadline_timezone"):
            data["deadline_timezone"] = _validate_timezone(action["deadline_timezone"])
    if commitment.due_at and commitment.not_before and commitment.due_at < commitment.not_before:
        raise ValueError("Due time must be on or after the available time")
    commitment.data = data
    commitment.updated_at = _now()
    session.add(commitment)
    await record_schedule_change(
        session, commitment, previous_due_at, previous_not_before, previous_due_date=previous_due_date
    )
    await ensure_due_reminder(session, commitment)


async def _create_schoolwork(
    session: AsyncSession,
    action: dict,
    owner_user_id: uuid.UUID,
) -> None:
    from app.models.files import Commitment, Notification, PlanBlock
    from app.models.school import AcademicWork
    from app.services.commitments import ensure_due_reminder
    from app.services.context import copy_context, copy_policy
    from app.services.school import create_academic_work, owned_course

    course_id = uuid.UUID(str(action.get("course_section_id")))
    course = await owned_course(session, course_id, owner_user_id)
    if course is None:
        raise ValueError("Course no longer exists")
    source_file_id = action.get("source_file_id")
    evidence_span_id = action.get("evidence_span_id")
    data = {
        "source": "academic_extraction",
        "source_file_id": source_file_id,
        "evidence_span_id": evidence_span_id,
        "date_precision": action.get("date_precision"),
        "original_due_phrase": action.get("original_due_phrase"),
        "timezone_assumption": action.get("timezone_assumption"),
        "extraction_confidence": action.get("confidence"),
        "observed_at": action.get("observed_at"),
    }
    due_at = _parse_action_datetime(action["due_at"]) if action.get("due_at") else None
    existing_id = action.get("existing_commitment_id")
    if existing_id:
        commitment = await session.get(Commitment, uuid.UUID(str(existing_id)))
        work = (await session.execute(select(AcademicWork).where(
            AcademicWork.commitment_id == uuid.UUID(str(existing_id)), AcademicWork.course_section_id == course.id,
            AcademicWork.owner_user_id == owner_user_id,
        ))).scalars().first()
        if commitment is None or commitment.owner_user_id != owner_user_id or work is None:
            raise ValueError("Original schoolwork is unavailable")
        if commitment.status in {"completed", "cancelled"}:
            raise ValueError("This obligation has already been resolved")
        if commitment.due_at != due_at:
            history = list(commitment.data.get("due_history", []))
            history.append({"due_at": commitment.due_at.isoformat() if commitment.due_at else None,
                            "changed_at": _now().isoformat(), "source_file_id": source_file_id})
            data["due_history"] = history
            for model in (Notification, PlanBlock):
                children = (await session.execute(select(model).where(model.commitment_id == commitment.id))).scalars()
                for child in children:
                    if child.status in {"pending", "suggested", "accepted"}:
                        child.status = "cancelled"
                        session.add(child)
        commitment.due_at, commitment.updated_at = due_at, _now()
        commitment.data = {**commitment.data, **data, "requires_review": False}
        session.add(commitment)
        if source_file_id:
            for target_type, target_id in (("commitment", commitment.id), ("academic_work", work.id)):
                await copy_policy(session, user_id=owner_user_id, from_type="file_attachment",
                                  from_id=uuid.UUID(str(source_file_id)), to_type=target_type, to_id=target_id)
        await ensure_due_reminder(session, commitment)
        return
    work, commitment = await create_academic_work(
        session,
        owner_user_id=owner_user_id,
        course_section_id=course.id,
        title=str(action.get("title") or "").strip(),
        description=action.get("description"),
        kind=str(action.get("kind") or "assignment"),
        due_at=due_at,
        not_before=(
            _parse_action_datetime(action["not_before"])
            if action.get("not_before")
            else None
        ),
        estimate_min_minutes=action.get("estimate_min_minutes"),
        estimate_max_minutes=action.get("estimate_max_minutes"),
        estimate_source="academic_extraction",
        data=data,
        existing_commitment_id=(
            uuid.UUID(str(action["reuse_commitment_id"])) if action.get("reuse_commitment_id") else None
        ),
    )
    if source_file_id:
        commitment.source_file_id = uuid.UUID(str(source_file_id))
    commitment.status = "planned"
    commitment.data = {**commitment.data, "requires_review": False}
    session.add(work)
    session.add(commitment)
    if source_file_id:
        for target_type, target_id in (("commitment", commitment.id), ("academic_work", work.id)):
            await copy_context(session, from_type="file_attachment", from_id=uuid.UUID(str(source_file_id)),
                               to_type=target_type, to_id=target_id)
            await copy_policy(session, user_id=owner_user_id, from_type="file_attachment",
                              from_id=uuid.UUID(str(source_file_id)), to_type=target_type, to_id=target_id)


_ACTION_HANDLERS: dict[str, object] = {
    "create_commitment": _create_commitment,
    "set_reminder": _set_reminder,
    "reschedule_commitment": _reschedule_commitment,
    "save_user_context": _save_user_context,
    "cancel_commitment": _cancel_commitment,
    "create_schoolwork": _create_schoolwork,
}

SUPPORTED_PROPOSED_ACTIONS: frozenset[str] = frozenset(_ACTION_HANDLERS)


async def suggest_entity_merges(session: AsyncSession, user_id: uuid.UUID, limit: int = 25) -> int:
    """Scan current entities for identity-key collisions and lookalike names.

    Tiers, all deterministic:
      0. exact alias-key collisions (existing behavior)
      1. token prefix-containment ("calc 12" vs "Calculus 12")
      2. near-typos via edit distance ("Calulus 12" vs "Calculus 12")
      3. fuzzy name similarity (SequenceMatcher)
    Never auto-merges; suggestions land in the user's Inbox as review items.
    """
    entities = (
        await session.execute(
            select(Entity)
            .where(Entity.is_superseded == False, Entity.owner_user_id == user_id)
            .limit(5000)
        )
    ).scalars().all()
    candidates: dict[frozenset[str], tuple[Entity, Entity, float, str]] = {}

    def record(survivor: Entity, merged: Entity, confidence: float, matched: str) -> None:
        if survivor.id == merged.id:
            return
        if _known_distinct_identities(survivor, merged):
            return
        key = frozenset({str(survivor.id), str(merged.id)})
        prior = candidates.get(key)
        if prior is None or confidence > prior[2]:
            candidates[key] = (survivor, merged, confidence, matched)

    for first, second, confidence, matched in await _exact_key_pairs(session, entities):
        record(first, second, confidence, matched)
    for first, second, confidence, matched in await _fuzzy_pairs(entities):
        record(first, second, confidence, matched)

    blocked = await _blocked_pairs(session, user_id)
    pairs = [
        (survivor, merged, confidence, matched)
        for key, (survivor, merged, confidence, matched) in candidates.items()
        if key not in blocked
    ]
    pairs.sort(key=lambda item: item[2], reverse=True)

    suggested = 0
    for survivor, merged, confidence, matched in pairs[:limit]:
        item = await _upsert_merge_item(
            session, user_id, survivor, merged, confidence, matched)
        suggested += int(item is not None)
    return suggested


async def suggest_entity_merges_for(
    session: AsyncSession,
    user_id: uuid.UUID,
    entity_id: uuid.UUID,
    limit: int = 3,
) -> int:
    """Match one freshly-created entity against current same-type entities."""
    entity = await session.get(Entity, entity_id)
    if entity is None or entity.is_superseded or _generic_name(entity.name):
        return 0
    peers = (
        await session.execute(
            select(Entity)
            .where(
                Entity.is_superseded == False,
                Entity.entity_type == entity.entity_type,
                Entity.owner_user_id == user_id,
            )
            .limit(5000)
        )
    ).scalars().all()
    blocked = await _blocked_pairs(session, user_id)
    scored: list[tuple[Entity, float, str]] = []
    for peer in peers:
        if peer.id == entity.id or _generic_name(peer.name):
            continue
        if _known_distinct_identities(entity, peer):
            continue
        key = frozenset({str(entity.id), str(peer.id)})
        if key in blocked:
            continue
        confidence, matched = _name_similarity(entity.name, peer.name)
        if confidence is None:
            continue
        scored.append((peer, confidence, matched))
    scored.sort(key=lambda item: item[1], reverse=True)

    suggested = 0
    for peer, confidence, matched in scored[:limit]:
        survivor, merged = _ordered_pair(entity, peer)
        item = await _upsert_merge_item(
            session, user_id, survivor, merged, confidence, matched)
        suggested += int(item is not None)
    return suggested


_GENERIC_TOKENS = {
    "note", "notes", "meeting", "meetings", "session", "sessions", "untitled",
    "document", "doc", "file", "files", "folder", "new", "default", "unknown",
    "general", "misc", "other", "home", "temp", "todo", "inbox", "draft",
}
_SECTION_QUALIFIERS = {
    "lab", "lecture", "discussion", "recitation", "section", "studio",
    "seminar", "tutorial", "class", "online",
}


def _tokens(name: str) -> list[str]:
    return text_tokens(name)


def _known_distinct_identities(first: Entity, second: Entity) -> bool:
    return bool(
        first.identity_namespace
        and first.identity_namespace == second.identity_namespace
        and first.external_identity
        and second.external_identity
        and first.external_identity != second.external_identity
    )


def _strip(name: str) -> str:
    return slugify(name, separator="")


def _generic_name(name: str | None) -> bool:
    tokens = _tokens(name or "")
    if not tokens:
        return True
    if all(len(token) < 4 for token in tokens) and len("".join(tokens)) < 6:
        return True
    return all(token in _GENERIC_TOKENS or token.isdigit() for token in tokens)


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for index_a, char_a in enumerate(a, 1):
        current = [index_a]
        for index_b, char_b in enumerate(b, 1):
            current.append(
                min(
                    current[-1] + 1,
                    previous[index_b] + 1,
                    previous[index_b - 1] + (char_a != char_b),
                )
            )
        previous = current
    return previous[-1]


def _name_similarity(name_a: str | None, name_b: str | None) -> tuple[float | None, str]:
    """Deterministic lookalike score for two names, with a reason label."""
    if not name_a or not name_b:
        return None, "missing"
    tokens_a, tokens_b = _tokens(name_a), _tokens(name_b)
    if tokens_a == tokens_b:
        return None, "identical"
    shorter, longer = (tokens_a, tokens_b) if len(tokens_a) <= len(tokens_b) else (tokens_b, tokens_a)

    leftover = _prefix_contained(shorter, longer)
    if leftover is not None:
        extras = [token for token in leftover if not token.isdigit()]
        if extras and all(token in _SECTION_QUALIFIERS for token in extras):
            return None, "section qualifier"
        return (0.7 if extras else 0.9), "prefix-containment"

    strip_a, strip_b = _strip(name_a), _strip(name_b)
    if min(len(strip_a), len(strip_b)) >= 5:
        distance = _levenshtein(strip_a, strip_b)
        if distance == 1:
            return 0.95, "near-typo"
        if distance == 2 and max(len(strip_a), len(strip_b)) >= 8:
            return 0.85, "near-typo"

    if min(len(strip_a), len(strip_b)) >= 6:
        ratio = difflib.SequenceMatcher(None, strip_a, strip_b).ratio()
        if ratio >= 0.82:
            return 0.75, "fuzzy-name"
    return None, "no-match"


def _prefix_contained(shorter: list[str], longer: list[str]) -> list[str] | None:
    """Match every shorter token against a distinct longer token by prefix."""
    remaining = list(longer)
    for token in shorter:
        for index, candidate in enumerate(remaining):
            if candidate.startswith(token) or token.startswith(candidate):
                remaining.pop(index)
                break
        else:
            return None
    return remaining


async def _exact_key_pairs(
    session: AsyncSession,
    entities: list[Entity],
) -> list[tuple[Entity, Entity, float, str]]:
    """Tier 0: same-type canonical or alias key collisions."""
    entity_by_id = {entity.id: entity for entity in entities}
    entities_by_key: dict[tuple[str, str], list[Entity]] = {}
    for entity in entities:
        if entity.canonical_key:
            entities_by_key.setdefault(
                (entity.entity_type, entity.canonical_key), []
            ).append(entity)
    aliases = (
        await session.execute(
            select(EntityAlias).where(col(EntityAlias.entity_id).in_(list(entity_by_id.keys())))
        )
    ).scalars().all()
    pairs: list[tuple[Entity, Entity, float, str]] = []

    # Display-name equality is a strong review signal, not an automatic identity
    # rule. Pair every duplicate with one stable survivor to avoid quadratic work.
    for (_entity_type, key), current in entities_by_key.items():
        if len(current) < 2:
            continue
        current.sort(key=lambda entity: (entity.created_at, str(entity.id)))
        survivor = current[0]
        for other in current[1:]:
            pairs.append((survivor, other, 0.99, f"canonical-key:{key}"))

    for alias in aliases:
        if not alias.canonical_key or alias.entity_id not in entity_by_id:
            continue
        alias_entity = entity_by_id[alias.entity_id]
        owners = entities_by_key.get(
            (alias_entity.entity_type, alias.canonical_key), []
        )
        for owner in owners[:1]:
            if owner.id != alias.entity_id:
                survivor, merged = _ordered_pair(owner, alias_entity)
                pairs.append((survivor, merged, 0.85, f"alias-key:{alias.canonical_key}"))

    by_alias_key: dict[tuple[str, str], list[uuid.UUID]] = {}
    for alias in aliases:
        entity = entity_by_id.get(alias.entity_id)
        if alias.canonical_key and entity is not None:
            by_alias_key.setdefault(
                (entity.entity_type, alias.canonical_key), []
            ).append(alias.entity_id)
    for (entity_type, key), entity_ids in by_alias_key.items():
        if (entity_type, key) in entities_by_key:
            continue
        current = [
            entity_by_id[entity_id]
            for entity_id in dict.fromkeys(entity_ids)
            if entity_id in entity_by_id
        ]
        if len(current) < 2:
            continue
        current.sort(key=lambda entity: entity.created_at)
        survivor = current[0]
        for other in current[1:]:
            pairs.append((survivor, other, 0.85, f"alias-key:{key}"))
    return pairs


async def _fuzzy_pairs(entities: list[Entity]) -> list[tuple[Entity, Entity, float, str]]:
    by_type: dict[str, list[Entity]] = {}
    for entity in entities:
        if _generic_name(entity.name):
            continue
        by_type.setdefault(entity.entity_type, []).append(entity)
    pairs: list[tuple[Entity, Entity, float, str]] = []
    for same_type in by_type.values():
        blocks: dict[str, list[Entity]] = {}
        for entity in same_type:
            stripped = _strip(entity.name or "")
            blocks.setdefault(stripped[:2], []).append(entity)
        for block in blocks.values():
            by_length: dict[int, list[Entity]] = {}
            for entity in block:
                by_length.setdefault(len(_strip(entity.name or "")), []).append(entity)
            lengths = sorted(by_length)
            for index, length in enumerate(lengths):
                for other_length in lengths[index:]:
                    if other_length - length > 4:
                        break
                    for first in by_length[length]:
                        for second in by_length[other_length]:
                            if first.id == second.id:
                                continue
                            confidence, matched = _name_similarity(first.name, second.name)
                            if confidence is None:
                                continue
                            survivor, merged = _ordered_pair(first, second)
                            pairs.append((survivor, merged, confidence, matched))
    return pairs


def _ordered_pair(first: Entity, second: Entity) -> tuple[Entity, Entity]:
    if first.created_at != second.created_at:
        survivor, merged = (
            (first, second) if first.created_at < second.created_at else (second, first)
        )
    else:
        survivor, merged = (
            (first, second) if str(first.id) < str(second.id) else (second, first)
        )
    return survivor, merged


async def _blocked_pairs(session: AsyncSession, user_id: uuid.UUID) -> set[frozenset[str]]:
    items = (
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == user_id,
                ReviewItem.kind == "entity_merge",
                ReviewItem.source_type.in_(("entity", "entity_merge_pair")),
            )
        )
    ).scalars().all()
    blocked: set[frozenset[str]] = set()
    for item in items:
        if item.status == "dismissed" and (
            item.expires_at is None or item.expires_at <= _now()
        ):
            continue
        survivor = item.payload.get("survivor_id")
        merged = item.payload.get("merged_id") or item.source_id
        if survivor and merged:
            blocked.add(frozenset({str(merged), str(survivor)}))
    return blocked


async def _upsert_merge_item(
    session: AsyncSession,
    user_id: uuid.UUID,
    survivor: Entity,
    merged: Entity,
    confidence: float,
    matched: str,
) -> ReviewItem | None:
    # EY cluster convergence x FF one-outstanding-merge-ask: a
    # pending merge card (any kind) already asks about one of
    # these entities, or names the same label pair as a
    # structure_merge (c32 Coding Club entity twin beside its
    # structure pair). Account on the owning card (EY
    # cluster_pairs, pair re-opens once decided) and record the
    # abstention in the gate log (FF); mint nothing. Exact-pair
    # re-suggest of this same entity pair still upserts below.
    # Merging stays user-only either way.
    from app.services.merge_adjudication import (
        _card_label_pair,
        _card_side_ids,
        pending_merge_cards,
        stamp_cluster_pair,
    )

    def _norm_label(name: object) -> str:
        return " ".join(str(name or "").casefold().split())

    label_pair = frozenset({
        _norm_label(merged.name), _norm_label(survivor.name)})
    for card in await pending_merge_cards(session, user_id):
        if _card_side_ids(card) == {str(survivor.id), str(merged.id)}:
            continue  # this pair's own card: upsert path
        if _card_side_ids(card) & {str(survivor.id), str(merged.id)} \
                or (all(label_pair)
                    and _card_label_pair(card) == label_pair):
            stamp_cluster_pair(
                card,
                key=f"entity:{min(str(survivor.id), str(merged.id))}"
                    f":{max(str(survivor.id), str(merged.id))}",
                payload={
                    "left_id": str(merged.id),
                    "right_id": str(survivor.id),
                    "left_label": merged.name,
                    "right_label": survivor.name,
                    "reason": matched, "similarity": confidence})
            session.add(card)
            await session.flush()
            log_gate_outcome(
                "proposal_surface", "abstained",
                blockers=["record_already_has_merge_ask"],
                item_kind="entity_merge", via="suggest_entity_merges",
                subject_type="entity_pair",
                subject_id=":".join(sorted(
                    (str(survivor.id), str(merged.id)))))
            return None
    pair_key = ":".join(sorted((str(survivor.id), str(merged.id))))
    pair_id = uuid.uuid5(uuid.NAMESPACE_URL, f"lifelog:entity-merge:{user_id}:{pair_key}")
    item = await upsert_review_item(
        session,
        user_id=user_id,
        kind="entity_merge",
        source_type="entity_merge_pair",
        source_id=pair_id,
        title=f'Are "{merged.name}" and "{survivor.name}" the same?',
        summary=(
            "Two current entities look like the same thing. "
            "Merging keeps every fact, folds all names as aliases, and "
            "makes future mentions resolve to one entity."
        ),
        payload={
            "survivor_id": str(survivor.id),
            "merged_id": str(merged.id),
            "merged_name": merged.name,
            "survivor_name": survivor.name,
            # EY: uniform side identity for planner cluster
            # batching across merge kinds.
            "left_id": str(merged.id),
            "right_id": str(survivor.id),
            "left_label": merged.name,
            "right_label": survivor.name,
            "similarity": round(confidence, 3),
            "matched": matched,
        },
        confidence=round(confidence, 2),
        priority="normal",
        choices=[
            {"id": "accept", "label": f"Merge into {survivor.name}"},
            {"id": "reject", "label": "Keep separate"},
            {"id": "dismiss", "label": "Not now"},
        ],
    )
    if item.status == "dismissed" and item.expires_at is not None and item.expires_at <= _now():
        item.status = "pending"
        item.decided_at = None
        item.expires_at = None
        item.updated_at = _now()
        session.add(item)
        await session.flush()
    return item
