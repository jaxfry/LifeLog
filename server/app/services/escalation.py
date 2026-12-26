"""Ignored-Inbox escalation: an unaccepted deadline must never pass silently.

Accept-gated materialization is the trust hole the swarm found: photograph
the board, ignore the Inbox for three days, and the deadline passes unnamed
— no commitment, no reminder, brief reporting only a pending count. This
module closes it deterministically:

- ``escalation_entries`` names every pending source obligation due within
  48 hours or overdue (title + due + bucket), derived from the same Inbox
  preview accept would use, so brief/Inbox/notification can never disagree.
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
    """Unaccepted obligations due within 48h/overdue, most urgent first."""
    entries: list[dict[str, Any]] = []
    for item in items:
        if item.kind != "source_obligation" or item.status != "pending":
            continue
        if (item.payload or {}).get("cancellation"):
            # A pending closure decision is not an unaccepted deadline;
            # naming it as one would brief cancelled work as due.
            continue
        preview = previews.get(item.id) or {}
        if not preview.get("source_available"):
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
        if due_at is not None and due_at > now + ESCALATION_WINDOW:
            continue
        bucket = escalation_bucket(due_date, today)
        if bucket is None:
            continue
        title = str(preview.get("title") or item.title).removeprefix(
            "Track this obligation? ",
        ).strip()
        entries.append({
            "review_item_id": str(item.id),
            "title": title,
            "due_date": due_date.isoformat(),
            "due_at": due_at.isoformat() if due_at else None,
            "bucket": bucket,
            "days_until_due": (due_date - today).days,
            "priority": "high",
            "unaccepted": True,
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


async def pending_escalations(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Escalating pending obligations for one owner (suppression-aware)."""
    from app.services.brief_quality import load_suppression_patterns, matches_suppression
    from app.services.inbox import obligation_previews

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
        ReviewItem.kind == "source_obligation",
        ReviewItem.status == "pending",
    ))).scalars())
    if not items:
        return []
    previews = await obligation_previews(
        session, items, now=moment, include_moved=False,
    )
    patterns = await load_suppression_patterns(session, owner_user_id)
    return [
        entry for entry in escalation_entries(
            items, previews, now=moment, today=today, due_label=due_label,
        )
        if not matches_suppression(entry["title"], patterns)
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
            "why_now": {
                "trigger": "unaccepted_due",
                "source_refs": [{"type": "review_item", "id": entry["review_item_id"]}],
                "observed_at": now.replace(tzinfo=UTC).isoformat(),
                "deadline": entry["due_date"],
                "gate": {"tier": "T2", "priority": "P1",
                         "consequential": True, "verified": False},
                "spoken": "it is due soon and not yet accepted",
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
            "spoken": "unaccepted deadlines are due within 48 hours",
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
        f"{entry['title']} due {entry['due_date']} (not yet accepted)"
        for entry in entries[:5]
    )
    if len(entries) > 5:
        body += f"; +{len(entries) - 5} more in your Inbox"
    payload = escalation_payload(entries, now=moment)
    title = (
        f"{len(entries)} unaccepted deadline{'s' if len(entries) != 1 else ''} "
        "need you in your Inbox"
    )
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
                f"{len(kept)} unaccepted deadline{'s' if len(kept) != 1 else ''} "
                "need you in your Inbox"
            )
            notice.body = "; ".join(
                f"{item['title']} due {item['due_date']} (not yet accepted)"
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
            ReviewItem.kind == "source_obligation",
            ReviewItem.status == "pending",
        ).distinct().limit(limit)
    )).scalars())
    swept = 0
    for owner_user_id in owners:
        result = await sweep_inbox_escalations(session, owner_user_id, now=now)
        if result["escalated"]:
            swept += 1
    return swept
