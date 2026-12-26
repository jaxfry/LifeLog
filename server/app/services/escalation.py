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

``now`` is injectable everywhere so escalation is testable without clocks.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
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
PROVISIONAL_MIN_CONFIDENCE = 0.70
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


def _provisionally_safe(item: ReviewItem, preview: dict, title: str) -> bool:
    """Where safe: hedged surfacing must not launder a guess into fact."""
    if not title:
        return False
    payload = item.payload or {}
    # A cancellation / moved deadline / conflict changes tracked work or
    # picks between readings; only an explicit verdict may do that.
    if payload.get("cancellation") or payload.get("moved_deadline"):
        return False
    if payload.get("conflicting_claim_ids"):
        return False
    if preview.get("cancellation") or preview.get("pending_conflict"):
        return False
    if _UNSAFE_FLAGS & set(preview.get("flags") or []):
        return False
    if _UNSAFE_FLAGS & set(preview.get("blockers") or []):
        return False
    if preview.get("date_status") in {"conflict", "unknown"}:
        return False
    confidences = [float(c) for c in
                   (preview.get("confidence"), item.confidence) if c is not None]
    if confidences and min(confidences) < PROVISIONAL_MIN_CONFIDENCE:
        return False
    from app.services.amendments import sensitive_category_for

    if sensitive_category_for(None, title) is not None:
        return False
    return True



def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def escalation_bucket(due: date, today: date) -> str | None:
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
    return None


def escalation_entries(
    items: list[ReviewItem],
    previews: dict[uuid.UUID, dict],
    *,
    now: datetime,
    today: date,
    due_label=None,
) -> list[dict[str, Any]]:
    """Provisional obligations due within 48h/overdue, most urgent first.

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
        if (due_at is not None and not preview.get("due_date")
                and due_at > now + ESCALATION_WINDOW):
            continue
        bucket = escalation_bucket(due_date, today)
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
            "capture_id": preview.get("capture_id")
            or (str(item.capture_id) if item.capture_id else None),
            "date_status": preview.get("date_status"),
            "flags": list(preview.get("flags") or []),
        })
    rank = {"overdue": 0, "due_today": 1, "due_tomorrow": 2, "due_within_48h": 3}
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
    commitment_ids = []
    for item in candidates:
        if item.kind == "claim_confirmation":
            # Only commitment claims ("Confirm this task:") are
            # obligations; a measurement/memory confirmation with a
            # date in its value is not a deadline to remind about.
            if not str(item.title or "").startswith("Confirm this task:"):
                continue
            payload = item.payload or {}
            previews[item.id] = {
                "title": _provisional_title(item, {}),
                "due_date": payload.get("due_date") or payload.get("due_local_date"),
                "due_at": payload.get("due_at"),
                "confidence": item.confidence,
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
            if preview["confidence"] is None:
                preview["confidence"] = record.confidence
    entries = escalation_entries(
        candidates, previews, now=now, today=today, due_label=due_label,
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
    rank = {"overdue": 0, "due_today": 1, "due_tomorrow": 2,
            "due_within_48h": 3}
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
        if record is not None:
            subject_id = record.subject_id
            subject_kind = "other" if subject_id else "self"
        elif item is not None and item.capture_id in captures:
            capture = captures[item.capture_id]
            subject_id = capture.subject_id
            subject_kind = capture.subject_kind or "self"
        if subject_id is not None:
            subject = subjects.get(subject_id)
            is_open = subject is not None and subject_is_open(subject)
            if subject is not None and subject.kind == "self":
                subject_kind = "self"
        else:
            is_open = subject_kind == "self"
        entry["subject_id"] = str(subject_id) if subject_id else None
        entry["subject_kind"] = subject_kind
        entry["subject_open"] = is_open


async def pending_escalations(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    now: datetime | None = None,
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
    if not items:
        return []
    entries = await provisional_entries_for_items(
        session, items, now=moment, today=today, due_label=due_label,
    )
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
        })
    return {
        "items": items,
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
    entries = await pending_escalations(session, owner_user_id, now=moment)
    result: dict[str, Any] = {
        "escalated": entries, "notification_id": None, "suppressed_reason": None,
    }
    # Backstop: reconcile any pending digest to the still-escalating set.
    await prune_escalation_digests(
        session, owner_user_id,
        keep_review_item_ids={entry["review_item_id"] for entry in entries},
    )
    if not entries:
        return result

    # Priority rises in the Inbox itself, whatever the notification policy.
    item_ids = [uuid.UUID(entry["review_item_id"]) for entry in entries]
    for item in (await session.execute(select(ReviewItem).where(
        col(ReviewItem.id).in_(item_ids),
    ))).scalars():
        if item.priority != "high" or not item.consequential:
            item.priority = "high"
            item.consequential = True
            item.updated_at = moment
            session.add(item)
    await session.flush()

    settings = await get_attention_settings(session, owner_user_id)
    if settings.level == AttentionLevel.OFF.value:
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

    if existing is None:
        from app.services.attention import preempt_pending_digest, weekly_cap_for

        created_today = await _proactive_created_on(
            session, owner_user_id, day_start_utc=day_start_utc,
            day_end_utc=day_end_utc,
        )
        weekly_created = await _proactive_created_since(
            session, owner_user_id, since=moment - timedelta(days=7),
        )
        daily_full = created_today >= settings.proactive_daily_cap
        weekly_full = weekly_created >= weekly_cap_for(settings.proactive_daily_cap)
        if daily_full or weekly_full:
            # Escalation is P1 (§4.3): a still-pending non-P1 digest yields
            # its slot rather than blocking an unaccepted deadline. Cap
            # window is the personal day (impl-e); weekly ceiling is impl-c.
            preempted = settings.proactive_daily_cap > 0 and await preempt_pending_digest(
                session, owner_user_id,
            )
            if not preempted:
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
        for entry in entries[:5]
    )
    if len(entries) > 5:
        body += f"; +{len(entries) - 5} more possible deadlines"
    payload = escalation_payload(entries, now=moment)
    # The push title names the deadline itself (hedged in the body):
    # a generic "N possible deadlines" title is the one line the owner
    # actually reads on a lock screen, and it must carry the obligation
    # or the alert cannot be acted on without opening the app.
    title = f"Possible deadline: {entries[0]['title']} (not confirmed)" + (
        f" +{len(entries) - 1} more" if len(entries) > 1 else "")
    if existing is not None:
        if existing.status != "pending":
            # A delivered/dismissed digest is never resurrected; the brief
            # keeps naming the deadline and tomorrow gets a fresh digest.
            result["suppressed_reason"] = "already_surfaced_today"
            return result
        existing.title = title
        existing.body = body
        existing.payload = payload
        session.add(existing)
        await session.flush()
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

    notification = Notification(
        owner_user_id=owner_user_id,
        kind=NOTIFICATION_KIND,
        idempotency_key=idempotency_key,
        throttle_key=f"inbox-escalation:{owner_user_id}",
        channel="local",
        title=title,
        body=body,
        scheduled_for=moment,
        deep_link="lifelog://inbox",
        payload=payload,
    )
    session.add(notification)
    await session.flush()
    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="proactive",
        action="proactive_created", target_type="notification",
        target_id=notification.id,
        detail={"kind": NOTIFICATION_KIND, "count": len(entries),
                "priority": "P1", "trigger": "unaccepted_due",
                "cap": settings.proactive_daily_cap},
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
        if len(kept) == len(items):
            continue
        notice.payload = {**(notice.payload or {}), "items": kept}
        if kept:
            notice.title = (
                f"{len(kept)} possible deadline{'s' if len(kept) != 1 else ''} "
                "coming up (not confirmed)"
            )
            notice.body = "; ".join(
                f"Possible deadline (not confirmed): {item['title']} "
                f"due {item['due_date']}"
                for item in kept[:5]
            )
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
