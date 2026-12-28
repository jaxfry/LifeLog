"""Ignored-Inbox escalation: an unaccepted deadline must never pass silently.

Accept-gated materialization is the trust hole the swarm found: photograph
the board, ignore the Inbox for three days, and the deadline passes unnamed
— no commitment, no reminder, brief reporting only a pending count. This
module closes it deterministically:

- ``escalation_entries`` names every safe pending obligation due within
  48 hours or overdue (title + due + bucket) as a *provisional*, hedged
  obligation: briefed/reminded without ratification, never materialized
  as a commitment and never treated as consent. Identity/structure/
  merge/sensitive/conflicting/low-confidence items are excluded --
  silence is not consent for identity (megaloop AB, RESULTS-c2 #1).
  Derived from the same Inbox preview accept would use, so
  brief/Inbox/notification can never disagree.
- ``sweep_inbox_escalations`` raises those items to high priority and
  surfaces ONE digest notification per owner personal day. The digest counts
  as one proactive action against the owner's proactive cap (appending to
  today's digest is not a new action); a cap of 0 suppresses the
  interruption but never the brief's honesty — the brief names it anyway.
- Provisional lead alerts (megaloop AT): the digest alone left the
  ignorer (never ratifies) with S1 items silent — it fired only inside
  48h, only when a sweep ran, and its title named nobody. A
  high-stakes provisional item (consequential as proposed, passing
  the one hedged-naming predicate as brief/digest -- DK)
  now also gets ONE named, explicitly
  unconfirmed lead alert scheduled for 09:00 owner-local three days
  before due (quiet-hours clamped, never at night), allocated against
  the same proactive push budget on its *firing* day, cancelled the
  moment the item is decided/suppressed/sealed, and never resurrected
  after dismissal. Ladder: lead (due-3d) -> digest (<=48h, title names
  the top item) -> brief overdue naming, decaying to counted-not-named
  after 7d overdue. Scheduling charges no ask budget and ratifies
  nothing: silence is not consent, and a typical user who triages
  before the lead fires never sees it.

``now`` is injectable everywhere so escalation is testable without clocks.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.context import ReviewItem
from app.models.files import Notification

ESCALATION_WINDOW = timedelta(hours=48)
NOTIFICATION_KIND = "inbox_escalation"
# Obligation-shaped pending kinds that may surface provisionally.
# Deliberately absent: inferred_structure / entity_merge / claim_conflict
# / commitment_revision / commitment_update (identity, conflict, or a
# change to already-tracked work -- silence must never ratify those),
# and note_actions (a bundle with no single title/due to hedge safely).
PROVISIONAL_KINDS = frozenset(
    {"source_obligation", "claim_confirmation", "commitment_acceptance",
     # Coverage-rescue hints only (payload rescue_obligations): a verbatim
     # dated line the reader missed. Plain abstention hints carry no
     # rescue payload and never surface provisionally.
     "reader_abstention"})
# DK: hedged naming has ONE predicate (naming_gate.hedged_nameable):
# grounding + modality/polarity + a coin-flip floor on the *reading*
# confidence. The replicated 0.70 (three quantities, 34 sites) is gone
# from naming; conclusion multipliers cannot kill a clean reading.
# Provisional lead alert (AT): one named hedged push per high-stakes
# provisional item, scheduled ahead so ratification cancels it before
# it ever fires. High-stakes is a structured signal (consequential
# flag set by the proposing service), never a keyword guess at
# money/health/legal. Caps/quiet/night remain the push enforcement.
LEAD_KIND = "provisional_lead"
LEAD_WINDOW_DAYS = 14
LEAD_DAYS_BEFORE = 3
# Rung offsets tried in order when the nominal firing day's push
# budget is full: earlier is still protection. Never inside the 48h
# digest window -- that rung owns due-2..due, and a lead firing the
# same day as the digest would spend the shared budget twice on one
# item (late-surfacing items compress to digest+brief, by design).
_LEAD_OFFSETS = (3, 4, 5)
_TITLE_PREFIXES = (
    "Track this obligation? ", "Check the photo before tracking: ",
    "Confirm this task: ", "Confirm this obligation: ",
    "Review discovered work: ",
)
_UNSAFE_FLAGS = frozenset(
    {"pending_conflict", "date_conflict", "ambiguous_match",
     "possible_duplicate", "cancellation"})


def _provisional_title(item: ReviewItem, preview: dict) -> str:
    title = str(preview.get("title") or item.title or "").strip()
    for prefix in _TITLE_PREFIXES:
        title = title.removeprefix(prefix)
    return title.strip()


def _effective_confidence(item: ReviewItem, preview: dict) -> float | None:
    """Proven *reading* confidence for hedged naming (DK; BY c7).

    ``item.confidence`` / ``preview["confidence"]`` are *conclusion*
    confidence: interpretation x authority (0.83 reported-third-party)
    x modality. Gating hedged naming on that quantity at 0.70 silently
    demanded interpretation >= 0.843, so cleanly-read S1s
    (interpretation 0.78-0.79, conclusion 0.647-0.656) died unseen.
    DK collapses the replicated 0.70 into naming_gate: a known
    interpretation governs; a conclusion at/above the coin-flip floor
    is a lower bound proving the reading; anything weaker (the 0.55
    attribution-cap column, a weak stamp) proves nothing and the
    reading is unknown -- hedged naming carries unknown, while a
    measured weak reading holds. No 0.69-vs-0.70 cliff either way.
    """
    from app.services.naming_gate import proven_reading_confidence

    if preview.get("confidence_unknown") and \
            preview.get("interpretation_confidence") is None:
        return None
    return proven_reading_confidence(
        interpretation_confidence=preview.get("interpretation_confidence"),
        stamped_conclusion=preview.get("confidence"),
        column_conclusion=item.confidence,
    )


def _provisionally_safe(item: ReviewItem, preview: dict, title: str) -> bool:
    """Where safe: hedged surfacing must not launder a guess into fact.

    Enforcement walls stay here (cancellation/conflict/date/sensitive);
    the reading judgement is the ONE naming predicate (DK). Audience
    walls (partition/quarantine/grant) are annotated by callers and
    are not decided here.
    """
    payload = item.payload or {}
    # A cancellation / moved deadline / conflict changes tracked work or
    # picks between readings; only an explicit verdict may do that.
    if payload.get("cancellation") or payload.get("moved_deadline"):
        return False
    if payload.get("conflicting_claim_ids"):
        return False
    if preview.get("cancellation") or preview.get("pending_conflict"):
        return False
    # GE notify wall: a quarantined consequential obligation is
    # never named provisionally -- brief, digest, and lead alert
    # all read this predicate. Recomputed from title+quote so
    # legacy cards and synthesized previews are walled identically;
    # the inbox ratification ask is its only surface.
    if preview.get("breaker") or "consequential_breaker" in (
            set(preview.get("flags") or [])
            | set(preview.get("blockers") or [])):
        return False
    from app.services.obligation_breaker import classify_obligation

    if classify_obligation(title, quote=preview.get("quote")):
        return False
    if _UNSAFE_FLAGS & set(preview.get("flags") or []):
        return False
    if _UNSAFE_FLAGS & set(preview.get("blockers") or []):
        return False
    # Ambiguous dates name hedged on their provisional date (audit
    # §11); conflict/unknown have no date to hedge and hold.
    if preview.get("date_status") in {"conflict", "unknown"}:
        return False
    from app.services.naming_gate import hedged_nameable

    # DL x DK: a sensitive title is not unsafe for the owner (the
    # screen gates inference minting / tier-0 broadcast / grant /
    # egress; entries carry owner_sensitive_annotation so push and
    # grant surfaces count-only / exclude instead of naming), but
    # the reading judgement is still DK's one predicate --
    # conditional/negated/weak readings hold even when sensitive.
    return hedged_nameable(
        title=title,
        modality=preview.get("modality"),
        polarity=preview.get("polarity"),
        interpretation_confidence=_effective_confidence(item, preview),
        flags=[*(preview.get("flags") or []),
               *(preview.get("blockers") or [])],
    )


def _owner_annotation(title: str) -> dict:
    from app.services.amendments import owner_sensitive_annotation

    return owner_sensitive_annotation(title)


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def escalation_bucket(
    due: date, today: date, *, window_days: int = 2,
) -> str | None:
    """Bucket for a due date, or None when it is not yet escalating."""
    days = (due - today).days
    if days < 0:
        return "overdue"
    if days == 0:
        return "due_today"
    if days == 1:
        return "due_tomorrow"
    if days == 2:
        return "due_within_48h"
    if days <= window_days:
        return "due_within_lead_window"
    return None


def escalation_entries(
    items: list[ReviewItem],
    previews: dict[uuid.UUID, dict],
    *,
    now: datetime,
    today: date,
    due_label=None,
    window_days: int = 2,
) -> list[dict[str, Any]]:
    """Provisional obligations due within 48h/overdue, most urgent first.

    ``window_days`` > 2 widens to the lead-alert window (AT); brief and
    digest callers keep the 48h default so their admission is unchanged.

    Hedged and unratified: naming one here creates no commitment, arms
    no tracked reminder, and records no verdict. ``previews`` carries
    source-obligation previews plus, for the other provisional kinds,
    a synthesized {title, due_date/due_at, confidence} preview.
    """
    entries: list[dict[str, Any]] = []
    for item in items:
        if item.kind not in PROVISIONAL_KINDS or item.status != "pending":
            continue
        if (item.payload or {}).get("cancellation"):
            # A pending closure decision is not an unaccepted deadline;
            # naming it as one would brief cancelled work as due.
            continue
        preview = previews.get(item.id) or {}
        if item.kind == "source_obligation" and not preview.get("source_available"):
            continue
        title = _provisional_title(item, preview)
        if not _provisionally_safe(item, preview, title):
            continue
        due_date: date | None = None
        if preview.get("due_date"):
            try:
                due_date = date.fromisoformat(str(preview["due_date"]))
            except ValueError:
                due_date = None
        due_at: datetime | None = None
        if preview.get("due_at"):
            try:
                due_at = datetime.fromisoformat(str(preview["due_at"]))
            except ValueError:
                due_at = None
            if due_at is not None and due_date is None:
                # Deadline-local date, never UTC's (late-evening deadlines).
                try:
                    zone = ZoneInfo(str(preview.get("timezone") or "UTC"))
                except Exception:
                    zone = ZoneInfo("UTC")
                due_date = due_at.replace(tzinfo=UTC).astimezone(zone).date()
        if due_at is not None and due_label is not None:
            due_date = due_label(due_at)
        if due_date is None:
            continue
        # Precise deadlines escalate on the clock; date-only ones on the
        # owner's calendar (due in 2 days is inside the 48h promise).
        # An explicit due_date governs over a late-evening due_at on
        # that date, or date-only work would escalate a day late.
        horizon = (ESCALATION_WINDOW if window_days <= 2
                   else timedelta(days=window_days + 1))
        if (due_at is not None and not preview.get("due_date")
                and due_at > now + horizon):
            continue
        bucket = escalation_bucket(due_date, today, window_days=window_days)
        if bucket is None:
            continue
        entries.append({
            "review_item_id": str(item.id),
            "title": title,
            "due_date": due_date.isoformat(),
            "due_at": due_at.isoformat() if due_at else None,
            "bucket": bucket,
            "days_until_due": (due_date - today).days,
            "priority": "high",
            "unaccepted": True,
            "provisional": True,
            "hedge": (
                f"Possible deadline (not confirmed): {title} "
                f"due {due_date.isoformat()}"
            ),
            "kind": item.kind,
            # Stakes as proposed, not as escalated: the digest sweep
            # flips consequential for priority, and that flip must not
            # launder a low-stakes item into lead-alert eligibility.
            # Integration-22: an acceptance preview recomputes
            # consequential from the linked row (matched stamp only)
            # -- that as-proposed value wins over the card column,
            # which older mints could stamp from an unmatched stamp
            # or the sweep's own priority flip.
            "consequential": (
                bool(preview["consequential"])
                if "consequential" in preview
                else bool(item.consequential) and not (
                    item.payload or {}).get("escalation_consequential")),
            # BY: interpretation confidence when known (see
            # _effective_confidence); lead eligibility reads this.
            "confidence": _effective_confidence(item, preview),
            "commitment_id": preview.get("commitment_id") or (
                (item.payload or {}).get("commitment_id")),
            "capture_id": preview.get("capture_id")
            or (str(item.capture_id) if item.capture_id else None),
            "date_status": preview.get("date_status"),
            "flags": list(preview.get("flags") or []),
            # Integration-22: carry the row's own matched stamp so
            # lead allocation can order/displace by tier, as DE's
            # direct entries already do.
            **({"s1_metadata": preview["s1_metadata"]}
               if preview.get("s1_metadata") else {}),
            **_owner_annotation(title),
        })
    rank = {"overdue": 0, "due_today": 1, "due_tomorrow": 2,
            "due_within_48h": 3, "due_within_lead_window": 4}
    entries.sort(key=lambda e: (
        rank[e["bucket"]], e["due_date"], e["title"].casefold(),
        e["review_item_id"],
    ))
    return entries


async def owner_timezone(session: AsyncSession, owner_user_id: uuid.UUID) -> ZoneInfo:
    from app.models.captures import Capture
    from app.models.planning import PlanningProfile

    name = await session.scalar(
        select(PlanningProfile.timezone).where(
            PlanningProfile.owner_user_id == owner_user_id,
        )
    )
    if not name:
        name = await session.scalar(
            select(Capture.timezone).where(
                Capture.user_id == owner_user_id,
                col(Capture.timezone).is_not(None),
            ).order_by(col(Capture.captured_at).desc()).limit(1)
        )
    try:
        return ZoneInfo(str(name or "UTC"))
    except Exception:
        return ZoneInfo("UTC")


async def provisional_entries_for_items(
    session: AsyncSession,
    items: list[ReviewItem],
    *,
    now: datetime,
    today: date,
    due_label=None,
    window_days: int = 2,
) -> list[dict[str, Any]]:
    """Provisional entries for already-scoped pending items (brief path).

    Synthesizes previews for claim_confirmation (due stamped on the
    payload at charge time) and commitment_acceptance (due read from
    the still-suggested commitment; reading it ratifies nothing).
    """
    from app.services.inbox import obligation_previews

    candidates = [i for i in items if i.kind in PROVISIONAL_KINDS]
    if not candidates:
        return []
    previews = await obligation_previews(
        session, candidates, now=now, include_moved=False,
    )
    # CZ2: BY corrected the gate quantity (interpretation, not
    # conclusion) for source_obligation previews only. A claim card
    # carries conclusion confidence on the item while the claim holds
    # interpretation/modality/polarity -- without reading them here,
    # the same cleanly-read S1 died hedged-naming as a claim card
    # that BY rescued as a source card, once BW digest budgeting
    # stopped the typical actor accepting it into a planned row.
    claim_ids = []
    for item in candidates:
        if item.kind != "claim_confirmation":
            continue
        raw = (item.payload or {}).get("claim_id") or (
            str(item.source_id)
            if item.source_type == "memory_claim" else None)
        try:
            claim_ids.append(uuid.UUID(str(raw)))
        except (ValueError, TypeError):
            pass
    claims = {}
    if claim_ids:
        from app.models.claims import MemoryClaim

        claims = {
            row.id: row for row in (await session.execute(
                select(MemoryClaim).where(col(MemoryClaim.id).in_(claim_ids))
            )).scalars()
            if row.owner_user_id in {i.user_id for i in candidates}
        }
    commitment_ids = []
    for item in candidates:
        if item.kind == "claim_confirmation":
            # Only commitment claims ("Confirm this task:") are
            # obligations; a measurement/memory confirmation with a
            # date in its value is not a deadline to remind about.
            if not str(item.title or "").startswith("Confirm this task:"):
                continue
            payload = item.payload or {}
            raw = payload.get("claim_id") or (
                str(item.source_id)
                if item.source_type == "memory_claim" else None)
            try:
                claim = claims.get(uuid.UUID(str(raw))) if raw else None
            except ValueError:
                claim = None
            previews[item.id] = {
                "title": _provisional_title(item, {}),
                "due_date": payload.get("due_date") or payload.get("due_local_date"),
                "due_at": payload.get("due_at"),
                "confidence": item.confidence,
                "interpretation_confidence": (
                    claim.interpretation_confidence if claim else None),
                "modality": claim.modality if claim else None,
                "polarity": claim.polarity if claim else None,
                "flags": list(payload.get("surface_flags") or []),
            }
        elif item.kind == "commitment_acceptance":
            payload = item.payload or {}
            previews[item.id] = {
                "title": _provisional_title(item, {}),
                "due_date": payload.get("due_date") or payload.get("due_local_date"),
                "due_at": payload.get("due_at"),
                "confidence": item.confidence,
                "flags": [],
            }
            raw = payload.get("commitment_id") or (
                str(item.source_id) if item.source_type == "commitment" else None)
            if raw:
                try:
                    commitment_ids.append(uuid.UUID(str(raw)))
                except ValueError:
                    pass
    if commitment_ids:
        from app.models.files import Commitment

        commitments = {
            row.id: row for row in (await session.execute(
                select(Commitment).where(col(Commitment.id).in_(commitment_ids))
            )).scalars()
            if row.owner_user_id in {i.user_id for i in candidates}
            and row.status == "suggested"
        }
        for item in candidates:
            if item.kind != "commitment_acceptance":
                continue
            payload = item.payload or {}
            raw = payload.get("commitment_id") or (
                str(item.source_id) if item.source_type == "commitment" else None)
            try:
                record = commitments.get(uuid.UUID(str(raw))) if raw else None
            except ValueError:
                record = None
            if record is None:
                # Already tracked/decided elsewhere: not provisional.
                previews.pop(item.id, None)
                continue
            preview = previews[item.id]
            preview["title"] = record.title
            preview["due_at"] = (
                record.due_at.isoformat() if record.due_at else preview["due_at"])
            preview["due_date"] = (
                (record.data or {}).get("due_date")
                or (record.data or {}).get("due_local_date")
                or preview["due_date"])
            # CZ2: same quantity correction as claim cards -- the
            # suggested row may carry interpretation confidence /
            # modality in its data while item+record confidence are
            # conclusion-shaped.
            # Integration-22 (DE x DB): the sweep ensures an
            # acceptance card before the ladder runs, and the card
            # entry then replaces DE's direct suggested entry -- so
            # the card preview must apply DE's reading quantity or
            # the c21-shape row (no interpretation score, column
            # confidence None / 0.55 attribution cap, consequential
            # + conclusion confidence only in s1_metadata) still
            # never leads in the real sweep flow. Same rules as
            # _suggested_commitment_entries (DK naming_gate): a known
            # interpretation governs (weak holds); a matched stamp /
            # column conclusion at/above the floor is a lower bound
            # proving the reading; anything weaker is unknown and
            # names hedged, never exclusion on the attribution-cap
            # column. Consequential likewise reads only a matched
            # stamp.
            from app.services.amendments import obligation_title

            data = record.data or {}
            interpretation = data.get("interpretation_confidence")
            if interpretation is None and isinstance(
                    data.get("extraction"), dict):
                interpretation = data["extraction"].get(
                    "interpretation_confidence")
            meta = data.get("s1_metadata") or {}
            meta_matches = bool(
                isinstance(meta, dict)
                and obligation_title(str(meta.get("title") or ""))
                .casefold() == str(record.title or "").strip().casefold()
                and str(meta.get("due_date") or "")[:10]
                == str(preview["due_date"] or "")[:10])
            preview["consequential"] = bool(
                data.get("consequential")
                or (meta_matches and meta.get("consequential")))
            if meta_matches:
                preview["s1_metadata"] = meta
            from app.services.naming_gate import proven_reading_confidence

            reading = proven_reading_confidence(
                interpretation_confidence=interpretation,
                stamped_conclusion=(
                    meta.get("confidence") if meta_matches else None),
                column_conclusion=record.confidence,
            )
            preview["commitment_id"] = str(record.id)
            preview["interpretation_confidence"] = reading
            preview["confidence"] = reading
            preview["confidence_unknown"] = reading is None
            preview["modality"] = data.get("modality")
            preview["polarity"] = data.get("polarity")
    entries = escalation_entries(
        candidates, previews, now=now, today=today, due_label=due_label,
        window_days=window_days,
    )
    # Coverage rescue (AR): each verbatim dated line the reader missed is
    # a hedged provisional obligation, same safety screen as a pending
    # source card. No rescue payload -> no entry (plain hint stays quiet).
    for item in candidates:
        if item.kind != "reader_abstention" or item.status != "pending":
            continue
        for rescue in (item.payload or {}).get("rescue_obligations") or []:
            title = str(rescue.get("title") or "").strip()
            try:
                due_date = date.fromisoformat(str(rescue.get("due_date")))
            except (TypeError, ValueError):
                continue
            if not _provisionally_safe(item, {}, title):
                continue
            # GE: a verbatim rescue line is still a stranger's
            # transfer instruction when it is breaker-shaped.
            from app.services.obligation_breaker import (
                classify_obligation,
            )

            if classify_obligation(title):
                continue
            bucket = escalation_bucket(due_date, today)
            if bucket is None:
                continue
            entries.append({
                "review_item_id": str(item.id),
                "title": title,
                "due_date": due_date.isoformat(),
                "due_at": None,
                "bucket": bucket,
                "days_until_due": (due_date - today).days,
                "priority": "high",
                "unaccepted": True,
                "provisional": True,
                "hedge": (
                    f"Possible deadline (not confirmed): {title} "
                    f"due {due_date.isoformat()}"),
                "kind": item.kind,
                "capture_id": (str(item.capture_id)
                               if item.capture_id else None),
                "date_status": "resolved",
                "flags": ["coverage_rescue"],
            })
    # AR re-sort after coverage rescue; AT lead bucket ranks last.
    rank = {"overdue": 0, "due_today": 1, "due_tomorrow": 2,
            "due_within_48h": 3, "due_within_lead_window": 4}
    entries.sort(key=lambda e: (
        rank[e["bucket"]], e["due_date"], e["title"].casefold(),
        e["review_item_id"]))
    await _annotate_partitions(session, candidates, entries)
    # One obligation, one provisional line: a pending source card and a
    # coverage-rescue card for the same title+due (email reader missed,
    # chat source carded) must not name it twice in brief/digest.
    seen: set[tuple[str, str, str]] = set()
    deduped = []
    for entry in sorted(
            entries,
            key=lambda e: e.get("kind") == "reader_abstention"):
        key = (entry["title"].casefold(), entry["due_date"],
               str(entry.get("subject_id")))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(entry)
    deduped.sort(key=lambda e: (
        rank[e["bucket"]], e["due_date"], e["title"].casefold(),
        e["review_item_id"]))
    # FG defence in depth (aged c32 defect 3): a subject retired by
    # an explicit closure announcement is never named or counted
    # overdue again, even if an old-evidence card is re-minted after
    # the closure. The retirement stamp is the tombstone; entries
    # feed both unaccepted_due naming and overflow counting, so
    # filtering here retires both surfaces at once.
    owners = {i.user_id for i in candidates}
    if owners and deduped:
        from app.models.captures import Capture
        from app.services.inbox import (
            closure_subject_match,
            closure_tombstone_matches,
            closure_tombstones,
        )

        closed_labels = []
        for row in (await session.execute(select(ReviewItem).where(
            col(ReviewItem.user_id).in_(list(owners)),
            ReviewItem.status == "dismissed",
            col(ReviewItem.kind).in_(list(PROVISIONAL_KINDS)),
        ))).scalars():
            stamp = (row.payload or {}).get("closure_retired") or {}
            if stamp.get("candidate"):
                closed_labels.append(str(stamp["candidate"]))
        # FI: the closure tombstone persists even when no card
        # existed at closure time (aged c33 batch order), so the
        # defence keys on it too -- with the entry capture's time
        # as evidence time, so a new cycle after the closure names.
        tombstones = []
        for owner in owners:
            tombstones.extend(await closure_tombstones(session, owner))
        capture_times = {}
        capture_ids = []
        for entry in deduped:
            try:
                capture_ids.append(uuid.UUID(str(entry.get("capture_id"))))
            except (ValueError, TypeError):
                pass
        if capture_ids:
            capture_times = {
                str(row.id): row.captured_at
                for row in (await session.execute(select(Capture).where(
                    col(Capture.id).in_(capture_ids)))).scalars()
            }
        if closed_labels or tombstones:
            deduped = [
                entry for entry in deduped
                if not any(closure_subject_match(entry["title"], label)
                           for label in closed_labels)
                and not closure_tombstone_matches(
                    tombstones, entry["title"],
                    capture_times.get(str(entry.get("capture_id"))),
                    partition=(entry.get("subject_id"),
                               entry.get("subject_kind") or "self"))
            ]
    return deduped


async def _annotate_partitions(session, items, entries) -> None:
    """Tag each provisional entry with its subject partition (Y walls).

    AB predates subject partitions: without this, a sealed proxy's
    unaccepted deadline would be named in the owner's digest push and
    a walled brief could not tell its own provisional items from
    another partition's. Partition comes from the suggested
    commitment (commitment_acceptance) or the source capture;
    unlinked legacy items are self. Unknown/other-unpartitioned
    captures belong to nobody and are never open.
    """
    from app.models.captures import Capture
    from app.models.files import Commitment
    from app.services.subjects import list_subjects, subject_is_open

    by_id = {str(i.id): i for i in items}
    capture_ids = [i.capture_id for i in items if i.capture_id]
    captures = {}
    if capture_ids:
        captures = {row.id: row for row in (await session.execute(
            select(Capture).where(col(Capture.id).in_(capture_ids))
            .execution_options(populate_existing=True)
        )).scalars()}
    commitment_ids = []
    for i in items:
        if i.kind == "commitment_acceptance":
            raw = (i.payload or {}).get("commitment_id") or (
                str(i.source_id) if i.source_type == "commitment" else None)
            try:
                commitment_ids.append(uuid.UUID(str(raw)))
            except (ValueError, TypeError):
                pass
    commitments = {}
    if commitment_ids:
        commitments = {row.id: row for row in (await session.execute(
            select(Commitment).where(col(Commitment.id).in_(commitment_ids))
            .execution_options(populate_existing=True)
        )).scalars()}
    owners = {i.user_id for i in items}
    subjects = {}
    for owner in owners:
        for subject in await list_subjects(session, owner):
            subjects[subject.id] = subject
    for entry in entries:
        item = by_id.get(entry["review_item_id"])
        subject_id = None
        subject_kind = "self"
        record = None
        if item is not None and item.kind == "commitment_acceptance":
            raw = (item.payload or {}).get("commitment_id") or (
                str(item.source_id) if item.source_type == "commitment" else None)
            try:
                record = commitments.get(uuid.UUID(str(raw)))
            except (ValueError, TypeError):
                record = None
        quarantined = False
        if record is not None:
            subject_id = record.subject_id
            subject_kind = "other" if subject_id else "self"
            from app.services.shared_device import commitment_quarantined

            quarantined = commitment_quarantined(record.data)
        if item is not None and item.capture_id in captures:
            capture = captures[item.capture_id]
            if record is None:
                subject_id = capture.subject_id
                subject_kind = capture.subject_kind or "self"
            # BX: unknown/other actor (or unknown subject) without an
            # open partition is quarantined from brief/push even if
            # subject reads self -- and even when a clean commitment
            # record also links the card (integration-14: either
            # linkage quarantining holds the entry).
            quarantined = quarantined or (
                capture.subject_id is None and (
                    capture.actor_kind != "owner"
                    or (capture.subject_kind or "self") == "unknown"))
        if subject_id is not None:
            subject = subjects.get(subject_id)
            is_open = subject is not None and subject_is_open(subject)
            if subject is not None and subject.kind == "self":
                subject_kind = "self"
        else:
            is_open = subject_kind == "self"
        entry["subject_id"] = str(subject_id) if subject_id else None
        entry["subject_kind"] = subject_kind
        entry["subject_open"] = is_open and not quarantined
        entry["attribution_quarantined"] = quarantined


def _entries_identity_twin(left: dict[str, Any],
                           right: dict[str, Any]) -> bool:
    """CZ1 identity between two provisional entries (title core +
    same due + same subject partition, or shared source capture)."""
    from app.services.commitments import (
        obligation_identity_match,
        same_subject_partition,
    )

    if not same_subject_partition(
            left.get("subject_id"), left.get("subject_kind"),
            right.get("subject_id"), right.get("subject_kind")):
        return False
    shared = bool(left.get("capture_id")) and \
        left.get("capture_id") == right.get("capture_id")
    return obligation_identity_match(
        left["title"], left["due_date"], right["title"],
        right["due_date"], shared_source=shared)


async def _twin_suppresses_entry(
    session: AsyncSession, owner_user_id: uuid.UUID, *,
    title: str, due_date: str, subject_id: uuid.UUID | None,
    subject_kind: str | None = None,
    capture_ids: set[str] | None = None,
    exclude_id: uuid.UUID | None = None,
) -> bool:
    """A held identity twin suppresses naming; a planned twin owns
    the push rung. Integration-17: CZ2 direct reading must not
    double-push beside CZ1's planned/held twin, and naming the
    plain copy of a quarantined obligation leaks it."""
    if subject_id is None and (subject_kind or "self") != "self":
        return True  # unknown/other partition: fail closed
    from app.models.files import Commitment
    from app.services.commitments import open_identity_twins
    from app.services.shared_device import commitment_link_quarantined

    if exclude_id is not None:
        own = await session.get(Commitment, exclude_id)
        if own is not None and own.owner_user_id == owner_user_id \
                and own.status in {"planned", "in_progress"}:
            return True  # promoted already; planned reminder owns it
    for twin in await open_identity_twins(
            session, owner=owner_user_id, title=title, due_date=due_date,
            subject_id=subject_id, capture_ids=capture_ids,
            exclude_id=exclude_id):
        if twin.status in {"planned", "in_progress"}:
            # Planned owns push -- unless the planned row itself is
            # held, in which case it suppresses for quarantine too.
            return True
        if await commitment_link_quarantined(
                session, owner_user_id, twin.data, twin.mapping_key,
                title=twin.title):
            return True
    return False


async def _suggested_commitment_entries(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    today: date,
    window_days: int,
    existing: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Provisional entries read directly from suggested commitments.

    CZ2 (RESULTS-c8): push depended on the ask-card surface. A
    suggested commitment minted without a provisional card (BU/BN
    extraction commits the date reading, owner ratifies later) had
    no push rung at all -- ensure_due_reminder skips suggested,
    plan_owner_pushes read only planned, the AT ladder only cards --
    and a digest-deferred member whose card kind gated on conclusion
    confidence never named. The brief already reads commitments
    directly; the push ladder now does too, hedged, deduped against
    card entries for the same obligation (one naming, whichever
    surface saw it first), and under the same safety walls:
    quarantine, closure-pending, unresolved/conflicting date,
    conditional/negated reading, and a measured weak reading all
    hold it (DK naming predicate; ambiguous dates name hedged on
    their provisional date). A sensitive title does not hold it
    for the owner (DL): the entry is annotated owner-only /
    not broadcast-safe, so push counts it and grants exclude it.
    Unknown reading names hedged; lead eligibility is
    consequential-as-proposed plus the same predicate (and, for
    sensitive entries, never a named lead -- tier-0 wall),
    bounded by caps/quiet. Nothing here ratifies or charges an ask.
    """
    from app.models.files import Commitment
    from app.services.shared_device import (
        commitment_link_quarantined,
        commitment_quarantined,
    )
    from app.services.subjects import list_subjects, subject_is_open

    rows = list((await session.execute(select(Commitment).where(
        Commitment.owner_user_id == owner_user_id,
        Commitment.status == "suggested",
    ))).scalars())
    # Deterministic representative when identity twins both survive
    # as rows (legacy duplicates): earliest mint names, rest dedupe.
    rows.sort(key=lambda r: (r.created_at, str(r.id)))
    if not rows:
        return []
    # BY closure wall, push side: work a source announced done/
    # cancelled, verdict outstanding, is not named as due.
    closure_rows = list((await session.execute(select(
        ReviewItem.payload,
    ).where(
        ReviewItem.user_id == owner_user_id,
        ReviewItem.kind == "source_obligation",
        ReviewItem.status == "pending",
        ReviewItem.payload["cancellation"]["commitment_id"]
        .as_string().is_not(None),
    ))).scalars())
    closure_ids = {
        str((payload or {}).get("cancellation", {}).get("commitment_id"))
        for payload in closure_rows
    }
    # FI: suggested row minted after the closure from pre-closure
    # evidence is cancelled work, same tombstone as card entries.
    from app.services.inbox import (
        closure_tombstone_matches,
        closure_tombstones,
    )

    tombstones = await closure_tombstones(session, owner_user_id)
    subjects = {
        subject.id: subject
        for subject in await list_subjects(session, owner_user_id)
    }
    seen_commitments = {
        str(entry["commitment_id"]) for entry in existing
        if entry.get("commitment_id")
    }
    entries: list[dict[str, Any]] = []
    for row in rows:
        if str(row.id) in seen_commitments or str(row.id) in closure_ids:
            continue
        data = row.data or {}
        title = str(row.title or "").strip()
        if not title:
            continue
        # DL: sensitive titles surface to the owner hedged+labelled;
        # broadcast/grant consumers read the annotation below.
        if commitment_quarantined(data) or data.get("cancellation"):
            continue
        _partition = (
            str(row.subject_id) if row.subject_id else None,
            "other" if row.subject_id else "self")
        if tombstones and closure_tombstone_matches(
                tombstones, title, None, partition=_partition):
            # Evidence time from linked captures, when known: a
            # new cycle captured after the closure still names.
            from app.models.captures import Capture

            linked = [str(v) for v in data.get("capture_ids") or []]
            for key in ("capture_id", "source_capture_id"):
                if data.get(key):
                    linked.append(str(data[key]))
            evidence_at = None
            for raw in linked:
                try:
                    capture = await session.get(
                        Capture, uuid.UUID(str(raw)))
                except (ValueError, TypeError):
                    capture = None
                if capture is not None and capture.captured_at and (
                        evidence_at is None
                        or capture.captured_at > evidence_at):
                    evidence_at = capture.captured_at
            if closure_tombstone_matches(
                    tombstones, title, evidence_at,
                    partition=_partition):
                continue
        if data.get("date_status") in {"conflict", "unknown"}:
            continue
        if (data.get("date_needs_review") or data.get("requires_review")
                or data.get("extraction_uncertain")):
            continue
        if await commitment_link_quarantined(
                session, owner_user_id, data, row.mapping_key,
                title=row.title):
            continue
        due_date: date | None = None
        raw_due = data.get("due_local_date") or data.get("due_date")
        if raw_due:
            try:
                due_date = date.fromisoformat(str(raw_due)[:10])
            except ValueError:
                due_date = None
        if due_date is None and row.due_at is not None:
            try:
                zone = ZoneInfo(str(data.get("deadline_timezone") or "UTC"))
            except Exception:
                zone = ZoneInfo("UTC")
            due_date = row.due_at.replace(tzinfo=UTC).astimezone(zone).date()
        if due_date is None:
            continue
        bucket = escalation_bucket(due_date, today, window_days=window_days)
        if bucket is None:
            continue
        interpretation = data.get("interpretation_confidence")
        if interpretation is None and isinstance(
                data.get("extraction"), dict):
            interpretation = data["extraction"].get(
                "interpretation_confidence")
        # DE c21 shape + DK: no interpretation score, column None /
        # 0.55 attribution cap, conclusion only in a matched stamp.
        # proven_reading_confidence: known interpretation governs
        # (weak holds via the predicate below); a matched stamp /
        # column at/above the floor proves the reading; weaker is
        # unknown and names hedged, not excluded.
        meta = data.get("s1_metadata") or {}
        from app.services.amendments import obligation_title

        meta_matches = bool(
            isinstance(meta, dict)
            and obligation_title(str(meta.get("title") or ""))
            .casefold() == title.casefold()
            and str(meta.get("due_date") or "")[:10]
            == due_date.isoformat())
        from app.services.naming_gate import (
            hedged_nameable,
            proven_reading_confidence,
        )

        confidence = proven_reading_confidence(
            interpretation_confidence=interpretation,
            stamped_conclusion=(
                meta.get("confidence") if meta_matches else None),
            column_conclusion=row.confidence,
        )
        if not hedged_nameable(
                title=title, modality=data.get("modality"),
                polarity=data.get("polarity"),
                interpretation_confidence=confidence,
                flags=[*(data.get("flags") or []),
                       *(data.get("blockers") or [])]):
            continue
        subject_id = row.subject_id
        if subject_id is not None:
            subject = subjects.get(subject_id)
            subject_kind = (
                "self" if subject is not None and subject.kind == "self"
                else "other")
            subject_open = subject is not None and subject_is_open(subject)
        else:
            subject_kind, subject_open = "self", True
        # Integration-17 identity dedupe: paraphrase twins (CZ1
        # identity, not exact title) name once across card entries,
        # earlier suggested twins, planned twins (planned owns push)
        # and held twins (quarantine suppresses the plain copy).
        capture_id_set = {
            str(raw) for raw in (data.get("capture_ids") or [])}
        for _key in ("capture_id", "source_capture_id"):
            if data.get(_key):
                capture_id_set.add(str(data[_key]))
        candidate = {
            "title": title, "due_date": due_date.isoformat(),
            "subject_id": str(subject_id) if subject_id else None,
            "subject_kind": subject_kind,
            "capture_id": next(iter(capture_id_set), None),
        }
        if any(_entries_identity_twin(candidate, entry)
               for entry in existing + entries):
            continue
        if await _twin_suppresses_entry(
                session, owner_user_id, title=title,
                due_date=due_date.isoformat(), subject_id=subject_id,
                subject_kind=subject_kind, capture_ids=capture_id_set,
                exclude_id=row.id):
            continue
        consequential = bool(
            data.get("consequential")
            or (meta_matches and meta.get("consequential")))
        capture_ids = data.get("capture_ids") or []
        entries.append({
            "review_item_id": f"commitment:{row.id}",
            "commitment_id": str(row.id),
            "title": title,
            "due_date": due_date.isoformat(),
            "due_at": row.due_at.isoformat() if row.due_at else None,
            "bucket": bucket,
            "days_until_due": (due_date - today).days,
            "priority": "high",
            "unaccepted": True,
            "provisional": True,
            "hedge": (
                f"Possible deadline (not confirmed): {title} "
                f"due {due_date.isoformat()}"),
            "kind": "suggested_commitment",
            "consequential": consequential,
            "confidence": confidence,
            "capture_id": data.get("capture_id") or (
                str(capture_ids[0]) if capture_ids else None),
            "date_status": data.get("date_status"),
            "flags": [],
            "subject_id": str(subject_id) if subject_id else None,
            "subject_kind": subject_kind,
            "subject_open": subject_open,
            "attribution_quarantined": False,
            # DE: carry the row's own stamp (title+due matched) so
            # lead allocation can order/displace by tier; direct
            # entries have no card row to stamp from.
            **({"s1_metadata": meta} if meta_matches else {}),
            **_owner_annotation(title),
        })
    return entries


async def pending_escalations(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    now: datetime | None = None,
    window_days: int = 2,
) -> list[dict[str, Any]]:
    """Escalating pending obligations for one owner (suppression-aware)."""
    from app.services.brief_quality import load_suppression_patterns, matches_suppression

    moment = now or _utcnow()
    from app.services.personal_day import (
        owner_anchor,
        personal_day_label,
        resolve_personal_day,
    )

    anchor, anchor_tz = await owner_anchor(session, owner_user_id)
    # "Today" is the owner's personal day (wake-to-wake) when anchored;
    # unanchored this is exactly the legacy owner-local calendar date.
    today = resolve_personal_day(moment, anchor_tz, anchor).label
    due_label = (
        (lambda instant: personal_day_label(instant, anchor_tz, anchor))
        if anchor is not None else None
    )
    items = list((await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_user_id,
        col(ReviewItem.kind).in_(list(PROVISIONAL_KINDS)),
        ReviewItem.status == "pending",
    ))).scalars())
    entries = await provisional_entries_for_items(
        session, items, now=moment, today=today, due_label=due_label,
        window_days=window_days,
    ) if items else []
    # Integration-17: card entries dedupe by CZ1 identity among
    # themselves and against planned/held twins (planned owns push,
    # held suppresses) before direct suggested entries join.
    deduped: list[dict[str, Any]] = []
    for entry in entries:
        try:
            entry_subject = uuid.UUID(str(entry["subject_id"])) \
                if entry.get("subject_id") else None
        except (ValueError, TypeError):
            entry_subject = None
        try:
            entry_commitment = uuid.UUID(str(entry["commitment_id"])) \
                if entry.get("commitment_id") else None
        except (ValueError, TypeError):
            entry_commitment = None
        if await _twin_suppresses_entry(
                session, owner_user_id, title=entry["title"],
                due_date=entry["due_date"], subject_id=entry_subject,
                subject_kind=entry.get("subject_kind"),
                capture_ids={str(entry["capture_id"])}
                if entry.get("capture_id") else None,
                exclude_id=entry_commitment):
            continue
        if any(_entries_identity_twin(entry, kept) for kept in deduped):
            continue
        deduped.append(entry)
    entries = deduped
    # CZ2: suggested commitments are provisional obligations in
    # their own right, not only via an ask card (see
    # _suggested_commitment_entries). Deduped against card entries.
    entries = entries + await _suggested_commitment_entries(
        session, owner_user_id, today=today, window_days=window_days,
        existing=entries,
    )
    rank = {"overdue": 0, "due_today": 1, "due_tomorrow": 2,
            "due_within_48h": 3, "due_within_lead_window": 4}
    entries.sort(key=lambda e: (
        rank[e["bucket"]], e["due_date"], e["title"].casefold(),
        e["review_item_id"]))
    patterns = await load_suppression_patterns(session, owner_user_id)
    return [
        entry for entry in entries
        if not matches_suppression(entry["title"], patterns)
        # Y walls: the digest is a push (broadcast-ish); a sealed or
        # unknown-attribution partition is never named in it, even to
        # the owner who operates it -- mirroring voice ask. Open
        # partitions the owner operates may digest.
        and entry.get("subject_open", True)
        # AD lemons: an ancient provisional (>7d overdue) was named
        # daily through its actionable window; after that it decays
        # to counted-not-named in the brief and stops digesting,
        # instead of asserting a possibly-ended facet forever.
        and entry.get("days_until_due", 0) >= -7
    ]


async def _proactive_created_on(
    session: AsyncSession, owner_user_id: uuid.UUID, *, day_start_utc: datetime,
    day_end_utc: datetime | None = None,
) -> int:
    from sqlalchemy import func

    from app.models.ownership import AgentAuditEvent

    count = await session.scalar(
        select(func.count()).select_from(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == owner_user_id,
            AgentAuditEvent.action == "proactive_created",
            AgentAuditEvent.created_at >= day_start_utc,
            AgentAuditEvent.created_at < (day_end_utc or day_start_utc + timedelta(days=1)),
        )
    )
    return int(count or 0)



def escalation_payload(entries: list[dict[str, Any]], *, now: datetime) -> dict[str, Any]:
    """Digest payload with P1 why-now citations (§5), one per item + bundle."""
    items = []
    for entry in entries:
        expires = min(now + timedelta(hours=48), now + ESCALATION_WINDOW)
        items.append({
            "review_item_id": entry["review_item_id"],
            "capture_id": entry["capture_id"],
            "title": entry["title"],
            "due_date": entry["due_date"],
            "bucket": entry["bucket"],
            "priority": "P1",
            "topic_key": f"review_item:{entry['review_item_id']}",
            "label": None,
            "provisional": True,
            "why_now": {
                "trigger": "unaccepted_due",
                "source_refs": [{"type": "review_item", "id": entry["review_item_id"]}],
                "observed_at": now.replace(tzinfo=UTC).isoformat(),
                "deadline": entry["due_date"],
                "gate": {"tier": "T2", "priority": "P1",
                         "consequential": True, "verified": False},
                "spoken": "possible deadline, not yet confirmed",
                "expires_at": expires.replace(tzinfo=UTC).isoformat(),
            },
            "expires_at": expires.replace(tzinfo=UTC).isoformat(),
            "s1_metadata": entry.get("s1_metadata") or {},
        })
    _tiers = [(e.get("s1_metadata") or {}).get("tier") for e in entries]
    _best_tier = next(
        (t for t in ("A", "B", "C", "none") if t in _tiers), None)
    return {
        "items": items,
        "push_metadata": {
            "tier": _best_tier, "push_kind": "digest",
            "explicit": False,
            "consequential": any(e.get("consequential") for e in entries),
            "member_ids": [e["review_item_id"] for e in entries],
        },
        "priority": "P1",
        "label": None,
        "why_now": {
            "trigger": "unaccepted_due",
            "source_refs": [
                {"type": "review_item", "id": e["review_item_id"]} for e in entries
            ],
            "observed_at": now.replace(tzinfo=UTC).isoformat(),
            "deadline": entries[0]["due_date"] if entries else None,
            "gate": {"tier": "T2", "priority": "P1",
                     "consequential": True, "verified": False},
            "spoken": "possible deadlines are due within 48 hours, not yet confirmed",
            "expires_at": (now + timedelta(hours=48)).replace(tzinfo=UTC).isoformat(),
        },
        "expires_at": (now + timedelta(hours=48)).replace(tzinfo=UTC).isoformat(),
    }



def _clamp_provisional_fire(
    fire: datetime, *, zone: ZoneInfo, quiet_hours: dict,
) -> datetime:
    """Quiet-hours + hard night guard for any provisional push.

    Before 08:00 or from 21:00 owner-local defers to 08:00 -- an
    unconfirmed item never earns a night push, whichever rung fires
    it. (BY c7: the lead had this guard, the digest did not; a sweep
    at 23:55 local scheduled the digest for that moment and the
    ignorer student got the run's only night push.)
    """
    from app.services.notifications import _after_quiet_hours

    fire = _after_quiet_hours(
        fire, timezone_name=str(zone), quiet_hours=quiet_hours or {})
    local_fire = fire.replace(tzinfo=UTC).astimezone(zone)
    if local_fire.hour < 8 or local_fire.hour >= 21:
        target = local_fire.date()
        if local_fire.hour >= 21:
            target += timedelta(days=1)
        fire = datetime.combine(target, time(8, 0), tzinfo=zone) \
            .astimezone(UTC).replace(tzinfo=None)
        fire = _after_quiet_hours(
            fire, timezone_name=str(zone), quiet_hours=quiet_hours or {})
    return fire


def _lead_fire_time(
    due: date, offset_days: int, *, zone: ZoneInfo, quiet_hours: dict,
    now: datetime,
) -> datetime | None:
    """09:00 owner-local ``offset_days`` before due, as naive UTC.

    Quiet hours push it later; a hard night guard (before 08:00 or
    from 21:00 local) defers to 08:00 -- an unconfirmed item never
    earns a night push. Returns None when that moment is already past
    (the caller tries an earlier rung).
    """
    local = datetime.combine(
        due - timedelta(days=offset_days), time(9, 0), tzinfo=zone)
    fire = _clamp_provisional_fire(
        local.astimezone(UTC).replace(tzinfo=None),
        zone=zone, quiet_hours=quiet_hours)
    return fire if fire > now else None


async def _provisional_push_days(
    session: AsyncSession, owner_user_id: uuid.UUID, *, zone: ZoneInfo,
) -> dict[date, int]:
    """Pushes already allocated per owner-local firing day (CA).

    One budget: ratified lead+main, provisional leads, digests and
    proactive pushes all count on the day they fire, so the AT
    ladder cannot double-spend a slot a commitment reminder already
    holds (and vice versa in plan_owner_pushes). Cancelled/
    dismissed pushes free their slot -- a typical user who triages
    returns budget to the pool instead of the ignorer's items
    starving behind ghosts.
    """
    from app.services.stakes_gate import existing_push_allocations

    days: dict[date, int] = {}
    for push in await existing_push_allocations(
            session, owner_user_id, zone=zone):
        days[push.day] = days.get(push.day, 0) + 1
    return days


async def schedule_provisional_leads(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Schedule/cancel named unconfirmed lead alerts (AT ladder rung 1).

    Candidates: provisional-safe (the DK naming predicate, same as
    brief/digest), consequential as proposed (the alert is hedged,
    not asserted, and budget/dismissal bound false-lead cost), due within
    LEAD_WINDOW_DAYS and not more than a day overdue (decay: older
    items keep only the digest/brief rungs). One lead per item ever:
    a dismissed/delivered lead is never resurrected, a decided item's
    pending lead is cancelled, and allocation respects the owner's
    proactive cap on the firing day (daily + rolling weekly), shared
    with the digest. No ask is charged and nothing is ratified.
    The caller commits.
    """
    from app.models.planning import PlanningProfile
    from app.services.attention import (
        AttentionLevel,
        get_attention_settings,
        weekly_cap_for,
    )
    from app.services.audit import record_audit

    moment = now or _utcnow()
    entries = await pending_escalations(
        session, owner_user_id, now=moment, window_days=LEAD_WINDOW_DAYS)
    # Entries already passed hedged_nameable in pending_escalations;
    # lead adds only consequential + decay. Unknown/0.69 readings
    # lead hedged exactly like 0.70 -- caps/quiet bound the cost.
    # Displacement (below) is stronger and keeps its stamp bar.
    candidates = [
        entry for entry in entries
        if entry.get("consequential")
        and entry.get("days_until_due", 0) >= -1
        # DL tier-0 wall: a named lead is a lock-screen broadcast;
        # sensitive entries never name there (count-only digest).
        and entry.get("broadcast_safe", True)
    ]
    # CA anti-starvation: stamp each candidate's S1 metadata and
    # allocate in stakes order, so a first-come low-tier lead cannot
    # take the firing-day slot a later tier-A S1 needed (AT residual).
    from app.services.amendments import stamp_review_item_s1_metadata

    for entry in candidates:
        try:
            item = await session.get(
                ReviewItem, uuid.UUID(entry["review_item_id"]))
        except (ValueError, TypeError):
            item = None
        if item is not None and item.user_id == owner_user_id:
            entry["s1_metadata"] = await stamp_review_item_s1_metadata(
                session, item, now=moment)
    _tier_rank = {"A": 0, None: 1, "B": 2, "C": 3, "none": 4}
    candidates.sort(key=lambda e: (
        _tier_rank.get((e.get("s1_metadata") or {}).get("tier"), 1),
        e["due_date"], -(e.get("confidence") or 0),
        e["title"].casefold(), e["review_item_id"],
    ))
    candidate_keys = {
        f"provisional-lead:{e['review_item_id']}:{e['due_date']}"
        for e in candidates
    }
    existing = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_user_id,
        Notification.kind == LEAD_KIND,
    ))).scalars())
    # Reconcile: a lead whose item left the candidate set (decided,
    # suppressed, sealed, date moved, decayed) must not fire.
    for row in existing:
        if row.status == "pending" and row.idempotency_key not in candidate_keys:
            row.status = "cancelled"
            session.add(row)
    await session.flush()

    settings = await get_attention_settings(session, owner_user_id)
    if (settings.level == AttentionLevel.OFF.value
            or settings.proactive_daily_cap <= 0):
        return []
    zone = await owner_timezone(session, owner_user_id)
    profile = await session.scalar(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == owner_user_id))
    quiet_hours = profile.quiet_hours if profile else {}
    allocated = await _provisional_push_days(session, owner_user_id, zone=zone)
    daily_cap = settings.proactive_daily_cap
    weekly_cap = weekly_cap_for(daily_cap)
    by_key = {row.idempotency_key: row for row in existing}
    scheduled: list[dict[str, Any]] = []

    def _weekly_full(day: date) -> bool:
        for start_offset in range(7):
            start = day - timedelta(days=start_offset)
            week = sum(
                allocated.get(start + timedelta(days=back), 0)
                for back in range(7))
            if week >= weekly_cap:
                return True
        return False

    def _budget_ok(
        day: date, *, waive_weekly: bool = False,
        displaced_day: date | None = None,
    ) -> bool:
        # FS: daily cap strict, except the one-for-one displaced
        # slot (victim already cancelled + decremented, so firing
        # that day nets the day's interruptions unchanged even
        # when ratified mains already fill it past the cap).
        if allocated.get(day, 0) >= daily_cap and day != displaced_day:
            return False
        if waive_weekly:
            return True
        return not _weekly_full(day)

    for entry in candidates:
        key = f"provisional-lead:{entry['review_item_id']}:{entry['due_date']}"
        keeper = by_key.get(key)
        # A lead cancelled only by tier-A displacement may re-take a
        # slot that later frees; pending keeper holds its slot and
        # dismissed/delivered is a verdict -- never resurrect those.
        displaced_keeper = keeper if (
            keeper is not None and keeper.status == "cancelled"
            and (keeper.payload or {}).get("push_displaced")) else None
        if keeper is not None and displaced_keeper is None:
            continue
        due = date.fromisoformat(entry["due_date"])
        _waive_weekly = _weekly_waiver_entry(entry)
        _displaced_victim_id: str | None = None

        def _find_fire(due=due, waive_weekly=_waive_weekly,
                       displaced_day=None):
            for offset in _LEAD_OFFSETS:
                candidate_fire = _lead_fire_time(
                    due, offset, zone=zone, quiet_hours=quiet_hours,
                    now=moment)
                if candidate_fire is None:
                    continue
                fire_day = candidate_fire.replace(tzinfo=UTC) \
                    .astimezone(zone).date()
                if _budget_ok(
                        fire_day, waive_weekly=waive_weekly,
                        displaced_day=displaced_day):
                    return candidate_fire
            # FL (c33 shared p2): a provisional obligation that
            # surfaces inside the lead window after the last rung
            # (card Jan 13 17:30 Toronto, due Jan 16, due-3d 09:00
            # already past) got no lead at all -- brief named it,
            # push S1 5/6. Catch-up rung: next quiet/night-clamped
            # moment, same one budget, never after due+1 (the
            # candidate decay bound). Only when the latest rung is
            # past -- a budget-blocked future rung stays blocked,
            # catch-up must not jump the allocation queue.
            # Silence ratifies nothing.
            if _lead_fire_time(
                    due, min(_LEAD_OFFSETS), zone=zone,
                    quiet_hours=quiet_hours, now=moment) is not None:
                return None
            catchup = _clamp_provisional_fire(
                moment + timedelta(minutes=15),
                zone=zone, quiet_hours=quiet_hours)
            fire_day = catchup.replace(tzinfo=UTC) \
                .astimezone(zone).date()
            # Inside 48h the digest rung owns naming (AT/DE
            # contract: late surfacing compresses to digest, no
            # lead); catch-up is only for the gap between the
            # last lead rung and the digest window. The digest
            # window includes due-2 itself (window_days=2), so
            # the bound is strict: a due-2 catch-up would eat
            # the day's one budget and starve the digest that
            # names every escalating item (integration-34,
            # escalation_guard digest regression in FL).
            if catchup > moment and fire_day < due - timedelta(days=2) \
                    and _budget_ok(
                        fire_day, waive_weekly=waive_weekly,
                        displaced_day=displaced_day):
                return catchup
            return None

        fire = _find_fire()
        if fire is None and _displacement_entry(entry):
            # FS density allocation: daily-full on every rung day
            # (ratified lead+main already there) -- displace one
            # pending lower-warranted lead on a rung/catch-up day
            # one-for-one instead of adding an interruption or
            # starving. Roll back if it frees no usable slot.
            _possible_days = set()
            for offset in _LEAD_OFFSETS:
                _candidate = _lead_fire_time(
                    due, offset, zone=zone, quiet_hours=quiet_hours,
                    now=moment)
                if _candidate is not None:
                    _possible_days.add(
                        _candidate.replace(tzinfo=UTC)
                        .astimezone(zone).date())
            if _lead_fire_time(
                    due, min(_LEAD_OFFSETS), zone=zone,
                    quiet_hours=quiet_hours, now=moment) is None:
                _catchup = _clamp_provisional_fire(
                    moment + timedelta(minutes=15),
                    zone=zone, quiet_hours=quiet_hours)
                _catchup_day = _catchup.replace(tzinfo=UTC) \
                    .astimezone(zone).date()
                if _catchup > moment and \
                        _catchup_day < due - timedelta(days=2):
                    _possible_days.add(_catchup_day)
            _victim = await _displace_lower_warranted_lead(
                session, owner_user_id, zone=zone,
                days=_possible_days,
                displaced_by=entry["review_item_id"])
            if _victim is not None:
                _victim_day = _victim.scheduled_for.replace(
                    tzinfo=UTC).astimezone(zone).date()
                allocated[_victim_day] = \
                    allocated.get(_victim_day, 1) - 1
                if allocated[_victim_day] <= 0:
                    allocated.pop(_victim_day, None)
                fire = _find_fire(displaced_day=_victim_day)
                if fire is None:
                    await _restore_displaced_lead(session, _victim)
                    allocated[_victim_day] = \
                        allocated.get(_victim_day, 0) + 1
                else:
                    _displaced_victim_id = str(_victim.id)
        _meta = entry.get("s1_metadata") or {}
        if fire is None and _meta.get("tier") == "A" \
                and _meta.get("consequential") \
                and (_meta.get("confidence") or 0) >= 0.70:
            # CA: a proven tier-A S1 displaces a pending lower-tier
            # provisional lead instead of starving behind first-come
            # allocation or busting the one budget. Delivered leads
            # and ratified/digest pushes are never displaced here.
            offset_days = {
                (due - timedelta(days=offset)) for offset in _LEAD_OFFSETS}
            victims = []
            for row in list((await session.execute(select(Notification).where(
                Notification.owner_user_id == owner_user_id,
                Notification.kind == LEAD_KIND,
                Notification.status == "pending",
            ))).scalars()):
                if row.idempotency_key == key:
                    continue
                meta = (row.payload or {}).get("push_metadata") or {}
                if meta.get("tier") == "A" or meta.get("explicit"):
                    continue
                if row.scheduled_for is None:
                    continue
                row_day = row.scheduled_for.replace(tzinfo=UTC) \
                    .astimezone(zone).date()
                if row_day in offset_days or any(
                        abs((row_day - day).days) < 7
                        for day in offset_days):
                    victims.append((row, row_day))
            victims.sort(key=lambda pair: (
                0 if pair[1] in offset_days else 1, pair[1]))
            for victim, victim_day in victims[:3]:
                victim.status = "cancelled"
                victim.payload = {**(victim.payload or {}),
                                  "push_displaced": {
                                      "displaced_by":
                                          entry["review_item_id"],
                                      "reason": "tier_a_displacement"}}
                session.add(victim)
                await session.flush()
                allocated[victim_day] = allocated.get(victim_day, 1) - 1
                if allocated[victim_day] <= 0:
                    allocated.pop(victim_day, None)
                fire = _find_fire()
                if fire is not None:
                    break
                # Displacement did not free a usable slot: restore
                # status and payload (a restored lead must not keep
                # a push_displaced marker a later cancel could
                # mistake for a displacement verdict).
                victim.status = "pending"
                _restored = dict(victim.payload or {})
                _restored.pop("push_displaced", None)
                victim.payload = _restored
                session.add(victim)
                await session.flush()
                allocated[victim_day] = allocated.get(victim_day, 0) + 1
        if fire is None:
            continue
        expires = datetime.combine(
            due + timedelta(days=1), time(23, 59), tzinfo=zone) \
            .astimezone(UTC).replace(tzinfo=None)
        # FS honest accounting: a weekly waiver / one-for-one
        # displacement that allocated this lead is stamped, never
        # silent cap-busting.
        _fire_day = fire.replace(tzinfo=UTC).astimezone(zone).date()
        _allocation: dict[str, Any] = {}
        if _waive_weekly and _weekly_full(_fire_day):
            _allocation["budget_waiver"] = \
                "weekly_consequential_provisional"
        if _displaced_victim_id:
            _allocation["displaced_notification_id"] = \
                _displaced_victim_id
        notice = displaced_keeper or Notification(
            owner_user_id=owner_user_id,
            kind=LEAD_KIND,
            idempotency_key=key,
            throttle_key=f"provisional-lead:{entry['review_item_id']}",
            channel="local",
            title=(
                f"Unconfirmed deadline: {entry['title']} "
                f"due {entry['due_date']}"
            ),
            body=(
                "Not confirmed: this was spotted in your sources and "
                "you have not accepted it, so it is not tracked yet. "
                "Silence will not confirm it. Confirm it to track it, "
                "or dismiss it and these alerts stop."
            ),
            scheduled_for=fire,
            deep_link="lifelog://inbox",
            payload={
                "items": [{
                    "review_item_id": entry["review_item_id"],
                    "capture_id": entry["capture_id"],
                    "title": entry["title"],
                    "due_date": entry["due_date"],
                    "bucket": entry["bucket"],
                    "priority": "P1",
                    "topic_key": f"review_item:{entry['review_item_id']}",
                    "label": None,
                    "provisional": True,
                    "why_now": {
                        "trigger": "unaccepted_lead",
                        "source_refs": [{
                            "type": "review_item",
                            "id": entry["review_item_id"],
                        }],
                        "observed_at": moment.replace(tzinfo=UTC).isoformat(),
                        "deadline": entry["due_date"],
                        "gate": {"tier": "T2", "priority": "P1",
                                 "consequential": True, "verified": False},
                        "spoken": (
                            "possible deadline in a few days, "
                            "not yet confirmed"),
                        "expires_at": expires.replace(tzinfo=UTC).isoformat(),
                    },
                    "expires_at": expires.replace(tzinfo=UTC).isoformat(),
                    "s1_metadata": entry.get("s1_metadata") or {},
                }],
                "priority": "P1",
                "label": None,
                "provisional": True,
                "push_metadata": {
                    **(entry.get("s1_metadata") or {}),
                    "candidate_id": entry["review_item_id"],
                    "push_kind": "lead", "explicit": False,
                    **_allocation,
                },
                "expires_at": expires.replace(tzinfo=UTC).isoformat(),
            },
        )
        if displaced_keeper is not None:
            notice.status = "pending"
            notice.delivered_at = None
            notice.scheduled_for = fire
            notice.title = (
                f"Unconfirmed deadline: {entry['title']} "
                f"due {entry['due_date']}")
            notice.body = (
                "Not confirmed: this was spotted in your sources and "
                "you have not accepted it, so it is not tracked yet. "
                "Silence will not confirm it. Confirm it to track it, "
                "or dismiss it and these alerts stop.")
            notice.payload = {
                **(notice.payload or {}),
                "push_metadata": {
                    **(entry.get("s1_metadata") or {}),
                    "candidate_id": entry["review_item_id"],
                    "push_kind": "lead", "explicit": False,
                    **_allocation,
                },
            }
            notice.payload.pop("push_displaced", None)
        session.add(notice)
        await session.flush()
        fire_day = fire.replace(tzinfo=UTC).astimezone(zone).date()
        allocated[fire_day] = allocated.get(fire_day, 0) + 1
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="provisional_lead_scheduled",
            target_type="notification", target_id=notice.id,
            detail={"kind": LEAD_KIND, "priority": "P1",
                    "trigger": "unaccepted_lead",
                    "cap": daily_cap,
                    "fire_day": fire_day.isoformat(),
                    **_allocation},
        )
        scheduled.append({
            "review_item_id": entry["review_item_id"],
            "title": entry["title"],
            "due_date": entry["due_date"],
            "scheduled_for": fire.isoformat(),
            "notification_id": str(notice.id),
            **_allocation,
        })
    return scheduled



def _digest_title(entries: list[dict[str, Any]]) -> str:
    """Name every due-soon member: a lock screen that names nobody
    protects nobody (AT), and naming only the top grouped member
    left the rest counted-not-named on the push surface (GG --
    grouped-member promotion). Hedge stays in the title itself;
    beyond three named members the remainder counts, never silent.
    Broadcast entries only -- sensitive members never enter here."""
    if not entries:
        return "Possible deadlines coming up (not confirmed)"
    named = entries[:3]
    extra = (f" (+{len(entries) - len(named)} more possible)"
             if len(entries) > len(named) else "")
    lines = "; ".join(
        f"{entry['title']} due {entry['due_date']}" for entry in named)
    return f"Possible deadline (not confirmed): {lines}{extra}"


# DF (smoke c22): held count push lead timing. The signal opens at
# due-3d ("due soon"); the standalone's nominal slot is 09:00
# owner-local, quiet/night clamped like every provisional rung.
HELD_LEAD_HORIZON_DAYS = 3
HELD_LEAD_FIRE_TIME = time(9, 0)
# An attribution decision/deferral this recent means the owner is
# already deciding piles (c22 typical p1): suppress the lead rung
# only -- the urgent rung (due tomorrow or sooner) still protects.
HELD_RECENTLY_DECIDING_WINDOW = timedelta(hours=48)


async def attribution_decided_recently(
    session: AsyncSession, owner_user_id: uuid.UUID, *, now: datetime,
) -> bool:
    """Owner decided/deferred an attribution pile within 48h."""
    row = (await session.execute(select(ReviewItem).where(
        ReviewItem.user_id == owner_user_id,
        ReviewItem.kind == "attribution_correction",
        ReviewItem.status.in_(  # type: ignore[attr-defined]
            ["accepted", "rejected", "dismissed"]),
        ReviewItem.decided_at.is_not(None),  # type: ignore[attr-defined]
        ReviewItem.decided_at >= now - HELD_RECENTLY_DECIDING_WINDOW,
        ReviewItem.decided_at <= now,
    ))).scalars().first()
    return row is not None


def _held_standalone_fire(
    moment: datetime, *, zone: ZoneInfo, quiet_hours: dict,
    earliest_due: date,
) -> datetime:
    """09:00 owner-local lead slot for a standalone held count push.

    Lead window (due in 2-3d): an early-morning sweep defers to
    today's 09:00; an afternoon/evening sweep on due-3d defers to
    the due-48h 09:00 slot instead of buzzing that evening and
    again next morning. First sighting at/inside due-48h (or
    urgent: due tomorrow/today/overdue) fires at once -- waiting
    for the next 09:00 would miss the warning deadline. A night
    sweep keeps the hard guard's 08:00 clamp (DE), never a later
    09:00. Quiet hours clamp every case.
    """
    local_now = moment.replace(tzinfo=UTC).astimezone(zone)
    local_today = local_now.date()
    target: datetime | None = None
    if time(8, 0) <= local_now.time() < HELD_LEAD_FIRE_TIME:
        target = datetime.combine(
            local_today, HELD_LEAD_FIRE_TIME, tzinfo=zone)
    elif (earliest_due - local_today).days >= 3 \
            and local_now.hour < 21:
        # Due-3 afternoon: tomorrow 09:00 is the due-48h slot.
        target = datetime.combine(
            local_today + timedelta(days=1), HELD_LEAD_FIRE_TIME,
            tzinfo=zone)
    fire = target.astimezone(UTC).replace(tzinfo=None) \
        if target is not None else moment
    return _clamp_provisional_fire(
        fire, zone=zone, quiet_hours=quiet_hours)


def digest_has_named_s1(entries: list[dict[str, Any]]) -> bool:
    """True when a digest names a proven tier-A S1 member (DP).

    Tier, not volume: such a digest is exempt from the weekly
    ceiling but the daily ~1/day cap still binds it.
    """
    return any(
        (e.get("s1_metadata") or {}).get("tier") == "A" for e in entries)


def _entry_tier(entry: dict[str, Any]) -> str | None:
    tier = (entry.get("s1_metadata") or {}).get("tier")
    return tier if tier in {"A", "B", "C", "none"} else None


def _weekly_waiver_entry(entry: dict[str, Any]) -> bool:
    """FS: named consequential provisional waives the weekly ceiling.

    FN density trace: the overtime S1-class card (consequential as
    proposed, tier unknown in the cold lane) starved on the rolling
    weekly ceiling on a day with zero allocations, then on the
    daily cap every digest day. DP already waived weekly for a
    named tier-A digest; the daily ~1/day cap is the interruption
    budget, and a consequential due-soon provisional that would
    name hedged on a silent day must not wait for the week to
    clear. Tier C/none (model judged low / not an obligation) and
    sensitive count-only entries earn no waiver -- privacy never
    weakens, and lower-warranted work keeps the ceiling.
    """
    if not entry.get("broadcast_safe", True):
        return False
    tier = _entry_tier(entry)
    return tier == "A" or (
        bool(entry.get("consequential")) and tier in {"B", None})


def _displacement_entry(entry: dict[str, Any]) -> bool:
    """FS: may displace one pending lower-warranted lead (below)."""
    return bool(
        entry.get("broadcast_safe", True)
        and entry.get("consequential")
        and _entry_tier(entry) in {"A", "B", None})


async def _push_is_explicit(session: AsyncSession, row: Notification) -> bool:
    payload = row.payload or {}
    if (payload.get("push_metadata") or {}).get("explicit"):
        return True
    if row.commitment_id is not None:
        from app.models.files import Commitment

        commitment = await session.get(Commitment, row.commitment_id)
        data = (commitment.data or {}) if commitment else {}
        return bool(
            data.get("explicit_reminder_requested")
            or data.get("reminder_at"))
    return False


async def _displace_lower_warranted_lead(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    zone: ZoneInfo,
    days: set[date],
    displaced_by: str,
) -> Notification | None:
    """Cancel one pending lower-warranted lead firing on ``days``.

    FS one-for-one allocation under density: a named consequential
    provisional may take the slot of a pending lead that is
    proven lower-warranted (stamped tier C/none) instead of
    adding an interruption on a day ratified mains already fill
    past the proactive cap. Net interruptions that day are
    unchanged -- honest accounting, not a cap bust.
    FX (c35 cold timely 4/6): unstamped is not proven-low. Cold
    ratified leads carry tier null / consequential false (no
    model stamp in the never-ratified lane); treating that as
    lower-warranted displaced the S1 timely rung itself
    (daycare-1/overtime-1 leads Jan 7/8, due-day only after).
    Never displaced: delivered/dismissed pushes, explicit owner
    reminders, mains/due alerts (the due-day floor stays), and
    any lead not stamped tier C/none.
    A displaced ratified lead keeps its main + brief; a displaced
    provisional lead keeps digest/brief and may re-take a freed
    slot. The marker + audit row are the accounting record.
    """
    from app.services.audit import record_audit

    tier_rank = {"A": 0, None: 1, "B": 2, "C": 3, "none": 4}
    victims: list[tuple[tuple, Notification, date]] = []
    for row in list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_user_id,
        Notification.kind.in_(["commitment_lead", LEAD_KIND]),
        Notification.status == "pending",
    ))).scalars()):
        if row.scheduled_for is None:
            continue
        day = row.scheduled_for.replace(tzinfo=UTC) \
            .astimezone(zone).date()
        if day not in days:
            continue
        payload = row.payload or {}
        metadata = payload.get("push_metadata") or {}
        if metadata.get("candidate_id") == displaced_by:
            continue
        items = payload.get("items") or []
        if items and isinstance(items[0], dict) and \
                items[0].get("review_item_id") == displaced_by:
            continue
        tier = metadata.get("tier")
        tier = tier if tier in tier_rank else None
        consequential = bool(metadata.get("consequential"))
        if tier not in {"C", "none"}:
            continue
        if await _push_is_explicit(session, row):
            continue
        victims.append((
            (-tier_rank[tier], 0 if not consequential else 1,
             day, row.scheduled_for, str(row.id)),
            row, day))
    if not victims:
        return None
    victims.sort(key=lambda pair: pair[0])
    _rank, victim, victim_day = victims[0]
    victim.status = "cancelled"
    victim.payload = {**(victim.payload or {}), "push_displaced": {
        "displaced_by": displaced_by,
        "reason": "consequential_provisional_displacement",
        "fire_day": victim_day.isoformat(),
    }}
    session.add(victim)
    await session.flush()
    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="proactive",
        action="proactive_suppressed",
        target_type="notification", target_id=victim.id,
        detail={"kind": victim.kind,
                "reason": "consequential_provisional_displacement",
                "displaced_by": displaced_by,
                "fire_day": victim_day.isoformat()},
    )
    return victim


async def _restore_displaced_lead(
    session: AsyncSession, victim: Notification,
) -> None:
    """Undo a displacement that freed no usable slot."""
    victim.status = "pending"
    payload = dict(victim.payload or {})
    payload.pop("push_displaced", None)
    victim.payload = payload
    session.add(victim)
    await session.flush()


# FS union count allocation: a sensitive count-only line may ride
# an already-allocated pending push firing today (coalesced, no
# new interruption) when the digest slot itself is cap-blocked.
# Count-only exactly as the digest title: no title, no category.
_SENSITIVE_APPEND_KINDS = (
    "commitment_lead", "commitment_due", "reminder",
    "schoolwork_due", LEAD_KIND, "memory_digest",
    "attention_consequence",
)


def _strip_sensitive_append(row: Notification) -> bool:
    payload = dict(row.payload or {})
    marker = payload.pop("sensitive_count_append", None)
    if not marker:
        return False
    line = str(marker.get("line") or "")
    body = row.body or ""
    if line and f"; {line}" in body:
        body = body.replace(f"; {line}", "", 1)
    elif line and line in body:
        body = body.replace(line, "", 1).strip(" ;")
    row.body = body or None
    row.payload = payload
    return True


async def _reconcile_sensitive_count_append(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    zone: ZoneInfo,
    today: date,
    line: str | None,
    count: int = 0,
    review_item_ids: list[str] | None = None,
    allow_new: bool = False,
) -> str | None:
    """Allocate/update/strip the coalesced sensitive count line.

    One marker on one pending push at most: re-sweeps update the
    count in place (never duplicate the line), a digest that
    carries the count itself strips the append (no double push
    of the same count), and a decided pile strips it before the
    host push fires stale. Returns the host notification id when
    the count is allocated on a pending push firing today.
    """
    from app.services.audit import record_audit

    rows = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_user_id,
        Notification.kind.in_(list(_SENSITIVE_APPEND_KINDS)),
        Notification.status == "pending",
    ).order_by(
        col(Notification.scheduled_for), col(Notification.id),
    ))).scalars())

    def _day(row: Notification) -> date | None:
        moment = row.scheduled_for or row.created_at
        return moment.replace(tzinfo=UTC).astimezone(zone).date() \
            if moment else None

    marked = [r for r in rows
              if (r.payload or {}).get("sensitive_count_append")]
    host: Notification | None = None
    if line and allow_new:
        host = next((r for r in marked if _day(r) == today), None)
        if host is None:
            for row in rows:
                if _day(row) != today:
                    continue
                if await _push_is_explicit(session, row):
                    continue
                host = row
                break
    changed = False
    for row in marked:
        if row is host:
            continue
        if _strip_sensitive_append(row):
            session.add(row)
            changed = True
    if host is None:
        if changed:
            await session.flush()
        return None
    marker = (host.payload or {}).get("sensitive_count_append") or {}
    if marker.get("line") != line:
        _strip_sensitive_append(host)
        host.body = f"{host.body}; {line}" if host.body else line
        host.payload = {**(host.payload or {}),
                        "sensitive_count_append": {
                            "count": count, "line": line,
                            "review_item_ids": review_item_ids or [],
                        }}
        session.add(host)
        await session.flush()
        await record_audit(
            session, owner_user_id=owner_user_id,
            actor_type="proactive", action="proactive_appended",
            target_type="notification", target_id=host.id,
            detail={"kind": "sensitive_count_append",
                    "count": count, "priority": "P1",
                    "trigger": "sensitive_due_count"},
        )
    elif changed:
        await session.flush()
    return str(host.id)


def _strip_digest_coalesce(row: Notification) -> bool:
    payload = dict(row.payload or {})
    marker = payload.pop("digest_coalesce", None)
    if not marker:
        return False
    line = str(marker.get("line") or "")
    title = row.title or ""
    if line and f"; {line}" in title:
        title = title.replace(f"; {line}", "", 1)
    elif line and line in title:
        title = title.replace(line, "", 1).strip(" ;")
    row.title = title
    row.payload = payload
    return True


async def _reconcile_digest_coalesce(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    zone: ZoneInfo,
    today: date,
    line: str | None,
    review_item_ids: list[str] | None = None,
    allow_new: bool = False,
    earliest_due: date | None = None,
) -> str | None:
    """FX: named digest rides an allocated push under density.

    A consequential broadcast digest that is daily-full with no
    proven-low (tier C/none) victim coalesces onto an
    already-allocated pending push firing today: the hedged
    named line appends to the host title, so one interruption
    names both deadlines and no timely lead is displaced or
    starved (c35 cold timely 4/6). Broadcast-safe entries only --
    sensitive entries stay count-only via the FS append and
    never enter this line. One marker on one host at most;
    re-sweeps update in place, a minted digest / decided pile /
    cap-0 strips it before the host fires stale.
    """
    from app.services.audit import record_audit

    rows = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_user_id,
        Notification.kind.in_(list(_SENSITIVE_APPEND_KINDS)),
        Notification.status == "pending",
    ).order_by(
        col(Notification.scheduled_for), col(Notification.id),
    ))).scalars())

    def _day(row: Notification) -> date | None:
        moment = row.scheduled_for or row.created_at
        return moment.replace(tzinfo=UTC).astimezone(zone).date() \
            if moment else None

    marked = [r for r in rows
              if (r.payload or {}).get("digest_coalesce")]
    host: Notification | None = None
    if line and allow_new:
        # GG cold timely displacement: sweeps often run after
        # today's allocated pushes have fired, so no pending host
        # firing today exists and the coalesce landed days late
        # (c38 overtime-2: Jan 14 window, named Jan 17, timely
        # 5/6). When the earliest member is due after today, a
        # pending host firing tomorrow is still a timely rung
        # (due-1/due-2) and already allocated -- no new
        # interruption, budget unchanged. Due today/overdue never
        # rides tomorrow: that would name it late by design.
        host_days = [today]
        if earliest_due is not None and earliest_due > today:
            host_days.append(today + timedelta(days=1))
        host = next(
            (r for r in marked if _day(r) in host_days), None)
        if host is None:
            for host_day in host_days:
                for row in rows:
                    if _day(row) != host_day:
                        continue
                    if await _push_is_explicit(session, row):
                        continue
                    host = row
                    break
                if host is not None:
                    break
    changed = False
    for row in marked:
        if row is host:
            continue
        if _strip_digest_coalesce(row):
            session.add(row)
            changed = True
    if host is None:
        if changed:
            await session.flush()
        return None
    marker = (host.payload or {}).get("digest_coalesce") or {}
    if marker.get("line") != line:
        _strip_digest_coalesce(host)
        host.title = f"{host.title}; {line}" if host.title else line
        host.payload = {**(host.payload or {}),
                        "digest_coalesce": {
                            "line": line,
                            "review_item_ids": review_item_ids or [],
                        }}
        session.add(host)
        await session.flush()
        await record_audit(
            session, owner_user_id=owner_user_id,
            actor_type="proactive", action="proactive_appended",
            target_type="notification", target_id=host.id,
            detail={"kind": "digest_coalesce",
                    "review_item_ids": review_item_ids or [],
                    "priority": "P1",
                    "trigger": "consequential_digest_density"},
        )
    elif changed:
        await session.flush()
    return str(host.id)


async def sweep_inbox_escalations(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Raise priority + surface one capped digest for escalating items.

    Idempotent per owner personal day: re-sweeps update today's digest instead
    of creating new proactive actions. The caller commits.
    """
    from app.services.attention import AttentionLevel, get_attention_settings
    from app.services.audit import record_audit

    moment = now or _utcnow()
    # DB: acceptance surfaces ride the same triggers as the ladder
    # (Inbox open, device schedule sync, push scheduler, card
    # creation) so protection never depends on a worker the harness
    # does not run. Ordinary suggested rows get their coalesced
    # digest acceptance card; a deferred attribution re-ask retries
    # its reserved structure slot. Both are ask-charged inside BW
    # caps and ratify nothing.
    from app.services.inbox import ensure_suggested_commitment_cards
    from app.services.shared_device import ensure_attribution_review_cards

    await ensure_attribution_review_cards(
        session, owner_user_id, now=moment)
    await ensure_suggested_commitment_cards(
        session, owner_user_id, now=moment)
    entries = await pending_escalations(session, owner_user_id, now=moment)
    # DL tier-0 split: sensitive entries name only on owner surfaces;
    # the push digest (lock screen / APNs) carries them count-only --
    # no title, no category. Broadcast entries name as before.
    broadcast_entries = [
        e for e in entries if e.get("broadcast_safe", True)]
    sensitive_entries = [
        e for e in entries if not e.get("broadcast_safe", True)]
    sensitive_count_line = (
        f"{len(sensitive_entries)} possible private deadline"
        f"{'s' if len(sensitive_entries) != 1 else ''} "
        f"(not confirmed) -- open LifeLog to see"
        if sensitive_entries else None)
    # DC: count-only held-due hedge rides the same digest -- same
    # proactive caps, quiet/night clamp, and attention-off wall as
    # named provisional entries; never a held title/label.
    # DD (smoke c20): append-only, because 3 standalone count-only
    # pushes cost p1 push precision 1.0 -> 0.727.
    # DE (smoke c21 ignorer): append-only starves the never-deciding
    # user -- p4 had no named digest all run, so held S1s pushed
    # nothing (push S1 0/3). A count-only urgent push may now stand
    # alone when attribution is still undecided and no pending
    # digest exists to append to. It takes the day's digest slot
    # (idempotency key below), so it is bounded 1/day and a
    # delivered/dismissed digest is never resurrected or doubled;
    # caps/quiet/night/attention walls are the digest's own.
    # Post-reject still-held piles never stand alone.
    # DF (smoke c22): that rung fired overdue-framed on/after due --
    # the signal window was overdue..tomorrow, the CM scheduler
    # never swept a held-only owner, and the fire time was
    # clamp(sweep moment) with no lead slot. The push signal now
    # opens at due-3d ("due soon"), the standalone takes a 09:00
    # owner-local slot (quiet/night clamped, by due-48h), the plan
    # carries a count-only held candidate so the scheduler sweeps,
    # and an owner already deciding attribution piles is spared
    # the lead rung (urgent rung still fires).
    from app.services.brief_quality import load_suppression_patterns
    from app.services.personal_day import owner_anchor, resolve_personal_day
    from app.services.shared_device import held_due_signal

    _anchor, _anchor_tz = await owner_anchor(session, owner_user_id)
    held_due = await held_due_signal(
        session, owner_user_id,
        today=resolve_personal_day(moment, _anchor_tz, _anchor).label,
        suppression_patterns=await load_suppression_patterns(
            session, owner_user_id),
        horizon_days=HELD_LEAD_HORIZON_DAYS,
        audience="broadcast")  # DH: push/APNs tier, count-only
    result: dict[str, Any] = {
        "escalated": entries, "notification_id": None, "suppressed_reason": None,
        "held_due": held_due,
    }
    # Backstop: reconcile any pending digest to the still-escalating set.
    await prune_escalation_digests(
        session, owner_user_id,
        keep_review_item_ids={entry["review_item_id"] for entry in entries},
    )
    # Ladder rung 1 (AT): named lead alerts for high-stakes items due
    # within the lead window, scheduled even when nothing is inside
    # the 48h digest window yet. Idempotent; budget-shared below.
    result["leads"] = await schedule_provisional_leads(
        session, owner_user_id, now=moment)
    # DF reconcile: a pending standalone held push whose pile has
    # since been decided (or whose lead rung the owner is already
    # deciding their way through) must never deliver stale -- that
    # is the precision cost of scheduling the 09:00 slot ahead.
    held_undecided = bool(
        held_due and held_due.get("undecided_count", 0) > 0)
    # Integration-23: lead suppression keys on the undecided
    # bucket -- a post-reject overdue row must not make an
    # undecided due-soon pile read as urgent.
    held_recently_deciding = bool(
        held_undecided
        and held_due.get("undecided_window", held_due.get("window"))
        == "due_soon"
        and await attribution_decided_recently(
            session, owner_user_id, now=moment))
    if not held_undecided or held_recently_deciding:
        for row in list((await session.execute(select(Notification).where(
            Notification.owner_user_id == owner_user_id,
            Notification.kind == NOTIFICATION_KIND,
            Notification.status == "pending",
        ))).scalars()):
            payload = row.payload or {}
            if not payload.get("standalone_held_due"):
                continue
            if held_recently_deciding and (
                    ((payload.get("held_due") or {}).get(
                        "undecided_window")
                     or (payload.get("held_due") or {}).get("window"))
                    != "due_soon"):
                continue
            row.status = "cancelled"
            row.payload = {**payload, "held_standalone_cancelled": (
                "recently_deciding" if held_recently_deciding
                else "attribution_decided")}
            session.add(row)
        await session.flush()
    if not entries and not held_due:
        # FS: a decided sensitive pile strips its coalesced count
        # line before the host push fires stale.
        await _reconcile_sensitive_count_append(
            session, owner_user_id,
            zone=await owner_timezone(session, owner_user_id),
            today=resolve_personal_day(
                moment, _anchor_tz, _anchor).label,
            line=None)
        await _reconcile_digest_coalesce(
            session, owner_user_id,
            zone=await owner_timezone(session, owner_user_id),
            today=resolve_personal_day(
                moment, _anchor_tz, _anchor).label,
            line=None)
        return result

    # Priority rises in the Inbox itself, whatever the notification policy.
    # CZ2 direct suggested entries carry commitment:<id>, no card
    # row to raise; card entries keep the priority flip.
    item_ids = []
    for entry in entries:
        try:
            item_ids.append(uuid.UUID(entry["review_item_id"]))
        except (ValueError, TypeError):
            continue
    for item in (await session.execute(select(ReviewItem).where(
        col(ReviewItem.id).in_(item_ids),
    ))).scalars():
        if item.priority != "high" or not item.consequential:
            item.priority = "high"
            if not item.consequential:
                item.payload = {
                    **(item.payload or {}),
                    "escalation_consequential": True,
                }
            item.consequential = True
            item.updated_at = moment
            session.add(item)
    await session.flush()

    settings = await get_attention_settings(session, owner_user_id)
    if settings.level == AttentionLevel.OFF.value:
        # FS: attention off strips any coalesced count line; the
        # silence wall is never weakened by an earlier append.
        await _reconcile_sensitive_count_append(
            session, owner_user_id,
            zone=await owner_timezone(session, owner_user_id),
            today=resolve_personal_day(
                moment, _anchor_tz, _anchor).label,
            line=None)
        await _reconcile_digest_coalesce(
            session, owner_user_id,
            zone=await owner_timezone(session, owner_user_id),
            today=resolve_personal_day(
                moment, _anchor_tz, _anchor).label,
            line=None)
        result["suppressed_reason"] = "attention_off"
        return result

    from app.services.personal_day import owner_anchor, resolve_personal_day

    anchor, anchor_tz = await owner_anchor(session, owner_user_id)
    personal = resolve_personal_day(moment, anchor_tz, anchor)
    local_today = personal.label
    day_start_utc, day_end_utc = personal.start_utc, personal.end_utc
    idempotency_key = f"inbox-escalation:{owner_user_id}:{local_today.isoformat()}"
    existing = (await session.execute(select(Notification).where(
        Notification.idempotency_key == idempotency_key,
    ))).scalars().first()

    # DE: held-due appends to today's pending digest when one
    # exists; with none to append to, an undecided pile earns one
    # standalone count-only push in today's digest slot
    # (cap-checked below like any digest). Anything else -- a
    # post-reject still-held pile, or a digest already delivered/
    # dismissed today (1/day bound) -- never pushes standalone.
    # DF: a standalone deferred to tomorrow's 09:00 slot keeps
    # yesterday's idempotency key, so the 1/day bound is also
    # checked on the *firing* day: a pending standalone firing
    # today-or-later is the slot (updated, never doubled, even at
    # cap > 1), and one already delivered/dismissed firing today
    # is today's verdict.
    # Integration-23: the pending-standalone slot is also adopted
    # when a named entry appears on/after the creation day -- the
    # count appends to the named digest in that slot (append wins)
    # instead of the standalone spending the day's cap and the
    # named digest being suppressed or doubled. Delivered/dismissed
    # standalones are the firing day's verdict only for the
    # standalone rung; a named entry still gets its own digest.
    if held_undecided and (
            existing is None
            or (entries and existing.status == "pending"
                and not (existing.payload or {}).get(
                    "standalone_held_due"))):
        _zone = await owner_timezone(session, owner_user_id)
        for row in list((await session.execute(select(Notification).where(
            Notification.owner_user_id == owner_user_id,
            Notification.kind == NOTIFICATION_KIND,
            Notification.status.in_(  # type: ignore[attr-defined]
                ["pending"] if entries
                else ["pending", "delivered", "dismissed"]),
            Notification.scheduled_for.is_not(None),  # type: ignore[attr-defined]
        ).order_by(col(Notification.scheduled_for)))).scalars()):
            if not (row.payload or {}).get("standalone_held_due"):
                continue
            fire_day = row.scheduled_for.replace(tzinfo=UTC) \
                .astimezone(_zone).date()
            if fire_day < local_today:
                continue
            if existing is None:
                existing = row
                break
            # A named digest already owns today: the deferred
            # standalone would double the count append, so it
            # yields (append wins, one push).
            row.status = "cancelled"
            row.payload = {**(row.payload or {}),
                           "held_standalone_cancelled": "named_digest"}
            session.add(row)
        await session.flush()
    held_standalone = bool(
        not entries and held_undecided and existing is None)
    if held_standalone and held_recently_deciding:
        result["suppressed_reason"] = "held_due_recently_deciding"
        return result
    if not entries and held_due and not held_standalone and (
            existing is None or existing.status != "pending"):
        result["suppressed_reason"] = (
            "held_due_recently_deciding" if held_recently_deciding
            and held_undecided else "held_due_no_digest")
        return result
    # DF fire slot for a new standalone, computed before the cap
    # check so a push deferred to tomorrow is charged to
    # tomorrow's daily budget, not today's (caps exact).
    standalone_fire: datetime | None = None
    standalone_fire_day: date | None = None
    if held_standalone:
        from app.models.planning import PlanningProfile

        _zone = await owner_timezone(session, owner_user_id)
        _profile = await session.scalar(select(PlanningProfile).where(
            PlanningProfile.owner_user_id == owner_user_id))
        standalone_fire = _held_standalone_fire(
            moment, zone=_zone,
            quiet_hours=_profile.quiet_hours if _profile else {},
            earliest_due=date.fromisoformat(
                held_due.get("undecided_earliest_due")
                or held_due["earliest_due"]))
        standalone_fire_day = standalone_fire.replace(tzinfo=UTC) \
            .astimezone(_zone).date()

    # FS: stamp before the cap decision (the stamp loop below the
    # cap check meant tier/consequential were often unknown when
    # the weekly waiver was decided). Allocation markers ride the
    # digest payload + result -- honest accounting, never silent.
    _digest_allocation: dict[str, Any] = {}
    if entries:
        from app.services.amendments import (
            stamp_review_item_s1_metadata as _stamp_s1,
        )

        for entry in entries:
            if "s1_metadata" in entry:
                continue
            try:
                _item = await session.get(
                    ReviewItem, uuid.UUID(entry["review_item_id"]))
            except (ValueError, TypeError):
                _item = None
            if _item is not None and _item.user_id == owner_user_id:
                entry["s1_metadata"] = await _stamp_s1(
                    session, _item, now=moment)
    if existing is None:
        from app.services.attention import preempt_pending_digest, weekly_cap_for

        created_today = await _proactive_created_on(
            session, owner_user_id, day_start_utc=day_start_utc,
            day_end_utc=day_end_utc,
        )
        weekly_created = await _proactive_created_since(
            session, owner_user_id, since=moment - timedelta(days=7),
        )
        # CA one budget + BY carry-over, counted as a union (I15):
        # every push firing today / this rolling week counts --
        # ratified lead+main, provisional leads, digests (incl. a
        # BY night-clamped digest created yesterday firing this
        # morning), proactive -- on its owner-local firing day.
        # Audit creations are a floor (a dismissed push still spent
        # attention), added only when their notification is not
        # already in the allocated set, so neither lane's count is
        # weakened and no push is double-counted.
        from app.models.ownership import AgentAuditEvent
        from app.services.stakes_gate import existing_push_allocations

        allocated = await existing_push_allocations(
            session, owner_user_id, zone=anchor_tz)
        allocated_days: dict[date, int] = {}
        allocated_ids_by_day: dict[date, set[str]] = {}
        for push in allocated:
            allocated_days[push.day] = allocated_days.get(push.day, 0) + 1
            allocated_ids_by_day.setdefault(push.day, set()).add(push.id)
        audit_rows = list((await session.execute(
            select(AgentAuditEvent).where(
                AgentAuditEvent.owner_user_id == owner_user_id,
                AgentAuditEvent.action == "proactive_created",
                AgentAuditEvent.created_at >= moment - timedelta(days=7),
            ))).scalars())
        allocated_ids_recent = {
            pid for day, ids in allocated_ids_by_day.items()
            if local_today - timedelta(days=7) <= day <= local_today
            for pid in ids}
        unrepresented_today = sum(
            1 for row in audit_rows
            if day_start_utc <= row.created_at < day_end_utc
            and str(row.target_id) not in
            allocated_ids_by_day.get(local_today, set()))
        unrepresented_week = sum(
            1 for row in audit_rows
            if str(row.target_id) not in allocated_ids_recent)
        created_today = (
            allocated_days.get(local_today, 0) + unrepresented_today)
        # Every rolling 7-day window containing today, including
        # windows reaching into already-scheduled future pushes:
        # a digest today must not bust a week a ratified main
        # already fills three days from now.
        weekly_created = max(
            weekly_created,
            unrepresented_week + sum(
                allocated_days.get(
                    local_today - timedelta(days=offset), 0)
                for offset in range(7)),
            max(
                (sum(allocated_days.get(
                    local_today + timedelta(days=offset), 0)
                    for offset in range(start, start + 7))
                 for start in range(-6, 1)),
                default=0))
        daily_full = created_today >= settings.proactive_daily_cap
        if standalone_fire_day is not None \
                and standalone_fire_day != local_today:
            # DF: a standalone deferred to tomorrow's 09:00 slot
            # spends tomorrow's daily budget (the weekly windows
            # above already reach into scheduled future pushes).
            daily_full = allocated_days.get(
                standalone_fire_day, 0) >= settings.proactive_daily_cap
        # DP push discipline: ~1/day strict for every tier (daily
        # cap above, preemption within the slot). A named tier-A S1
        # is exempt from the *weekly* ceiling by tier -- it may
        # take a day's slot in a full week, never a second slot in
        # a day. Non-S1 digests keep the weekly ceiling.
        # FS: the weekly waiver extends to a named consequential
        # provisional (tier B/unknown cold lane -- the overtime
        # shape), broadcast members only; sensitive count-only
        # entries earn no waiver. Daily cap still binds, rescued
        # only one-for-one by displacing a pending lower-warranted
        # lead/memory digest firing today (net interruptions
        # unchanged on a day ratified mains already fill).
        _waive_weekly = any(
            _weekly_waiver_entry(e) for e in broadcast_entries)
        weekly_full = not _waive_weekly and weekly_created >= \
            weekly_cap_for(settings.proactive_daily_cap)
        if _waive_weekly and weekly_created >= weekly_cap_for(
                settings.proactive_daily_cap):
            _digest_allocation["budget_waiver"] = \
                "weekly_consequential_provisional"
        if daily_full or weekly_full:
            # Escalation is P1 (§4.3): a still-pending non-P1 digest yields
            # its slot rather than blocking an unaccepted deadline. Cap
            # window is the personal day (impl-e); weekly ceiling is impl-c.
            # Preemption only frees today's slot, so it cannot rescue
            # a standalone deferred to tomorrow.
            preempted = settings.proactive_daily_cap > 0 and (
                standalone_fire_day is None
                or standalone_fire_day == local_today) \
                and await preempt_pending_digest(
                    session, owner_user_id,
                )
            if preempted:
                _digest_allocation["preempted_memory_digest"] = True
            if not preempted and daily_full \
                    and settings.proactive_daily_cap > 0 \
                    and (standalone_fire_day is None
                         or standalone_fire_day == local_today) \
                    and any(_displacement_entry(e)
                            for e in broadcast_entries):
                _victim = await _displace_lower_warranted_lead(
                    session, owner_user_id,
                    zone=await owner_timezone(session, owner_user_id),
                    days={local_today},
                    displaced_by=next(
                        e["review_item_id"] for e in broadcast_entries
                        if _displacement_entry(e)))
                if _victim is not None:
                    preempted = True
                    _digest_allocation["displaced_notification_id"] = \
                        str(_victim.id)
            if not preempted:
                # FX named-digest coalesce: daily-full with no
                # proven-low victim -- the hedged named line
                # rides an allocated pending push firing today
                # instead of displacing an unstamped timely lead
                # (c35 cold) or starving. Cap 0 strips, never
                # coalesces. Sensitive entries never enter the
                # named line (count append below, separate).
                if settings.proactive_daily_cap <= 0:
                    await _reconcile_digest_coalesce(
                        session, owner_user_id,
                        zone=await owner_timezone(
                            session, owner_user_id),
                        today=local_today, line=None)
                elif broadcast_entries and (
                        standalone_fire_day is None
                        or standalone_fire_day == local_today) and any(
                        _displacement_entry(e)
                        for e in broadcast_entries):
                    _coalesced = await _reconcile_digest_coalesce(
                        session, owner_user_id,
                        zone=await owner_timezone(
                            session, owner_user_id),
                        today=local_today,
                        line=_digest_title(broadcast_entries),
                        review_item_ids=[
                            e["review_item_id"]
                            for e in broadcast_entries],
                        allow_new=True,
                        earliest_due=min(
                            date.fromisoformat(e["due_date"])
                            for e in broadcast_entries))
                    if _coalesced:
                        result["digest_coalesced_onto"] = _coalesced
                # FS union count allocation: the digest slot is
                # cap-blocked, but the sensitive count may ride an
                # already-allocated pending push firing today --
                # coalesced, count-only, no new interruption.
                # Cap 0 / attention off never append.
                if sensitive_count_line \
                        and settings.proactive_daily_cap <= 0:
                    # Cap 0 strips an earlier append too: the
                    # silence wall is never weakened by a marker
                    # scheduled under a previous policy.
                    await _reconcile_sensitive_count_append(
                        session, owner_user_id,
                        zone=await owner_timezone(
                            session, owner_user_id),
                        today=local_today, line=None)
                if sensitive_count_line \
                        and settings.proactive_daily_cap > 0:
                    _appended = \
                        await _reconcile_sensitive_count_append(
                            session, owner_user_id,
                            zone=await owner_timezone(
                                session, owner_user_id),
                            today=local_today,
                            line=sensitive_count_line,
                            count=len(sensitive_entries),
                            review_item_ids=[
                                e["review_item_id"]
                                for e in sensitive_entries],
                            allow_new=True)
                    if _appended:
                        result["sensitive_count_appended_to"] = \
                            _appended
                await _audit_suppressed_once(
                    session, owner_user_id, cap=settings.proactive_daily_cap,
                    day_start_utc=day_start_utc, day_end_utc=day_end_utc,
                    reason="weekly_cap" if weekly_full and not daily_full
                    else "proactive_cap",
                )
                result["suppressed_reason"] = (
                    "weekly_cap" if weekly_full and not daily_full else "proactive_cap"
                )
                return result

    body = "; ".join(
        f"Possible deadline (not confirmed): {entry['title']} "
        f"due {entry['due_date']}"
        for entry in broadcast_entries[:5]
    )
    if len(broadcast_entries) > 5:
        body += (f"; +{len(broadcast_entries) - 5} "
                 "more possible deadlines")
    if sensitive_count_line:
        body = f"{body}; {sensitive_count_line}" if body \
            else sensitive_count_line
    if held_due:
        body = f"{body}; {held_due['message']}" if body \
            else held_due["message"]
    # CA: stamp tier metadata so the digest push carries its
    # whole-cap accounting identity (best member tier).
    from app.services.amendments import stamp_review_item_s1_metadata

    for entry in entries:
        if "s1_metadata" in entry:
            continue
        try:
            _item = await session.get(
                ReviewItem, uuid.UUID(entry["review_item_id"]))
        except (ValueError, TypeError):
            _item = None
        if _item is not None and _item.user_id == owner_user_id:
            entry["s1_metadata"] = await stamp_review_item_s1_metadata(
                session, _item, now=moment)
    payload = escalation_payload(broadcast_entries, now=moment)
    if _digest_allocation:
        payload["push_metadata"] = {
            **(payload.get("push_metadata") or {}),
            **_digest_allocation}
        result.update(_digest_allocation)
    if sensitive_entries:
        # Count + ids + due dates only: titles/categories stay on
        # owner surfaces, never in a push payload.
        payload["sensitive_owner_count"] = len(sensitive_entries)
        payload["sensitive_review_item_ids"] = [
            e["review_item_id"] for e in sensitive_entries]
        payload["sensitive_due_dates"] = [
            e["due_date"] for e in sensitive_entries]
    if held_due:
        payload["held_due"] = held_due
    if held_standalone:
        # Count-only by construction: no items, no titles/labels.
        # Silence ratifies nothing -- the pile stays held until the
        # owner decides attribution.
        payload["standalone_held_due"] = True
        body = (
            f"{held_due.get('undecided_message', held_due['message'])}. "
            "Held until you say whose they are; nothing is tracked "
            "yet. Open LifeLog to decide.")
    # AR+AT: title names the top deadline, its due date, and the hedge
    # (AT's _digest_title supersets AR's inline title).
    # DD append-only: held-only appends to the existing digest,
    # preserving its named title/body/payload items and fire time
    # (quiet/night clamp from creation stands).
    if not entries and existing is not None \
            and existing.status == "pending":
        if (existing.payload or {}).get("standalone_held_due"):
            # DF: re-sweep of the firing-day standalone slot --
            # refresh the count/window in place, still count-only.
            title = held_due.get(
                "undecided_message", held_due["message"])
            body = (
                f"{title}. Held until you say whose they are; "
                "nothing is tracked yet. Open LifeLog to decide.")
            payload = {**payload, "standalone_held_due": True,
                       "items": []}
        else:
            title = existing.title
            prior_body = existing.body or ""
            body = prior_body if held_due["message"] in prior_body else (
                f"{prior_body}; {held_due['message']}" if prior_body
                else held_due["message"])
            payload = {**(existing.payload or {}), **payload,
                       "items": (existing.payload or {}).get("items") or []}
    else:
        title = (
            _digest_title(broadcast_entries) if broadcast_entries
            else sensitive_count_line if sensitive_entries
            else held_due.get(
                "undecided_message", held_due["message"]))
    if existing is not None:
        if existing.status != "pending":
            # A delivered/dismissed digest is never resurrected; the brief
            # keeps naming the deadline and tomorrow gets a fresh digest.
            # FS: a sensitive count that surfaced after today's
            # digest delivered (and was not in it) may still ride
            # a pending push firing today, count-only.
            if sensitive_count_line \
                    and settings.proactive_daily_cap > 0 \
                    and not (existing.payload or {}).get(
                        "sensitive_owner_count"):
                _appended = await _reconcile_sensitive_count_append(
                    session, owner_user_id,
                    zone=await owner_timezone(session, owner_user_id),
                    today=local_today, line=sensitive_count_line,
                    count=len(sensitive_entries),
                    review_item_ids=[
                        e["review_item_id"] for e in sensitive_entries],
                    allow_new=True)
                if _appended:
                    result["sensitive_count_appended_to"] = _appended
            # GG: same for the named line -- a broadcast member
            # that entered the window after today's digest
            # delivered coalesces onto an allocated pending push
            # (today, or tomorrow when still timely) instead of
            # waiting for tomorrow's digest slot, which may itself
            # be cap-blocked (cold timely displacement). Members
            # already named in the delivered digest are excluded;
            # cap 0 / sensitive walls unchanged.
            _named_ids = {
                str(i.get("review_item_id"))
                for i in (existing.payload or {}).get("items") or []
                if isinstance(i, dict)}
            _fresh = [
                e for e in broadcast_entries
                if e["review_item_id"] not in _named_ids
                and _displacement_entry(e)]
            if _fresh and settings.proactive_daily_cap > 0:
                _coalesced = await _reconcile_digest_coalesce(
                    session, owner_user_id,
                    zone=await owner_timezone(session, owner_user_id),
                    today=local_today,
                    line=_digest_title(_fresh),
                    review_item_ids=[
                        e["review_item_id"] for e in _fresh],
                    allow_new=True,
                    earliest_due=min(
                        date.fromisoformat(e["due_date"])
                        for e in _fresh))
                if _coalesced:
                    result["digest_coalesced_onto"] = _coalesced
            result["suppressed_reason"] = "already_surfaced_today"
            return result
        existing.title = title
        existing.body = body
        existing.payload = payload
        session.add(existing)
        await session.flush()
        # FS: this digest carries the sensitive count (or there
        # is none) -- strip any coalesced append elsewhere so
        # the same count never pushes twice.
        await _reconcile_sensitive_count_append(
            session, owner_user_id,
            zone=await owner_timezone(session, owner_user_id),
            today=local_today, line=None)
        await _reconcile_digest_coalesce(
            session, owner_user_id,
            zone=await owner_timezone(session, owner_user_id),
            today=local_today, line=None)
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="proactive_appended", target_type="notification",
            target_id=existing.id,
            detail={"kind": NOTIFICATION_KIND, "count": len(entries),
                    "priority": "P1", "trigger": "unaccepted_due",
                    "cap": settings.proactive_daily_cap},
        )
        result["notification_id"] = str(existing.id)
        return result

    # BY: the digest rung obeys the same quiet-hours / night guard
    # as the lead rung. A sweep triggered at 23:55 local (device
    # sync, collect) defers to 08:00 instead of buzzing at night;
    # the brief keeps naming the deadline meanwhile, and the
    # deferred digest spends the firing day's budget (carry-over
    # count above, _provisional_push_days for leads).
    from app.models.planning import PlanningProfile

    zone = await owner_timezone(session, owner_user_id)
    profile = await session.scalar(select(PlanningProfile).where(
        PlanningProfile.owner_user_id == owner_user_id))
    # DF: a standalone held push takes its 09:00 lead slot
    # (computed above, cap-charged to its firing day); named
    # digests/appends keep the sweep-moment clamp.
    fire_at = standalone_fire or _clamp_provisional_fire(
        moment, zone=zone,
        quiet_hours=profile.quiet_hours if profile else {})
    notification = Notification(
        owner_user_id=owner_user_id,
        kind=NOTIFICATION_KIND,
        idempotency_key=idempotency_key,
        throttle_key=f"inbox-escalation:{owner_user_id}",
        channel="local",
        title=title,
        body=body,
        scheduled_for=fire_at,
        deep_link="lifelog://inbox",
        payload=payload,
    )
    session.add(notification)
    await session.flush()
    # FS: digest carries the sensitive count itself -- strip any
    # coalesced append so the count never pushes twice.
    await _reconcile_sensitive_count_append(
        session, owner_user_id, zone=zone, today=local_today,
        line=None)
    await _reconcile_digest_coalesce(
        session, owner_user_id, zone=zone, today=local_today,
        line=None)
    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="proactive",
        action="proactive_created", target_type="notification",
        target_id=notification.id,
        detail={"kind": NOTIFICATION_KIND, "count": len(entries),
                "priority": "P1", "trigger": "unaccepted_due",
                "cap": settings.proactive_daily_cap,
                **_digest_allocation},
    )
    result["notification_id"] = str(notification.id)
    return result


async def _proactive_created_since(
    session: AsyncSession, owner_user_id: uuid.UUID, *, since: datetime,
) -> int:
    from sqlalchemy import func

    from app.models.ownership import AgentAuditEvent

    count = await session.scalar(
        select(func.count()).select_from(AgentAuditEvent).where(
            AgentAuditEvent.owner_user_id == owner_user_id,
            AgentAuditEvent.action == "proactive_created",
            AgentAuditEvent.created_at >= since,
        )
    )
    return int(count or 0)


async def _audit_suppressed_once(
    session: AsyncSession, owner_user_id: uuid.UUID, *,
    cap: int, day_start_utc: datetime, day_end_utc: datetime | None = None,
    reason: str = "proactive_cap",
) -> None:
    """One suppression audit per day — sweeps run on a cadence, not per nag."""
    from app.models.ownership import AgentAuditEvent
    from app.services.audit import record_audit

    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner_user_id,
        AgentAuditEvent.action == "proactive_suppressed",
        AgentAuditEvent.created_at >= day_start_utc,
        AgentAuditEvent.created_at < (day_end_utc or day_start_utc + timedelta(days=1)),
    ))).scalars())
    if any((row.detail or {}).get("kind") == NOTIFICATION_KIND for row in rows):
        return
    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="proactive",
        action="proactive_suppressed",
        detail={"kind": NOTIFICATION_KIND, "cap": cap, "priority": "P1",
                "reason": reason},
    )


async def prune_escalation_digests(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    keep_review_item_ids: set[str] | None = None,
    remove_review_item_ids: set[str] | None = None,
) -> None:
    """A digest must never nag about an item already decided.

    With ``keep_review_item_ids`` the digest is reconciled to exactly the
    still-escalating set; with ``remove_review_item_ids`` decided items
    are dropped immediately at decision time. Empty digests cancel.
    """
    if remove_review_item_ids:
        # AT: a decided item's pending lead alert cancels immediately,
        # whatever the verdict -- ratification replaces it with the
        # tracked reminder, rejection/dismissal ends the nagging.
        for lead in list((await session.execute(select(Notification).where(
            Notification.owner_user_id == owner_user_id,
            Notification.kind == LEAD_KIND,
            Notification.status == "pending",
        ))).scalars()):
            lead_items = (lead.payload or {}).get("items") or []
            if any(str(i.get("review_item_id")) in remove_review_item_ids
                   for i in lead_items):
                lead.status = "cancelled"
                session.add(lead)
    notices = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_user_id,
        Notification.kind == NOTIFICATION_KIND,
        Notification.status == "pending",
    ))).scalars())
    for notice in notices:
        items = list((notice.payload or {}).get("items") or [])
        if keep_review_item_ids is not None:
            kept = [
                item for item in items
                if str(item.get("review_item_id")) in keep_review_item_ids
            ]
        else:
            removed = remove_review_item_ids or set()
            kept = [
                item for item in items
                if str(item.get("review_item_id")) not in removed
            ]
        sensitive_ids = list(
            (notice.payload or {}).get("sensitive_review_item_ids") or [])
        if keep_review_item_ids is not None:
            kept_sensitive = [
                i for i in sensitive_ids if i in keep_review_item_ids]
        else:
            removed_ids = remove_review_item_ids or set()
            kept_sensitive = [
                i for i in sensitive_ids if i not in removed_ids]
        if len(kept) == len(items) and \
                len(kept_sensitive) == len(sensitive_ids):
            continue
        notice.payload = {
            **(notice.payload or {}), "items": kept,
            "sensitive_review_item_ids": kept_sensitive,
            "sensitive_owner_count": len(kept_sensitive),
        }
        if kept:
            notice.title = _digest_title(kept)
            notice.body = "; ".join(
                f"Possible deadline (not confirmed): {item['title']} "
                f"due {item['due_date']}"
                for item in kept[:5]
            )
        elif kept_sensitive:
            # DL: broadcast members decided, private count remains.
            notice.title = (
                f"{len(kept_sensitive)} possible private deadline"
                f"{'s' if len(kept_sensitive) != 1 else ''} "
                "(not confirmed) -- open LifeLog to see")
            notice.body = notice.title
        else:
            notice.status = "cancelled"
            notice.title = "Inbox deadlines handled"
            notice.body = None
        session.add(notice)
    await session.flush()


async def sweep_all_inbox_escalations(
    session: AsyncSession, *, limit: int = 50, now: datetime | None = None,
) -> int:
    """Worker-cadence sweep: owners who never open the Inbox still escalate."""
    owners = list((await session.execute(
        select(ReviewItem.user_id).where(
            col(ReviewItem.kind).in_(list(PROVISIONAL_KINDS)),
            ReviewItem.status == "pending",
        ).distinct().limit(limit)
    )).scalars())
    swept = 0
    for owner_user_id in owners:
        result = await sweep_inbox_escalations(session, owner_user_id, now=now)
        if result["escalated"]:
            swept += 1
    return swept
