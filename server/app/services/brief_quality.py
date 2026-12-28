"""Deterministic brief quality: salience decay, lemons guard, trimming.

The wake brief is what Solace speaks. Two failure modes shaped this module:

- Trimming ate the obligations first: at small budgets ``open_commitments``
  was emptied while pull-tool names and duplicated highlight prose survived.
  Trimming now drops pull-tools, recent captures, threads, answered
  questions, declared-context prose, and highlights before it ever touches a
  commitment, and falls back to a compact speakable shape when the full
  skeleton itself cannot fit the budget.
- Stale facts resurfaced unprompted (the "lemons" problem): rejected
  obligations lingered as active threads, old threads never decayed, and
  there was no way to say "stop mentioning X". Salience now decays with age
  (relevance extends life, approaching deadlines gain it), obligation claims
  the owner already decided on never become threads, and owner-scoped
  suppressed-topic patterns filter the brief and agent recall.

Everything here is pure and deterministic; ``now`` is injected so decay is
testable without sleeping or mocking clocks.
"""

import re
import uuid
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.services.textnorm import canonical_key

# A plain thread halves in salience every week; below the floor it leaves the
# brief (it stays searchable — decay is about unprompted surfacing only).
THREAD_HALF_LIFE_DAYS = 7.0
THREAD_SALIENCE_FLOOR = 0.08
# Recent captures decay faster; an intent ("photographed the board") is a
# relevance signal that extends their life.
CAPTURE_HALF_LIFE_DAYS = 5.0
CAPTURE_SALIENCE_FLOOR = 0.06


def _age_days(observed_at: datetime, now: datetime) -> float:
    return max(0.0, (now - observed_at).total_seconds() / 86400.0)


def thread_salience(
    observed_at: datetime,
    *,
    now: datetime,
    has_change: bool = False,
    has_previous: bool = False,
    information_gap: bool = False,
    period_days: float | None = None,
) -> float:
    """Age-decayed salience for an active thread; relevance extends life.

    A slow cadence (annual/decadal rhythm, ``period_days`` >= 90) is
    phase-shaped instead: dormant most of the cycle, rising inside the
    lead window before the next expected occurrence — age decay alone
    would bury it exactly when it is about to recur.
    """
    from app.services.cadence import cadence_salience, is_slow

    if is_slow(period_days):
        assert period_days is not None
        days_until = period_days - _age_days(observed_at, now)
        score = cadence_salience(days_until, period_days)
        if has_change:
            score += 0.3
        if information_gap:
            score += 0.2
        return score
    relevance = 1.0
    if has_change:
        relevance += 0.6
    if information_gap:
        relevance += 0.4
    if has_previous:
        relevance += 0.3
    return relevance * 0.5 ** (_age_days(observed_at, now) / THREAD_HALF_LIFE_DAYS)


def capture_salience(
    captured_at: datetime, *, now: datetime, has_intent: bool = False,
    period_days: float | None = None,
) -> float:
    from app.services.cadence import cadence_salience, is_slow

    if is_slow(period_days):
        assert period_days is not None
        days_until = period_days - _age_days(captured_at, now)
        return cadence_salience(days_until, period_days) * (
            1.25 if has_intent else 1.0
        )
    relevance = 1.5 if has_intent else 1.0
    return relevance * 0.5 ** (_age_days(captured_at, now) / CAPTURE_HALF_LIFE_DAYS)


def commitment_salience(
    *,
    due_date: date | None,
    now: datetime,
    needs_review: bool = False,
    today: date | None = None,
) -> float:
    """Approaching deadlines gain salience; overdue is loudest, dateless quiet.

    ``today`` is the owner's local date; ``now`` is naive UTC, whose date
    is already tomorrow on a Vancouver evening and still yesterday on a
    Tokyo morning. Due buckets must follow the owner's calendar.
    """
    if due_date is None:
        score = 0.15
    else:
        days = (due_date - (today or now.date())).days
        if days < 0:
            score = 2.0 + min(0.5, -days * 0.05)
        elif days == 0:
            score = 2.0
        elif days == 1:
            score = 1.6
        else:
            # Smooth decay: ~1.1 at 2 days, ~0.55 at a week, ~0.2 at a month.
            score = 1.6 * 0.5 ** ((days - 1) / 6.0)
    if needs_review:
        score += 0.25
    return score


def is_protected_due(
    due_date: date | None, *, now: datetime, today: date | None = None,
) -> bool:
    """Overdue / today / tomorrow obligations survive any sane budget."""
    return due_date is not None and due_date <= (today or now.date()) + timedelta(days=1)


def due_bucket(due_date: date | None, today: date) -> str:
    """Owner-local due bucket: overdue / due_today / due_tomorrow / later / dateless."""
    if due_date is None:
        return "dateless"
    if due_date < today:
        return "overdue"
    if due_date == today:
        return "due_today"
    if due_date == today + timedelta(days=1):
        return "due_tomorrow"
    return "later"


# Megaloop c2: the brief named the ancient-overdue pile oldest-first, so
# weeks-old obligations (often done-but-unrecorded, or naming a facet
# that ended weeks ago) filled every slot, due-today/tomorrow lines were
# shortened to 12 chars or dropped, and the adaptive cap ballooned past
# the 300-token gate to fit the pile. Admission is now obligations-first
# by actionability: today, tomorrow, and *recent* overdue are named;
# ancient overdue (>7d) decays to a counted overflow line in the wake
# brief (lemons guard) and at most a couple of names in the full brief.
ANCIENT_OVERDUE_DAYS = 7
BRIEF_NAMED_CAP = 12


def obligation_group(entry: dict[str, Any], today: date) -> str:
    """Admission group for one open-commitment entry (bucket + age)."""
    bucket = entry.get("bucket") or _entry_bucket(entry, today)
    raw = entry.get("due_date") or entry.get("due") or entry.get("due_at")
    due: date | None = None
    if raw:
        try:
            due = date.fromisoformat(str(raw)[:10])
        except ValueError:
            due = None
    if bucket == "overdue":
        # Shaped commitments (interval/threshold/invoice) surface on
        # their own state; an old spine due date does not make a
        # currently-late shape ancient.
        shape = entry.get("shape_state") or {}
        if shape.get("state") in {"overdue", "late", "due", "closing"}:
            return "overdue_recent"
        if due is not None and (today - due).days > ANCIENT_OVERDUE_DAYS:
            return "overdue_ancient"
        return "overdue_recent"
    if bucket == "later" and due is not None and (due - today).days <= 7:
        return "later_soon"
    return bucket


_ADMISSION_RANK = {
    "due_today": 0,
    "due_tomorrow": 1,
    "overdue_recent": 2,
    "later_soon": 3,
    "overdue_ancient": 4,
    "later": 5,
    "dateless": 6,
}
# Display order keeps the established reading shape (recent overdue
# first, then today, then tomorrow); ancient overdue reads after
# tomorrow, never as the headline pile.
_DISPLAY_RANK = {
    "overdue_recent": 0,
    "due_today": 1,
    "due_tomorrow": 2,
    "overdue_ancient": 3,
    "later_soon": 4,
    "later": 5,
    "dateless": 6,
}


# Deterministic brief status gate (audit-BI): a done/cancelled obligation
# with a known status signal is never named, whatever its due bucket --
# this gate alone removed all 31 known brief lemons in BI, zero LLM.
# The query layer already filters open statuses; the gate lives here too
# so every admission caller (and every future entry source) inherits it.
CLOSED_ENTRY_STATUSES = frozenset({
    "completed", "cancelled", "canceled", "done", "dismissed",
    "rejected", "superseded", "ended", "closed",
})

# Cached LLM stakes tier (stakes_gate, nightly) as admission tiebreak /
# overflow rule only -- admission itself stays deterministic law (BI
# HYBRID: named 134->80, S3 named 44->4, due recall 1.0 throughout).
# BZ: unknown tier (model down / unclassified -- the default state,
# not an exception) is NOT tier A. BQ's legacy floor named unknown
# stale-overdue entries indefinitely, so an ended facet's leftover
# obligation asserted in the brief until the ancient cap (c7 parent
# lemons 0 -> 4d: due Jan 14, still named Jan 21). Unknown now decays
# like tier B for stale-overdue naming only: due today/tomorrow and
# recent overdue still always named, stale entries are counted in
# overflow (never silent), push floors are untouched, and an explicit
# owner reminder request keeps naming at any age.
_TIER_RANK = {"A": 0, "B": 1, None: 2, "C": 3, "none": 4}
# Overdue beyond this many days is named only at tier A: most of it is
# done-but-unrecorded (BI stale-completed 11->6 under this rule).
STALE_OVERDUE_DAYS = 3


def entry_tier(entry: dict[str, Any]) -> str | None:
    tier = entry.get("stakes_tier")
    if tier is None and isinstance(entry.get("stakes"), dict):
        tier = entry["stakes"].get("tier")
    return tier if tier in _TIER_RANK and tier is not None else None


# FM brief cleanliness (panel c32 R03/R06/R17): deterministic stale
# suppression at every brief admission surface, not only admit_
# obligations. A closure announcement baked into the title itself
# ("cancelled and no longer required: X" twin carried as planned,
# c32) is a status signal, not a keyword hunt: only an announcement
# prefix counts, so live work merely mentioning cancellation
# ("Submit cancellation form") still names. Ended structures carry
# ended_announced_at/ended_likely/state; all are closed here so any
# section built from entry dicts inherits the gate.
_CLOSED_TITLE_PREFIXES = (
    "cancelled and no longer required",
    "canceled and no longer required",
    "cancelled:", "canceled:", "completed:", "done:",
    "no longer required:", "ended:",
)


def is_closed_entry(entry: dict[str, Any]) -> bool:
    # BY (c7 stale mentions): a pending closure card ("Done? Stop
    # tracking: X") means a source announced this work finished or
    # cancelled and only the owner's verdict is outstanding. State
    # still waits for that verdict -- silence never closes tracked
    # work -- but unprompted present-tense naming stops immediately,
    # the same rule structures already follow for ended_announced_at.
    # Rejecting the card ("keep tracking") removes the flag at the
    # next brief and naming resumes; the ignorer's stale pile was
    # exactly closure-pending work named daily for a week.
    if entry.get("closure_announced"):
        return True
    if entry.get("ended_announced_at") or entry.get("ended_likely"):
        return True
    if str(entry.get("status") or "").casefold() in CLOSED_ENTRY_STATUSES:
        return True
    if str(entry.get("state") or "").casefold() in CLOSED_ENTRY_STATUSES:
        return True
    title = str(entry.get("title") or entry.get("label") or "").strip().casefold()
    return title.startswith(_CLOSED_TITLE_PREFIXES)


def scrub_closed_entries(
    entries: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """FM: closed entries are neither named nor counted in a brief.

    Defence in depth for callers that hand pre-admitted lists to
    trim_brief/render_compact: admission already filters, but a
    future entry source must not resurrect cancelled/completed/
    ended naming by bypassing admit_obligations.
    """
    return [e for e in (entries or []) if not is_closed_entry(e)]


# FP completed-recurrence cleanliness (c34): a numbered series
# ("Bring robot arm parts to Coding Club 1/2") is not one obligation.
# The completed instance must never be named again, and the next
# instance may be named only as itself -- an evidenced row/card due
# after the closed instance -- with its instance discriminator where
# a reader (or a truncating surface) can actually see it, not buried
# past the end of a long title where "…Club 1" and "…Club 2" read
# identically. Series identity is therefore (stem, instance number,
# due date), never the stem alone.
_SERIES_TRAILING_NUMBER = re.compile(r"^(.*?)[\s#]+(\d+)\s*$")
# Display titles are truncated by ambient surfaces; the instance
# discriminator must land inside the visible head of the title.
_SERIES_DISCRIMINATOR_HEAD = 30


def series_instance(title: object) -> tuple[str, int | None]:
    """(normalized stem, trailing instance number or None)."""
    text = str(title or "").strip()
    match = _SERIES_TRAILING_NUMBER.match(text)
    if match and match.group(1).strip():
        return canonical_key(match.group(1)), int(match.group(2))
    return canonical_key(text), None


def series_display_title(title: object) -> str:
    """Title with its instance number moved into the visible head.

    Only long numbered titles change: "Bring robot arm parts to
    Coding Club 2" -> "Bring robot arm [2] parts to Coding Club".
    Short titles already show their number and pass through verbatim
    (titles are the owner's words; this is display identity only,
    the stored title never changes).
    """
    text = str(title or "").strip()
    match = _SERIES_TRAILING_NUMBER.match(text)
    if not match or len(text) <= _SERIES_DISCRIMINATOR_HEAD:
        return text
    stem, number = match.group(1).strip(), match.group(2)
    words = stem.split()
    if len(words) < 2:
        return text
    # After the third word when it fits the head, else earlier --
    # the first three words stay intact so the work is recognisable.
    cut = min(3, len(words) - 1)
    while cut > 1 and len(" ".join(words[:cut])) + len(number) + 3 \
            > _SERIES_DISCRIMINATOR_HEAD:
        cut -= 1
    return " ".join([*words[:cut], f"[{number}]", *words[cut:]])


def _entry_due(entry: dict[str, Any]) -> str | None:
    raw = entry.get("_series_due") or entry.get("due_date") \
        or entry.get("due") or entry.get("due_at")
    return str(raw)[:10] if raw else None


def series_verdict(
    title: object, due: str | None,
    closed_instances: list[tuple[str, str | None]],
) -> str | None:
    """'suppress' / 'disambiguate' / None for a candidate entry.

    ``closed_instances`` are (title, due) of completed/cancelled/
    closure-pending instances of (possibly) the same series.
    Same instance number as a closed one is the completed instance
    itself, however it resurfaced: suppress. A different number due
    no later than the closed instance is not an evidenced future
    recurrence: suppress. A different number due after it is the
    next recurrence: name it, disambiguated. An unnumbered closed
    title is a series-level closure; a numbered candidate due after
    it is likewise the next instance, due before it is not.
    """
    stem, number = series_instance(title)
    if number is None or not stem:
        return None
    verdict = None
    for closed_title, closed_due in closed_instances:
        closed_stem, closed_number = series_instance(closed_title)
        if closed_stem != stem:
            continue
        if closed_number == number:
            return "suppress"
        if due and closed_due and due <= closed_due:
            return "suppress"
        verdict = "disambiguate"
    return verdict


def apply_series_identity(
    entries: list[dict[str, Any]] | None,
    closed_instances: list[tuple[str, str | None]],
) -> list[dict[str, Any]]:
    """Drop completed-instance resurfacing; disambiguate recurrences.

    Mutates kept entries' display ``title`` in place (brief payload
    only). Entries with no closed series sibling pass through
    untouched, so ordinary titles never churn.
    """
    if not closed_instances:
        return list(entries or [])
    kept: list[dict[str, Any]] = []
    for entry in entries or []:
        verdict = series_verdict(
            entry.get("title"), _entry_due(entry), closed_instances)
        if verdict == "suppress":
            continue
        if verdict == "disambiguate":
            entry["title"] = series_display_title(entry.get("title"))
        kept.append(entry)
    return kept


def named_in_brief(entry: dict[str, Any], today: date) -> bool:
    """May this entry be *named* (vs counted in overflow) in the brief?

    Status gate first, then the stakes overflow rules: tier C/none is
    named only when due today/tomorrow; overdue >3d is named only at
    tier A or on an explicit owner reminder request (unknown tier
    decays like B -- see BZ note above). Cap competition is
    admit_obligations' job, not this predicate's.
    """
    if is_closed_entry(entry):
        return False
    tier = entry_tier(entry)
    group = obligation_group(entry, today)
    if tier in {"C", "none"} and group not in {"due_today", "due_tomorrow"}:
        return False
    if group in {"overdue_recent", "overdue_ancient"} and tier != "A" \
            and not (
                entry.get("explicit_reminder_requested")
                or entry.get("reminder_at")
                or entry.get("user_confirmed")
            ):
        raw = entry.get("due_date") or entry.get("due") or entry.get("due_at")
        try:
            due = date.fromisoformat(str(raw)[:10]) if raw else None
        except ValueError:
            due = None
        if due is not None and (today - due).days > STALE_OVERDUE_DAYS:
            return False
    return True


def admission_sort_key(entry: dict[str, Any], today: date) -> tuple:
    """Who gets named first when slots are scarce (today/tomorrow win)."""
    group = obligation_group(entry, today)
    due = str(entry.get("due_date") or entry.get("due") or "9999-12-31")
    # Recent/ancient overdue: most recent first (yesterday is actionable,
    # last month is archaeology). Everything else: soonest first.
    due_key = tuple(-int(part) for part in due[:10].split("-")) \
        if group in {"overdue_recent", "overdue_ancient"} and due[:4].isdigit() \
        else (0, 0, 0)
    return (
        _ADMISSION_RANK[group],
        due if group not in {"overdue_recent", "overdue_ancient"} else "",
        due_key,
        # Stakes tier breaks ties within a bucket/due date; it never
        # outranks due-ness itself (admission is law, tier is polish).
        _TIER_RANK[entry_tier(entry)],
        -float(entry.get("salience") or 0.0),
        str(entry.get("title") or "").casefold(),
        str(entry.get("id") or ""),
    )


def display_sort_key(entry: dict[str, Any], today: date) -> tuple:
    group = obligation_group(entry, today)
    return (
        _DISPLAY_RANK[group],
        str(entry.get("due_date") or entry.get("due") or "9999-12-31"),
        str(entry.get("title") or "").casefold(),
        str(entry.get("id") or ""),
    )


# FY overflow attribution (aged c32-c35, fourth candidate): a counted
# item with no name/ref is unattributable -- p1 "+1 more overdue"
# counted every brief d15-91 and no evidence shape could say which
# row it was, whether it was the cancelled item, or how to dismiss
# it. Every overflow count now carries overflow_items: one
# {ref, bucket, due, status} per counted row (ref = commitment /
# review-item id, openable and dismissible through the owner API),
# never a title -- naming ancient overdue daily is the lemons
# failure admission exists to stop, and the compact shape is a
# broadcast/grant surface. Held/sensitive counts stay count-only by
# privacy design and are labelled as such (owner-side inbox is the
# openable surface), never silently anonymous. The list is capped;
# beyond the cap an explicit unlisted marker carries the remainder
# so a truncated attribution list never reads as complete.
OVERFLOW_ITEMS_CAP = 20


def overflow_item(
    entry: dict[str, Any], bucket: str,
) -> dict[str, Any]:
    """Attribution record for one counted-not-named entry."""
    ref = (
        entry.get("id") or entry.get("review_item_id")
        or entry.get("commitment_id") or entry.get("ref")
        or entry.get("source_ref")
    )
    item: dict[str, Any] = {"bucket": bucket}
    if ref:
        item["ref"] = str(ref)
    due = entry.get("due_date") or entry.get("due") \
        or entry.get("due_at") or entry.get("scheduled_for")
    if due:
        item["due"] = str(due)[:10]
    # Slim shape: planned is the default tracked status; only a
    # non-default status (suggested/in_progress) rides the item.
    if entry.get("status") and str(entry["status"]) != "planned":
        item["status"] = str(entry["status"])
    return item


def append_overflow_item(
    items: list[dict[str, Any]], entry: dict[str, Any], bucket: str,
) -> None:
    """Append one attribution record, cap-honest (see above)."""
    listed = sum(1 for i in items if "unlisted" not in i
                 and "count_only" not in i)
    if listed < OVERFLOW_ITEMS_CAP:
        items.append(overflow_item(entry, bucket))
        return
    for item in items:
        if item.get("bucket") == bucket and "unlisted" in item:
            item["unlisted"] = int(item["unlisted"]) + 1
            return
    items.append({
        "bucket": bucket, "unlisted": 1,
        "reason": "cap",
    })


def count_only_overflow_item(bucket: str, count: int, reason: str) -> dict:
    """Privacy-walled count (held/sensitive): labelled, never named."""
    return {"bucket": bucket, "count_only": int(count), "reason": reason}


def admit_obligations_attributed(
    entries: list[dict[str, Any]],
    today: date,
    *,
    ancient_cap: int = 0,
    cap: int = BRIEF_NAMED_CAP,
) -> tuple[list[dict[str, Any]], dict[str, int], list[dict[str, Any]]]:
    """admit_obligations plus per-row overflow attribution (FY)."""
    entries = [e for e in entries if not is_closed_entry(e)]
    ordered = sorted(entries, key=lambda e: admission_sort_key(e, today))
    urgent = sum(
        1 for e in ordered
        if named_in_brief(e, today)
        and obligation_group(e, today)
        in {"due_today", "due_tomorrow", "overdue_recent"}
    )
    named_cap = max(8, min(urgent, cap)) if urgent > 8 else cap
    shown: list[dict[str, Any]] = []
    overflow: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    ancient_named = 0
    for entry in ordered:
        group = obligation_group(entry, today)
        bucket = entry.get("bucket") or _entry_bucket(entry, today)
        # GG: a warranted due-today/tomorrow line is never cap-dropped
        # at admission (the .909 shape: 13th due-soon line counted
        # away by BRIEF_NAMED_CAP=12). The cap still bounds every
        # other group, and render_compact's explicit char budget
        # still counts overflow whole -- admission is not a budget
        # bust, it stops the count from being decided before trim
        # has yielded ambient detail.
        protected = group in {"due_today", "due_tomorrow"}
        if not named_in_brief(entry, today) \
                or (group == "overdue_ancient"
                    and ancient_named >= ancient_cap) \
                or (not protected and len(shown) >= named_cap):
            overflow[bucket] = overflow.get(bucket, 0) + 1
            append_overflow_item(items, entry, bucket)
            continue
        if group == "overdue_ancient":
            ancient_named += 1
        shown.append(entry)
    shown.sort(key=lambda e: display_sort_key(e, today))
    return shown, overflow, items


def admit_obligations(
    entries: list[dict[str, Any]],
    today: date,
    *,
    ancient_cap: int = 0,
    cap: int = BRIEF_NAMED_CAP,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Name today/tomorrow/recent-overdue first; count the rest.

    Returns (shown in display order, overflow counts by due bucket).
    The named cap grows past the usual 8 only for urgent lines
    (today/tomorrow/recent overdue), never for the ancient pile.
    Closed entries (status gate) are neither named nor counted -- a
    completed thing is not owed, and "+2 more due today" must not
    count it. Tier-overflow entries are counted, never silent.
    Brief callers use admit_obligations_attributed so every count
    is attributable to a row (FY).
    """
    shown, overflow, _items = admit_obligations_attributed(
        entries, today, ancient_cap=ancient_cap, cap=cap)
    return shown, overflow


def select_unaccepted_shown(
    entries: list[dict[str, Any]], *, cap: int = 5,
) -> list[dict[str, Any]]:
    """Provisional lines the brief names (GG).

    Due today/tomorrow provisional entries always name -- the old
    flat ``[:5]`` counted the 6th due-soon provisional away even
    when every shown slot was itself due-soon (brief .909-class
    drop, counted beside named). The cap still bounds the rest
    (due-in-2 / recent overdue fill remaining slots; ancient
    >7d overdue never names, AB x AD decay unchanged). Input is
    rank-sorted by the caller; order is preserved.
    """
    shown: list[dict[str, Any]] = []
    for entry in entries:
        days = entry.get("days_until_due", 0)
        if days < -7:
            continue
        if days in {0, 1} or len(shown) < cap:
            shown.append(entry)
    return shown


_OVERFLOW_KEYS = (
    "overdue", "due_today", "due_tomorrow", "needs_review",
    "unaccepted_due", "calendar_today",
)


def overflow_line(
    overflow: dict[str, int], language: str | None = None,
) -> str | None:
    """Human overflow line: obligations not shown are counted, never silent.

    Rendered in the owner's language (system text only; titles are the
    owner's words and are never translated).
    """
    from app.services.language import msg

    parts = [
        f"+{overflow[key]} {msg(language, f'overflow_{key}')}"
        for key in _OVERFLOW_KEYS if overflow.get(key)
    ]
    # FS: sensitive_due_count is a subset of unaccepted_due (the
    # count-only hedge for owner-only rows, never a title), so it
    # must not double-count in the spoken line when unaccepted
    # already carries it. When a shape carries only the sensitive
    # count, the line still says so -- counted, never named.
    if overflow.get("sensitive_due_count") \
            and not overflow.get("unaccepted_due"):
        parts.append(
            f"+{overflow['sensitive_due_count']} "
            f"{msg(language, 'overflow_sensitive_due_count')}")
    return ", ".join(parts) if parts else None


def _entry_bucket(entry: dict[str, Any], today: date | None) -> str:
    raw = entry.get("due_date") or entry.get("due") or entry.get("due_at")
    if not raw or today is None:
        return "due_today" if entry.get("protected") else "later"
    text = str(raw)
    try:
        # A naive-UTC exact instant (Jan 16 07:59Z for a Jan 15 23:59
        # -08:00 deadline) must bucket by its deadline-local date,
        # never the UTC date; an offset-stated timestamp already
        # carries its wall date in the first ten chars.
        if "T" in text and entry.get("deadline_timezone"):
            from datetime import UTC
            from zoneinfo import ZoneInfo

            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                local = parsed.replace(tzinfo=UTC).astimezone(
                    ZoneInfo(str(entry["deadline_timezone"])))
                return due_bucket(local.date(), today)
        return due_bucket(date.fromisoformat(text[:10]), today)
    except (ValueError, KeyError):
        return "later"


# ------------------------------------------------------------- lemons guard


@lru_cache(maxsize=512)
def _fold(text: str) -> str:
    return canonical_key(text)


def folded_pattern_length(pattern: str) -> int:
    """Length of the matchable (alphanumeric) form of a suppression pattern."""
    return len(_fold(pattern).replace(" ", ""))


# Paraphrase guard (BASELINE C2): muting a topic must also mute the
# obvious hypernym a brief would paraphrase it into ("lemons" ->
# "citrus for the microwave"). Deliberately tiny and one-way-safe:
# expanding a pattern only ever hides more unprompted surfacing; the
# memory stays explicit-searchable and the rule is revocable.
_SUPPRESSION_PARAPHRASES: dict[str, tuple[str, ...]] = {
    "lemon": ("citrus",),
    "lemons": ("citrus",),
    "citrus": ("lemon", "lemons"),
}


def matches_suppression(text: str | None, patterns: list[str]) -> bool:
    """Case/punctuation-insensitive substring match against suppressed topics,
    including the small paraphrase expansion above."""
    if not text or not patterns:
        return False
    folded = _fold(text)
    expanded: list[str] = []
    for pattern in patterns:
        expanded.append(pattern)
        expanded.extend(_SUPPRESSION_PARAPHRASES.get(_fold(pattern), ()))
    return any((fp := _fold(pattern)) and len(fp.replace(' ', '')) >= 2 and fp in folded
               for pattern in expanded)


async def load_suppression_patterns(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> list[str]:
    from app.models.brief import SuppressedTopic

    rows = (
        await session.execute(
            select(SuppressedTopic.pattern).where(
                SuppressedTopic.owner_user_id == owner_user_id,
            )
        )
    ).scalars()
    # Legacy/imported rows whose matchable form is <2 chars (e.g. "!!" or
    # "(a+)+$" folding to "a") must never hide everything.
    return [str(pattern) for pattern in rows
            if folded_pattern_length(str(pattern)) >= 2]


async def decided_obligation_claim_ids(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> set[str]:
    """Claims whose obligation the owner already decided on (any outcome).

    An obligation claim is represented in the brief by its commitment (or by
    nothing, when rejected/dismissed) — never by an "active thread". Before
    this guard, rejecting a club announcement only flipped the ReviewItem;
    the underlying claim kept surfacing as a thread. Reading the decision
    from ReviewItem also covers rejections made before the guard existed.
    """
    from app.models.context import ReviewItem

    rows = (
        await session.execute(
            select(ReviewItem.source_id).where(
                ReviewItem.user_id == owner_user_id,
                ReviewItem.kind == "source_obligation",
            )
        )
    ).scalars()
    return {str(source_id) for source_id in rows}


# ------------------------------------------------------------------ trimming

# Sections dropped, in order, before commitments are touched. Lists are
# ordered most-salient first, so popping from the end drops the weakest.
_TRIM_ORDER = (
    "connector_digests",
    "connector_headlines",
    "pull_tools",
    "recent_captures",
    "active_threads",
    "structures",
    "open_loops",
    "answered_questions",
    "user_context",
    "highlights",
)


def _size(brief: dict[str, Any]) -> int:
    import json

    return len(json.dumps(brief, ensure_ascii=False, default=str))


def _with_budget(brief: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """Attach the budget block, sized so the total still respects max_chars."""
    import json

    brief["budget"] = {"bytes": 0, "approx_tokens": 0, "max_chars": max_chars}
    raw = json.dumps(brief, ensure_ascii=False, default=str).encode("utf-8")
    brief["budget"] = {
        "bytes": len(raw),
        "approx_tokens": max(1, len(raw) // 4),
        "max_chars": max_chars,
    }
    return brief


def _budget_reserve(max_chars: int) -> int:
    return len(f'"budget": {{"bytes": 00000, "approx_tokens": 0000, "max_chars": {max_chars}}}, ')


def trim_brief(
    brief: dict[str, Any], max_chars: int, *, today: date | None = None,
) -> dict[str, Any] | None:
    """Trim a full brief to budget, obligations last.

    Returns ``None`` when even the skeleton plus protected commitments cannot
    fit, signalling the caller to render the compact shape instead. Anything
    trimmed from the obligation lists is added to ``brief["overflow"]`` so a
    dropped line is always counted out loud, never silent. Counts
    (``pending_inbox_count``, ``needs_review_count``, ``counts``) never yield.
    """
    limit = max_chars - _budget_reserve(max_chars)
    overflow: dict[str, int] = dict(brief.get("overflow") or {})
    # FM: closed (cancelled/completed/ended/closure-announced)
    # entries never named and never overflow-counted, even if a
    # caller pre-populated the lists bypassing admission.
    for _section in ("open_commitments", "needs_review", "unaccepted_due",
                     "structures", "open_loops"):
        if isinstance(brief.get(_section), list):
            brief[_section] = scrub_closed_entries(brief[_section])

    items: list[dict[str, Any]] = list(brief.get("overflow_items") or [])

    def record(entry: dict[str, Any], bucket: str | None = None) -> None:
        key = bucket or _entry_bucket(entry, today)
        overflow[key] = overflow.get(key, 0) + 1
        # FY: a trim-counted line stays attributable to its row.
        append_overflow_item(items, entry, key)
        brief["overflow_items"] = items
        brief["truncated"] = True
        brief["overflow"] = overflow
        line = overflow_line(overflow, brief.get("language"))
        if line:
            brief["overflow_line"] = line

    # I15 CCxbrief-budget: phrasing yields before content. A
    # brief_line restates title+due; recent captures/active threads
    # are content. Without this, CC's per-entry line pushed the
    # brief over budget and trim dropped captures first.
    if _size(brief) > limit:
        for entry in brief.get("open_commitments", []) + \
                brief.get("needs_review", []):
            entry.pop("brief_line", None)
            entry.pop("brief_line_source", None)
    # EG: EA plan accounting detail yields before content -- the
    # count/waiting/suppressed headline stays, the per-reason plan
    # dict is evidence detail a tight budget cannot carry ahead of
    # recent captures (it pushed scoped briefs' only family capture
    # out at max_chars=3000).
    if _size(brief) > limit and isinstance(
            brief.get("inbox_review"), dict) \
            and brief["inbox_review"].get("plan") is not None:
        brief["inbox_review"] = {
            k: v for k, v in brief["inbox_review"].items() if k != "plan"}
        brief["truncated"] = True
    # FE: the epistemics legend is teaching text (also in server
    # instructions); it yields before content. The provenance counts
    # and held count never yield -- they are the honesty signal.
    if _size(brief) > limit and isinstance(
            brief.get("epistemics"), dict) \
            and brief["epistemics"].get("legend") is not None:
        brief["epistemics"] = {
            k: v for k, v in brief["epistemics"].items() if k != "legend"}
        brief["truncated"] = True
    # FE: shown_by_provenance is derivable from the per-item labels
    # that stay; it yields before recent captures (content) do. Held
    # count/source never yield.
    if _size(brief) > limit and isinstance(
            brief.get("epistemics"), dict) \
            and brief["epistemics"].get("shown_by_provenance") is not None:
        brief["epistemics"] = {
            k: v for k, v in brief["epistemics"].items()
            if k != "shown_by_provenance"}
        if not brief["epistemics"]:
            brief.pop("epistemics", None)
        brief["truncated"] = True
    for section in _TRIM_ORDER:
        if section == "highlights":
            # Count lines (overflow, "+N more …", needs-review) are honesty
            # signals, not prose: trim highlight prose around them.
            protected = {brief.get("overflow_line")}
            while _size(brief) > limit and len(brief.get("highlights") or []) > 1:
                lines = brief["highlights"]
                idx = next(
                    (i for i in range(len(lines) - 1, 0, -1)
                     if lines[i] not in protected
                     and not str(lines[i]).startswith("+ ")),
                    None,
                )
                if idx is None:
                    break
                lines.pop(idx)
            continue
        while _size(brief) > limit and brief.get(section):
            brief[section].pop()
    # FY: attribution list shrinks to one listed row + labelled
    # unlisted remainder before calendar/obligations yield -- the
    # full skeleton must not shape-switch to compact just to carry
    # twenty refs (brief_completeness many-due-today).
    if _size(brief) > limit and brief.get("overflow_items"):
        listed = [i for i in brief["overflow_items"]
                  if "unlisted" not in i and "count_only" not in i]
        if len(listed) > 1:
            kept = [listed[0]] + [
                i for i in brief["overflow_items"]
                if "count_only" in i]
            by_bucket: dict[str, int] = {}
            for item in listed[1:]:
                by_bucket[item.get("bucket")] = \
                    by_bucket.get(item.get("bucket"), 0) + 1
            for item in brief["overflow_items"]:
                if "unlisted" in item:
                    by_bucket[item.get("bucket")] = \
                        by_bucket.get(item.get("bucket"), 0) \
                        + int(item["unlisted"])
            kept += [{
                "bucket": bucket, "unlisted": n,
                "reason": "budget",
            } for bucket, n in by_bucket.items()]
            brief["overflow_items"] = kept
            items[:] = kept
            brief["truncated"] = True
    # Today's calendar yields before obligations, but dropped events are
    # counted in overflow and mark the brief truncated, never silent.
    while _size(brief) > limit and brief.get("calendar_today"):
        record(brief["calendar_today"].pop(), "calendar_today")
        brief["truncated"] = True
    if _size(brief) > limit and brief.get("activity_recent"):
        brief["activity_recent"] = None
    # Integration-4 (W x brief budget): connector sections are ambient.
    # Empty ones carry no information and must not push the full
    # skeleton into compact fallback; a populated summary yields like
    # activity_recent (digests/headlines already trimmed above), with
    # truncation marked, never silent.
    if _size(brief) > limit:
        for key in ("connector_headlines", "connector_digests"):
            if not brief.get(key):
                brief.pop(key, None)
        if brief.get("connector_activity") is None:
            brief.pop("connector_activity", None)
    if _size(brief) > limit and brief.get("connector_activity"):
        brief["connector_activity"] = None
        brief["truncated"] = True
    if _size(brief) > limit:
        brief.pop("capabilities", None)
    if _size(brief) > limit:
        # Missed reminders survive trimming (a reminder that never fired is
        # headline honesty, not prose); only their long message shrinks —
        # title + scheduled_for + commitment_id reconstruct it.
        for entry in brief.get("missed_reminders", []):
            entry.pop("message", None)
    if _size(brief) > limit:
        # Shrink commitment entries before dropping any: optional metadata
        # yields, title/due/source-ref stay.
        for entry in brief.get("open_commitments", []) + brief.get("needs_review", []):
            for key in ("deadline_timezone", "status", "salience", "cadence",
                        "brief_line", "brief_line_source"):
                entry.pop(key, None)
            if entry.get("due_date"):
                entry.pop("due_at", None)
    # Only now touch commitments, farthest first (display order puts
    # far/dateless and ancient-overdue at the tail), and never a
    # protected today/tomorrow/recent-overdue one — those fall back to
    # compact instead. Ancient overdue (>7d) is protected by due date
    # alone; it yields here, counted, before needs-review/unaccepted
    # titles do (c2 lemons pile).
    while _size(brief) > limit and brief.get("open_commitments"):
        last = brief["open_commitments"][-1]
        if last.get("protected") and not (
            today is not None
            and obligation_group(last, today) == "overdue_ancient"
        ):
            break
        record(brief["open_commitments"].pop())
    # Review-flagged obligations outlive far confident ones, but yield to
    # protected due lines when the skeleton itself cannot fit.
    while _size(brief) > limit and brief.get("needs_review"):
        record(brief["needs_review"].pop(), "needs_review")
    # Unaccepted-due titles yield last-but-one (their count never yields).
    # DR (ignorer p3, candidate 935a1f0): a due-soon provisional title
    # is protected naming load exactly like a protected commitment --
    # popping every title beyond the first counted "Update portfolio
    # case study 1" away on its due-tomorrow and due-today mornings
    # while ambient fields survived. Only not-due-soon provisional
    # titles yield here; if due-soon titles still cannot fit, fall
    # back to compact (None), which names them hedged inside the
    # adaptive wake budget instead of counting them.
    while _size(brief) > limit and len(brief.get("unaccepted_due") or []) > 1:
        idx = next(
            (i for i in range(len(brief["unaccepted_due"]) - 1, -1, -1)
             if _entry_bucket(brief["unaccepted_due"][i], today)
             not in {"overdue", "due_today", "due_tomorrow"}),
            None,
        )
        if idx is None:
            break
        record(brief["unaccepted_due"].pop(idx), "unaccepted_due")
    if _size(brief) > limit:
        return None
    for entry in brief.get("open_commitments", []):
        entry.pop("protected", None)
    if overflow:
        brief["overflow"] = overflow
        line = overflow_line(overflow, brief.get("language"))
        if line:
            brief["overflow_line"] = line
    return _with_budget(brief, max_chars)


def render_compact(
    *,
    moment: str,
    due: list[dict[str, Any]],
    needs_review: list[dict[str, Any]],
    unreadable_captures: int,
    pending_inbox_count: int,
    max_chars: int,
    missed_reminders: list[dict[str, Any]] | None = None,
    missed_count: int | None = None,
    awaiting_phone_sync_count: int = 0,
    needs_review_count: int | None = None,
    overflow: dict[str, int] | None = None,
    today: date | None = None,
    unaccepted_due: list[dict[str, Any]] | None = None,
    unaccepted_due_count: int | None = None,
    abstention_count: int = 0,
    adaptive: bool = False,
    calendar_today: list[dict[str, Any]] | None = None,
    timezone: str | None = None,
    truncated: bool = False,
    shape_switched: bool = False,
    reminder_sync: dict[str, Any] | None = None,
    language: str | None = None,
    scope: str | None = None,
    scope_coverage: dict[str, Any] | None = None,
    held_due: dict[str, Any] | None = None,
    inbox_review: dict[str, Any] | None = None,
    overflow_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Speakable wake shape: structured due lines a clock can read aloud.

    Each entry keeps its source ref (capture/commitment id) so a spoken line
    stays traceable. Missed reminders (never synced to the phone, so they
    never fired) come first, mirroring the full brief's headline.
    ``pending_inbox_count`` is always present (0 means checked-and-clear,
    not unknown) and never trimmed; obligations that do not fit are
    counted in ``overflow``/``overflow_line`` ("+3 more due today") rather
    than silently dropped. Protected due lines outrank counts that merely
    restate another field (``needs_review_count``, ``unreadable_captures``);
    pending/missed counts and overflow (dict + spoken line — the only
    signal more obligations exist than are shown) are trust-critical and
    never yield to a due line. ``abstention_count`` (reader hints) is
    reported separately and never inflates ``pending_inbox_count``.
    With ``adaptive`` (the wake/morning default budget, not an explicit
    caller cap), a heavy morning raises the cap toward 1200 chars
    (~300 tokens, the brief gate) so due-today/tomorrow lines are named
    whole; overflow counting is the fallback only beyond that. Ancient
    overdue (>7d) is counted, never named, in the wake shape: naming it
    daily is the lemons failure (c2: dead facets asserted at day 29 via
    stale overdue titles) and it crowds out today's lines. Exact-time
    deadlines today sort before date-only ones, so an 23:59 deadline is
    never the alphabetical tail dropped.
    """
    # Exact-deadline-today first among protected lines (stable otherwise):
    # trimming pops from the end, so ordering decides who survives.
    def _exact_today(entry: dict[str, Any]) -> bool:
        return bool(entry.get("protected") and entry.get("due_at")
                    and _entry_bucket(entry, today) == "due_today")

    # FM: compact/wake shape inherits the closed gate even when the
    # caller hands in unadmitted lists; closed rows are dropped from
    # naming AND from the totals that would count them stale.
    _closed_due = sum(1 for e in due if is_closed_entry(e))
    due = scrub_closed_entries(due)
    _closed_review = sum(1 for e in needs_review if is_closed_entry(e))
    needs_review = scrub_closed_entries(needs_review)
    if needs_review_count is not None:
        needs_review_count = max(0, needs_review_count - _closed_review)
    if unaccepted_due is not None:
        _closed_unaccepted = sum(
            1 for e in unaccepted_due if is_closed_entry(e))
        unaccepted_due = scrub_closed_entries(unaccepted_due)
        if unaccepted_due_count is not None:
            unaccepted_due_count = max(
                0, unaccepted_due_count - _closed_unaccepted)
    if missed_reminders is not None:
        _closed_missed = sum(
            1 for e in missed_reminders if is_closed_entry(e))
        missed_reminders = scrub_closed_entries(missed_reminders)
        if missed_count is not None:
            missed_count = max(0, missed_count - _closed_missed)
    if overflow and _closed_due:
        # Caller overflow may have counted closed due rows; buckets
        # are anonymous, so only decrement when a bucket clearly
        # covers them is unknowable -- leave overflow untouched and
        # let admission (which never counts closed) own exactness.
        pass
    ancient_overflow = 0
    _ancient_items: list[dict[str, Any]] = []
    if today is not None:
        kept: list[dict[str, Any]] = []
        for entry in due:
            if obligation_group(entry, today) == "overdue_ancient":
                ancient_overflow += 1
                append_overflow_item(_ancient_items, entry, "overdue")
            else:
                kept.append(entry)
        due = kept
    due = sorted(due, key=lambda e: 0 if _exact_today(e) else 1)
    # Megaloop c4: due recall 0.71-0.95 at 197-222 token medians — the
    # brief had gate headroom (300 tok) it never spent. The adaptive
    # trigger counted only overdue+today, so a morning whose load was
    # due-tomorrow lines stayed at the 900-char cap and trim popped
    # tomorrow whole (overflow due_tomorrow 1-3) while recent-overdue
    # and later provisional lines stayed named. Tomorrow is protected
    # load exactly like today: count it (and each due-soon provisional
    # line, ~170 chars with its ref -- DR) toward raising the cap
    # toward the 1200-char ceiling. Briefs that already fit 900 are
    # unchanged, so the median only moves on mornings that were
    # dropping due lines.
    protected_load = sum(
        1 for entry in due
        if entry.get("protected")
        and _entry_bucket(entry, today)
        in {"overdue", "due_today", "due_tomorrow"}
    )
    effective_max = max_chars
    # Calendar lines are part of the spoken morning; a heavy day (protected
    # obligations + today's events) raises the adaptive cap the same way,
    # but never past the ~300-token speakable ceiling: past that, counted
    # overflow beats a 430-token brief with mangled titles (c2 median).
    # DR: every due-soon provisional line is protected load, not one
    # line total -- two provisionals due tomorrow (ignorer p3 days
    # 8-9) never raised the cap, so trim counted the second away.
    # A not-due-soon provisional still counts as the one line AP
    # budgeted for.
    urgent_provisional = sum(
        1 for entry in (unaccepted_due or [])
        if _entry_bucket(entry, today)
        in {"overdue", "due_today", "due_tomorrow"}
    )
    heavy_today = (
        protected_load + len(calendar_today or [])
        + max(urgent_provisional, 1 if unaccepted_due else 0)
    )
    if adaptive and max_chars >= 900 and heavy_today > 4:
        effective_max = min(1200, max(max_chars, 900 + 130 * (heavy_today - 4)))
    # Obligations keep the full brief's key in every mode/budget: a client
    # that asked for max_chars=500 must not silently lose open_commitments
    # to a shape switch (harness BRIEF-trimming caught exactly that).
    brief: dict[str, Any] = {
        "moment": moment,
        "mode": "compact",
        # Language field only when non-default: absence means English,
        # and the speakable compact budget should not pay ~20 chars to
        # restate the default every morning.
        **({"language": language} if language and language != "en" else {}),
        # A full brief that degraded to compact under budget says so:
        # a client keying on full-brief fields (reminder_sync,
        # last_phone_sync_at) must not lose sync state silently just
        # because the shape switched. Absence = compact was requested.
        **({
            "shape_switched": True,
            "requested_mode": "full",
            "shape_switch_reason": "budget",
            # Compact form: sync state survives the shape switch without
            # blowing the budget that caused it (last_phone_sync_at is
            # inside reminder_sync, as in the full shape).
            "reminder_sync": {
                key: (reminder_sync or {}).get(key)
                for key in ("last_phone_sync_at", "awaiting_phone_sync_count",
                            "missed_count", "primary_alert_device")
            },
        } if shape_switched else {}),
        **({"scope": scope} if scope else {}),
        **({"scope_coverage": scope_coverage} if scope_coverage else {}),
        "open_commitments": [
            {
                "title": entry["title"],
                "due": entry.get("due_date") or entry.get("due_at"),
                "ref": entry.get("source_ref") or entry["id"],
                # DB: suggested = unratified; compact shape must not
                # strip the hedge the full brief carries (AT/BY).
                **({"provisional": True}
                   if entry.get("status") == "suggested" else {}),
                # FE: in the speakable shape only the hedge rides --
                # inferred provenance + confidence. Ratified is the
                # unmarked default here (full brief labels every line);
                # marking it too evicted protected titles at tight
                # budgets (400-char wake brief lost a due line).
                **({"provenance": "inferred",
                    "confidence": entry.get("confidence")}
                   if entry.get("provenance") == "inferred" else {}),
                # CC: validated cached model line only; template lines
                # restate title+due and would burn speakable budget.
                **({"line": entry["brief_line"]}
                   if entry.get("brief_line_source") == "model"
                   and entry.get("brief_line") else {}),
                **({"protected": True} if entry.get("protected") else {}),
                # Only exact rows without a local due_date need the
                # zone to bucket; carrying it otherwise bloats budget.
                **({"deadline_timezone": entry["deadline_timezone"]}
                   if entry.get("deadline_timezone")
                   and not entry.get("due_date") else {}),
                # Urgency tags only when the due date alone cannot tell
                # the clock (exact-time entries); date-only entries are
                # bucketed wake-side against the brief timezone.
                **({"is_overdue": True}
                   if entry.get("is_overdue") and not entry.get("due_date") else {}),
                **({"is_due_today": True}
                   if entry.get("is_due_today") and not entry.get("due_date") else {}),
            }
            for entry in due
        ],
        "pending_inbox_count": pending_inbox_count,
        # DG + DP (integration-25): brief surfaces the planned-card
        # count + decayed waiting count + top ranked ask (compact
        # keeps the structured form; the spoken line is the full
        # brief's highlight, not duplicated here). Waiting-only
        # piles stay visible: decay is ordering, not hiding.
        **({"inbox_review": {
                "count": inbox_review.get("count") or 0,
                **({"waiting": inbox_review.get("waiting")}
                   if inbox_review.get("waiting") else {}),
                **({"suppressed": inbox_review.get("suppressed")}
                   if inbox_review.get("suppressed") else {}),
                "top": inbox_review.get("top")}}
           if inbox_review and (inbox_review.get("count")
                                or inbox_review.get("waiting")) else {}),
        **({"truncated": True} if truncated else {}),
        **({"timezone": timezone} if timezone else {}),
        **({"calendar_today": [dict(ev) for ev in calendar_today]}
           if calendar_today else {}),
        **({"abstention_count": abstention_count} if abstention_count else {}),
    }
    # Compact overflow tracks only what a wake brief must not lose:
    # protected buckets and needs-review. Far/dateless omissions are in
    # the full brief's counts; here they would eat spoken-token budget.
    # FS (FN trace): unaccepted_due + sensitive_due_count are wake
    # honesty too -- FH's owner-only count was computed into the
    # full-brief overflow, then this whitelist dropped both keys on
    # the sim wake/compact path (counted 0/17, named wall by design).
    # The sensitive count is count-only here exactly as in the full
    # shape: a number, never a title/category. unaccepted_due is
    # reconciled below against its parts (shown-cap + held +
    # sensitive) so preserving the caller's value never double-counts
    # the parts this renderer re-derives.
    counts = {
        key: value for key, value in (overflow or {}).items()
        if key in {"overdue", "due_today", "due_tomorrow", "needs_review",
                   "calendar_today", "sensitive_due_count",
                   "held_due_count"} and value
    }
    _caller_unaccepted = int((overflow or {}).get("unaccepted_due") or 0)
    _sensitive_due = int(counts.get("sensitive_due_count") or 0)
    _unaccepted_parts = 0
    if ancient_overflow:
        counts["overdue"] = counts.get("overdue", 0) + ancient_overflow
    # needs_review detail may already be capped by the caller; the total is
    # the honesty signal and starts as overflow beyond the detail shown.
    review_total = needs_review_count if needs_review_count is not None else len(needs_review)
    if review_total > len(needs_review):
        counts["needs_review"] = counts.get("needs_review", 0) + review_total - len(needs_review)

    # FY attribution: caller items for buckets this shape counts,
    # plus ancient rows counted here. Trim pops below append theirs.
    _counted_buckets = {
        "overdue", "due_today", "due_tomorrow", "needs_review",
        "calendar_today", "unaccepted_due", "sensitive_due_count"}
    items: list[dict[str, Any]] = [
        dict(i) for i in (overflow_items or [])
        if i.get("bucket") in _counted_buckets
    ] + _ancient_items

    def sync_overflow() -> None:
        if counts:
            brief["overflow"] = counts
            line = overflow_line(counts, language)
            if line:
                brief["overflow_line"] = line
            else:
                brief.pop("overflow_line", None)
        if items:
            brief["overflow_items"] = items

    missed = missed_reminders or []
    # missed_count is the real total (SQL count by the caller), never the
    # length of the capped detail list shown here.
    missed_total = missed_count if missed_count is not None else len(missed)
    if missed or missed_total:
        brief["missed_reminders"] = [
            {
                "title": entry["title"],
                "scheduled_for": entry.get("scheduled_for"),
                "ref": entry.get("commitment_id"),
            }
            for entry in missed
        ]
        brief["missed_count"] = missed_total
    if awaiting_phone_sync_count:
        # The wake surface is where "open your phone" matters — before
        # the reminder time passes unsynced, not after it is missed.
        # Count + line are trust-critical and never trimmed below.
        from app.services.language import msg

        brief["awaiting_phone_sync_count"] = awaiting_phone_sync_count
        brief["awaiting_phone_sync_line"] = msg(
            language, "awaiting_sync", n=awaiting_phone_sync_count,
        )
    if needs_review:
        brief["needs_review"] = [
            {"title": entry["title"], "reason": entry["reason"], "ref": entry["id"]}
            for entry in needs_review
        ]
    if review_total:
        brief["needs_review_count"] = review_total
    if unreadable_captures:
        brief["unreadable_captures"] = unreadable_captures
    # Ignored-Inbox escalation: the count never yields and the most urgent
    # unaccepted title survives shrinking — silence is the failure mode.
    unaccepted = unaccepted_due or []
    unaccepted_total = (
        unaccepted_due_count if unaccepted_due_count is not None
        else len(unaccepted)
    )
    if unaccepted_total:
        brief["unaccepted_due_count"] = unaccepted_total
        brief["provisional_obligation_count"] = unaccepted_total
        brief["unaccepted_due"] = [
            {
                "title": entry["title"],
                "due": entry.get("due_date") or entry.get("due_at"),
                "bucket": entry.get("bucket"),
                "provisional": True,
                # FE: unaccepted = inferred, in-band.
                "provenance": "inferred",
                "confidence": entry.get("confidence"),
                "ref": entry.get("review_item_id"),
            }
            for entry in unaccepted
        ]
        if unaccepted_total > len(unaccepted):
            _unaccepted_parts += unaccepted_total - len(unaccepted)
    # DC/DH: the compact/speakable shape is a broadcast/grant
    # surface -- held items are counted, never named here, even if
    # a caller hands in an owner-tier signal. Owner-tier hedged
    # naming lives on the owner brief/inbox payload, not this one.
    if held_due and held_due.get("count"):
        brief["held_due"] = {
            "count": int(held_due["count"]),
            "window": held_due.get("window"),
            "message": held_due.get("message"),
        }
        _unaccepted_parts += int(held_due["count"])
        # FX source split (see mcp_server): label the held subset.
        counts["held_due_count"] = max(
            int(counts.get("held_due_count") or 0),
            int(held_due["count"]))
        # FY: held rows are privacy-walled count-only on this
        # surface; label the count instead of leaving it anonymous.
        # Owner-side inbox held pile is the openable surface.
        items.append(count_only_overflow_item(
            "unaccepted_due", int(held_due["count"]), "held_wall"))
    # FS reconciliation: the production caller already folded
    # shown-cap + held + sensitive into overflow.unaccepted_due;
    # a direct caller may pass only the parts (or only the total).
    # max() preserves either without double-counting, and trim
    # pops below increment from this honest base.
    _unaccepted_overflow = max(
        _caller_unaccepted, _unaccepted_parts + _sensitive_due)
    if _unaccepted_overflow:
        counts["unaccepted_due"] = _unaccepted_overflow
    sync_overflow()
    limit = effective_max - _budget_reserve(effective_max)

    def _trim_size() -> int:
        # "protected" markers are internal trim state, stripped before
        # return; counting them against the wire budget shortened real
        # titles to pay for bytes that never ship.
        markers = sum(
            1 for entry in brief["open_commitments"] if entry.get("protected"))
        # FY/GJ: attribution items are reconciled against the
        # budget at the end (excess becomes a labelled unlisted
        # remainder, then yields whole at a tiny explicit cap);
        # they must never pop a due name, calendar line, or inbox
        # top during trim. FY's 170-char reserve did exactly that:
        # the first trim pop created an item, the reserve jumped
        # into _trim_size, and the cascade counted due-today names
        # away to pay for their own attribution (full suite at
        # 8100a1f: heavy-morning 6/8 named, small cap 579>500).
        # Discount the whole footprint here; the end reconciliation
        # below is where attribution pays.
        import json as _json

        _items_total = (
            len(_json.dumps(items, ensure_ascii=False, default=str))
            + len(', "overflow_items": ')
        ) if items and brief.get("overflow_items") else 0
        items_size = _items_total
        # GJ: calendar refs are trim-time attribution state (FY
        # added ev id so a popped event stays attributable); a
        # surviving named event does not ship its ref, so its
        # ~45 bytes must not trim other calendar lines (5 refs
        # counted 2 of 5 events away at 8100a1f). Stripped below
        # beside the protected markers.
        calendar_refs = sum(
            len(f', "ref": "{entry["ref"]}"')
            for entry in brief.get("calendar_today") or []
            if entry.get("ref"))
        return _size(brief) - markers * len(', "protected": true') \
            - items_size - calendar_refs

    # Obligations-first trim (c2): ambient detail — needs-review lines,
    # missed-reminder detail, the awaiting-sync sentence, calendar
    # detail, far/dateless lines, unaccepted titles beyond the first —
    # yields before any due-today/tomorrow/recent-overdue name, and
    # names drop whole (counted) before titles are mangled: a 12-char
    # title stub is neither speakable nor recognizable.
    # Phrasing yields before names: a model line is nicer wording for
    # a due line that title+due already state.
    for entry in reversed(brief["open_commitments"]):
        if _trim_size() <= limit:
            break
        entry.pop("line", None)
    while _trim_size() > limit and brief.get("needs_review"):
        append_overflow_item(
            items, brief["needs_review"].pop(), "needs_review")
        counts["needs_review"] = counts.get("needs_review", 0) + 1
        sync_overflow()
    if _trim_size() > limit:
        brief.pop("needs_review", None)
    # Missed detail yields beyond the first entry; missed_count stays.
    # Three missed entries with UUID refs ate ~330 chars in c2 — more
    # than three due lines — while the count carried the signal.
    while _trim_size() > limit and len(brief.get("missed_reminders", [])) > 1:
        brief["missed_reminders"].pop()
    if _trim_size() > limit:
        # The awaiting-sync sentence yields; its count never does.
        brief.pop("awaiting_phone_sync_line", None)
    # Far/dateless obligations yield before today's calendar: an event
    # today is today's business, a task due next week is not.
    while _trim_size() > limit and brief["open_commitments"]:
        if brief["open_commitments"][-1].get("protected"):
            break
        brief["open_commitments"].pop()
    # Calendar detail yields before protected obligations; counted.
    while _trim_size() > limit and brief.get("calendar_today"):
        append_overflow_item(
            items, brief["calendar_today"].pop(), "calendar_today")
        counts["calendar_today"] = counts.get("calendar_today", 0) + 1
        sync_overflow()
    # DR: only not-due-soon provisional titles yield at this stage.
    # A due-soon provisional is protected naming load (hedged, silence
    # ratifies nothing); popping every title beyond the first here --
    # before inbox_review/timezone/scope/missed detail below yield --
    # counted the second due-tomorrow item away on ignorer p3 days
    # 8-9 while ambient metadata survived.
    # Keep at least the most urgent provisional at this stage
    # (integration-25): a sole within-48h provisional (bucket
    # later_soon, due day-after-tomorrow) is the AB named-hedged
    # contract and must survive until ambient detail has yielded;
    # the later last-resort stage may still count it at tiny caps.
    while _trim_size() > limit and len(brief.get("unaccepted_due") or []) > 1:
        provisional = brief["unaccepted_due"]
        idx = next(
            (i for i in range(len(provisional) - 1, -1, -1)
             if _entry_bucket(provisional[i], today)
             not in {"overdue", "due_today", "due_tomorrow"}),
            None,
        )
        if idx is None:
            break
        append_overflow_item(
            items, provisional.pop(idx), "unaccepted_due")
        counts["unaccepted_due"] = counts.get("unaccepted_due", 0) + 1
        sync_overflow()
    # Protected due lines win over redundant counts (~50 chars together;
    # at max_chars=500 counts displaced a commitment in the harness).
    # Each restates a field that stays: needs_review_count repeats
    # overflow["needs_review"] once detail is trimmed, and
    # unreadable_captures is a subset of the pending count.
    # pending_inbox_count, missed_count, and overflow (dict + spoken
    # line) never yield — they are the only signal that work waits, a
    # reminder never fired, or more obligations exist than are shown.
    if any(entry.get("protected") for entry in brief["open_commitments"]):
        if _trim_size() > limit and counts.get("needs_review"):
            brief.pop("needs_review_count", None)
        if _trim_size() > limit and pending_inbox_count >= unreadable_captures:
            brief.pop("unreadable_captures", None)
    if _trim_size() > limit and brief.get("inbox_review"):
        # The planned-card count + waiting count never yield and are
        # never rewritten to raw pending rows (DP: count means
        # decision cards, pending_inbox_count carries raw rows);
        # only the top title yields, after ambient detail and
        # redundant counts, before protected due names do.
        brief["inbox_review"] = {
            **brief["inbox_review"], "top": None}
    if _trim_size() > limit:
        # The zone name yields before any protected title shortens.
        brief.pop("timezone", None)
    if _trim_size() > limit:
        # So does the truncated flag: overflow counts carry the signal.
        brief.pop("truncated", None)
    if _trim_size() > limit:
        # Scope label yields first among the metadata: at tiny budgets a
        # due-today name outranks restating the grant's scope (full
        # brief/search/commitments and server instructions carry the
        # explicit coverage signal), and it outranks neither the
        # shape-switch flag nor the sync state that switch must preserve.
        brief.pop("scope", None)
        brief.pop("scope_coverage", None)
    if _trim_size() > limit:
        # Shape-switch metadata yields before protected due titles do:
        # reason first, then reminder_sync shrinks to the one field the
        # compact shape otherwise lacks (missed/awaiting counts are
        # already top-level), then reminder_sync, then requested_mode.
        # shape_switched itself never yields — it is the flag.
        brief.pop("shape_switch_reason", None)
    if _trim_size() > limit and brief.get("reminder_sync"):
        brief["reminder_sync"] = {
            "last_phone_sync_at": brief["reminder_sync"].get("last_phone_sync_at")
        }
    if _trim_size() > limit:
        brief.pop("reminder_sync", None)
    if _trim_size() > limit:
        brief.pop("requested_mode", None)
    # Last missed detail yields before a due name does (count stays).
    while _trim_size() > limit and brief.get("missed_reminders"):
        brief["missed_reminders"].pop()

    def _pop_worst_open(groups: tuple[str, ...]) -> bool:
        """Drop the last named line of the lowest-priority group present."""
        for group in groups:
            for idx in range(len(brief["open_commitments"]) - 1, -1, -1):
                entry = brief["open_commitments"][idx]
                entry_group = (
                    obligation_group(entry, today) if today is not None
                    else _entry_bucket(entry, today)
                )
                if entry_group == group:
                    brief["open_commitments"].pop(idx)
                    bucket = _entry_bucket(entry, today)
                    append_overflow_item(items, entry, bucket)
                    counts[bucket] = counts.get(bucket, 0) + 1
                    sync_overflow()
                    return True
        return False

    # Admission rank is today > tomorrow > recent overdue > later, and
    # trim must not undo it (c4: tomorrow popped while recent-overdue
    # and a later provisional line stayed named). Later/dateless lines
    # anywhere in the list yield first, then provisional lines not due
    # within 48h (count + overflow stay — escalation honesty), then
    # the oldest recent-overdue names. Only then does tomorrow yield,
    # whole and counted, before any due-today title is shortened —
    # and before tomorrow titles are shortened either: "+2 more due
    # tomorrow" beats stubs (c2).
    while _trim_size() > limit and _pop_worst_open(
            ("dateless", "later", "later_soon")):
        pass
    while _trim_size() > limit and brief.get("unaccepted_due"):
        provisional = brief["unaccepted_due"]
        idx = next(
            (i for i in range(len(provisional) - 1, -1, -1)
             if _entry_bucket(provisional[i], today)
             not in {"overdue", "due_today", "due_tomorrow"}),
            None,
        )
        if idx is None:
            break
        append_overflow_item(
            items, provisional.pop(idx), "unaccepted_due")
        counts["unaccepted_due"] = counts.get("unaccepted_due", 0) + 1
        sync_overflow()
    # Oldest recent-overdue first: display order is due-ascending, so
    # the first recent-overdue line is the stalest actionable name.
    while _trim_size() > limit and today is not None:
        idx = next(
            (i for i, entry in enumerate(brief["open_commitments"])
             if obligation_group(entry, today) == "overdue_recent"),
            None,
        )
        if idx is None:
            break
        append_overflow_item(
            items, brief["open_commitments"].pop(idx), "overdue")
        counts["overdue"] = counts.get("overdue", 0) + 1
        sync_overflow()
    # DR: ambient detail has yielded and only protected due-soon
    # names remain at risk. On an adaptive wake brief, spend the
    # gate headroom (<=1200 chars / ~300 tokens) to name them --
    # committed tomorrow and hedged provisional alike -- before
    # counting any of them away. The raise is sized to the actual
    # deficit after trimming, so briefs that fit are unchanged and
    # the median only moves on mornings that were dropping due
    # names. An explicit (non-adaptive) cap is never raised.
    if adaptive and max_chars >= 900 and _trim_size() > limit and (
        any(_entry_bucket(e, today)
            in {"overdue", "due_today", "due_tomorrow"}
            for e in brief.get("unaccepted_due") or [])
        or any(_entry_bucket(e, today) == "due_tomorrow"
               for e in brief["open_commitments"])
    ):
        needed = _trim_size() + _budget_reserve(1200)
        if needed > effective_max:
            effective_max = min(1200, needed)
            limit = effective_max - _budget_reserve(effective_max)
    # EL (c29 p3): overdue provisional (unaccepted) names yield
    # before a tracked due-tomorrow/due-today name is counted away.
    # Day 12 named 4 overdue provisionals (incl. a misdated
    # duplicate) while both Jan-17 obligations fell into overflow;
    # day 13 counted a due-today consent the same way. Oldest
    # overdue provisional first, counted in overflow, and at least
    # one provisional stays named (escalation honesty; silence
    # ratifies nothing -- the count and remaining name carry it).
    def _pop_oldest_unaccepted_overdue() -> bool:
        provisional = brief.get("unaccepted_due") or []
        if len(provisional) <= 1:
            return False
        overdue_idx = [
            i for i, e in enumerate(provisional)
            if _entry_bucket(e, today) == "overdue"]
        if not overdue_idx:
            return False
        idx = min(
            overdue_idx,
            key=lambda i: str(provisional[i].get("due") or "9999"))
        append_overflow_item(
            items, provisional.pop(idx), "unaccepted_due")
        counts["overdue"] = counts.get("overdue", 0) + 1
        counts["unaccepted_due"] = counts.get("unaccepted_due", 0) + 1
        sync_overflow()
        return True

    while _trim_size() > limit and any(
            _entry_bucket(e, today) in {"due_today", "due_tomorrow"}
            for e in brief["open_commitments"]) \
            and _pop_oldest_unaccepted_overdue():
        pass
    while _trim_size() > limit and _pop_worst_open(("due_tomorrow",)):
        pass
    # Shortening is the last resort, and at speakable budgets it never
    # touches due-today/tomorrow titles. Floor 20 keeps a recognizable
    # name; an explicitly tiny budget (<700) keeps the old max-lines
    # behaviour the caller asked for (B9).
    def _shortenable() -> list[dict[str, Any]]:
        entries = (
            brief["open_commitments"] + brief.get("missed_reminders", [])
            + brief.get("unaccepted_due", [])
        )
        if effective_max >= 700 and today is not None:
            entries = [
                e for e in entries
                if _entry_bucket(e, today) not in {"due_today", "due_tomorrow"}
            ]
        return entries

    title_floor = 20 if effective_max >= 700 else 8
    while _trim_size() > limit and any(
        len(e["title"]) > title_floor + 1 for e in _shortenable()
    ):
        longest = max(_shortenable(), key=lambda e: len(e["title"]))
        # Strictly shrink every iteration (ellipsis included) or this loops.
        cut = max(title_floor, len(longest["title"]) - 9)
        longest["title"] = longest["title"][:cut].rstrip() + "…"
    # EL: same rule at the last resort -- a due-today tracked name
    # outranks stale overdue provisional names (c29 p3 day 13).
    while _trim_size() > limit and brief["open_commitments"] \
            and _pop_oldest_unaccepted_overdue():
        pass
    while _trim_size() > limit and brief["open_commitments"]:
        entry = brief["open_commitments"].pop()
        append_overflow_item(items, entry, _entry_bucket(entry, today))
        counts[_entry_bucket(entry, today)] = counts.get(_entry_bucket(entry, today), 0) + 1
        sync_overflow()
    while _trim_size() > limit and brief.get("missed_reminders"):
        brief["missed_reminders"].pop()
    while _trim_size() > limit and brief.get("unaccepted_due"):
        append_overflow_item(
            items, brief["unaccepted_due"].pop(), "unaccepted_due")
        counts["unaccepted_due"] = counts.get("unaccepted_due", 0) + 1
        sync_overflow()
    if _trim_size() > limit:
        brief.pop("unaccepted_due", None)
        # The numeric overflow stays; only its spoken line yields.
        brief.pop("overflow_line", None)
    for entry in brief["open_commitments"]:
        entry.pop("protected", None)
        entry.pop("deadline_timezone", None)
    for entry in brief.get("calendar_today") or []:
        entry.pop("ref", None)
    if counts and not brief.get("truncated"):
        # Origin-shape honesty flag, present only when true (absence =
        # nothing counted away). It yields to protected lines at tiny
        # budgets: overflow/overflow_line already carry the signal.
        brief["truncated"] = True
        if _size(brief) + _budget_reserve(effective_max) > effective_max:
            brief.pop("truncated", None)
    # FE: compact epistemics counts over the lines actually shown
    # (per-line provenance already rides each entry; no legend in the
    # speakable shape). Yields whole if it busts the budget.
    shown = brief.get("open_commitments") or []
    unaccepted_shown = brief.get("unaccepted_due") or []
    by_provenance: dict[str, int] = {}
    for entry in [*shown, *unaccepted_shown]:
        prov = entry.get("provenance")
        if prov:
            by_provenance[prov] = by_provenance.get(prov, 0) + 1
    # Only when there is something to hedge (inferred lines or held
    # count); an all-ratified morning pays zero label tokens.
    if by_provenance.get("inferred") or brief.get("held_due"):
        epistemics: dict[str, Any] = {
            "shown_by_provenance": by_provenance}
        if brief.get("held_due"):
            epistemics["held_count"] = int(
                brief["held_due"].get("count") or 0)
            epistemics["held_count_source"] = "held_due count surface"
        brief["epistemics"] = epistemics
        if _size(brief) + _budget_reserve(effective_max) > effective_max:
            brief.pop("epistemics", None)
    # FY budget reconciliation: attribution yields as a labelled
    # unlisted remainder before the brief busts its cap. One
    # listed row survives whenever the budget can carry it (aged
    # "+1 more overdue" stays attributable); GJ: at a tiny
    # explicit cap that cannot, attribution yields whole -- the
    # caller's cap is a contract and the overflow count/line
    # (never trimmed) still carries the signal. FY broke out of
    # this loop with one listed row left and shipped 579 bytes
    # against a 500 cap.
    if items:
        brief["overflow_items"] = items
        while _size(brief) + _budget_reserve(effective_max) \
                > effective_max:
            listed = [i for i in items
                      if "unlisted" not in i and "count_only" not in i]
            if not listed:
                # Only markers left and still over: they yield.
                items.clear()
                brief.pop("overflow_items", None)
                break
            dropped = listed[-1]
            items.remove(dropped)
            for item in items:
                if item.get("bucket") == dropped.get("bucket") \
                        and "unlisted" in item:
                    item["unlisted"] = int(item["unlisted"]) + 1
                    break
            else:
                items.append({
                    "bucket": dropped.get("bucket"), "unlisted": 1,
                    "reason": "budget",
                })
    return _with_budget(brief, effective_max)
