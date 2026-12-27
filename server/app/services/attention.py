"""Shared attention policy for passive memory discoveries.

Explicit reminders are not governed here. This service only decides whether a
passive, already-grounded memory finding may become a notification. Ordinary
observations stay in searchable memory without interrupting. A verified,
consequential change may interrupt when the owner has chosen that policy;
uncertain findings can be collected into a quiet daily digest.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.attention import AttentionPolicy
from app.models.claims import MemoryClaim
from app.models.context import MemoryPolicy
from app.models.files import Notification
from app.models.intelligence import MemoryReading
from app.models.planning import PlanningProfile

DEFAULT_LEVEL = "interrupt_for_consequences"
DEFAULT_DIGEST_HOUR = 18
DEFAULT_PROACTIVE_DAILY_CAP = 1
MINIMUM_INTERRUPT_CONFIDENCE = 0.75
# Voice/proactive Phase 1 (megaloop ux/voice-proactive.md §4-§5, §9):
# priority classes, a rolling weekly ceiling, per-topic cooldown, and
# terminal feedback labels. All state lives in notification payloads and
# the audit ledger — no migration.
PROACTIVE_KINDS: tuple[str, ...] = (
    "memory_digest", "attention_consequence", "inbox_escalation",
)
PRIORITIES: tuple[str, ...] = ("P1", "P2", "P3")
FEEDBACK_LABELS: frozenset[str] = frozenset({
    "accepted", "corrected", "wrong", "should_have_stayed_silent",
    "deferred", "dismissed", "ignored", "expired",
})
TOPIC_COOLDOWN = timedelta(hours=72)
PROACTIVE_EXPIRY = timedelta(hours=48)


def weekly_cap_for(daily_cap: int) -> int:
    """Rolling 7-day ceiling: ``min(7 * cap, cap + 4)`` (cap 1 → 5/week).

    Two silent days a week minimum, by construction (§4.2).
    """
    if daily_cap <= 0:
        return 0
    return min(7 * daily_cap, daily_cap + 4)


class AttentionLevel(StrEnum):
    OFF = "off"
    DIGEST = "digest"
    INTERRUPT_FOR_CONSEQUENCES = "interrupt_for_consequences"


@dataclass(frozen=True)
class AttentionSettings:
    level: str = DEFAULT_LEVEL
    digest_hour: int = DEFAULT_DIGEST_HOUR
    proactive_daily_cap: int = DEFAULT_PROACTIVE_DAILY_CAP


@dataclass(frozen=True)
class AttentionFinding:
    title: str
    summary: str | None
    source_type: str
    source_id: uuid.UUID
    consequential: bool = False
    verified: bool = False
    confidence: float = 0.0
    payload: dict = field(default_factory=dict)
    # §4.3 priority class. None derives it: verified+consequential is P1,
    # everything else P3. P2 is for deadline-bearing ratification requests.
    priority: str | None = None
    # §5 why-now citation. None constructs a deterministic template from the
    # finding's own source/reason; a supplied dict must be complete or the
    # finding is rejected — no why-now, no surface.
    why_now: dict | None = None
    # Cooldown identity (§4.2). Defaults to ``source_type:source_id``; never
    # put title text here — audit detail stays content-free.
    topic_key: str | None = None
    # Material state change (deadline moved into ≤48h, contradicting
    # evidence) named in why-now exempts the topic cooldown.
    material_change: bool = False
    deadline: str | None = None

    @property
    def resolved_priority(self) -> str:
        if self.priority in PRIORITIES:
            return str(self.priority)
        return "P1" if (self.consequential and self.verified) else "P3"

    @property
    def resolved_topic_key(self) -> str:
        return self.topic_key or f"{self.source_type}:{self.source_id}"


_TRIGGER_BY_REASON = {
    "verified_consequential_correction": "correction_applied",
    "unresolved_conflict": "conflict",
}
_SPOKEN_BY_TRIGGER = {
    "correction_applied": "a verified correction changed this",
    "conflict": "two sources disagree on this",
    "unaccepted_due": "it is due soon and not yet accepted",
    "deadline_moved": "a newer source moved the deadline",
    "thread_quiet": "the thread has gone quiet",
    "possible_answer": "a later note might answer it",
}


def build_why_now(
    finding: AttentionFinding, *, tier: str, now: datetime | None = None,
) -> dict | None:
    """Validate or deterministically construct the §5.1 why-now citation.

    Returns None when no citation can be constructed (missing source or an
    incomplete supplied citation); the caller must not surface then.
    """
    moment = now or _now()
    if not finding.source_type or finding.source_id is None or not finding.title.strip():
        return None
    supplied = finding.why_now
    if supplied is not None:
        trigger = str(supplied.get("trigger") or "").strip()
        refs = supplied.get("source_refs")
        spoken = " ".join(str(supplied.get("spoken") or "").split())
        if not trigger or not isinstance(refs, list) or not refs or not spoken:
            return None
        why = dict(supplied)
        why["trigger"] = trigger
        why["spoken"] = " ".join(spoken.split()[:12])
    else:
        reason = str(finding.payload.get("reason") or "")
        trigger = str(finding.payload.get("trigger") or "") or _TRIGGER_BY_REASON.get(
            reason, "new_evidence",
        )
        spoken = _SPOKEN_BY_TRIGGER.get(
            trigger,
            f"new {finding.source_type.replace('_', ' ')} evidence arrived",
        )
        why = {
            "trigger": trigger,
            "source_refs": [{"type": finding.source_type, "id": str(finding.source_id)}],
            "spoken": spoken,
        }
    why.setdefault("observed_at", moment.replace(tzinfo=UTC).isoformat())
    if finding.deadline and not why.get("deadline"):
        why["deadline"] = finding.deadline
    why.setdefault("confidence", finding.confidence)
    gate = dict(why.get("gate") or {})
    gate.setdefault("tier", tier)
    gate.setdefault("priority", finding.resolved_priority)
    gate.setdefault("consequential", finding.consequential)
    gate.setdefault("verified", finding.verified)
    why["gate"] = gate
    if not why.get("expires_at"):
        expires = moment + PROACTIVE_EXPIRY
        deadline_raw = str(why.get("deadline") or "")
        try:
            deadline_at = datetime.fromisoformat(deadline_raw.replace("Z", "+00:00"))
            if deadline_at.tzinfo is not None:
                deadline_at = deadline_at.astimezone(UTC).replace(tzinfo=None)
            if moment < deadline_at < expires:
                expires = deadline_at
        except ValueError:
            pass
        why["expires_at"] = expires.replace(tzinfo=UTC).isoformat()
    return why


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def get_attention_settings(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
) -> AttentionSettings:
    record = (
        await session.execute(
            select(AttentionPolicy).where(AttentionPolicy.owner_user_id == owner_user_id)
        )
    ).scalars().first()
    if record is None:
        return AttentionSettings()
    return AttentionSettings(
        level=record.level, digest_hour=record.digest_hour,
        proactive_daily_cap=record.proactive_daily_cap,
    )


async def set_attention_settings(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    level: str,
    digest_hour: int | None = None,
    proactive_daily_cap: int | None = None,
) -> AttentionPolicy:
    if level not in {item.value for item in AttentionLevel}:
        raise ValueError("Attention level must be off, digest, or interrupt_for_consequences")
    if digest_hour is not None and not 0 <= digest_hour <= 23:
        raise ValueError("Digest hour must be between 0 and 23")
    if proactive_daily_cap is not None and not 0 <= proactive_daily_cap <= 50:
        raise ValueError("Proactive daily cap must be between 0 and 50")
    record = (
        await session.execute(
            select(AttentionPolicy).where(AttentionPolicy.owner_user_id == owner_user_id)
        )
    ).scalars().first()
    record = record or AttentionPolicy(owner_user_id=owner_user_id)
    record.level = level
    if digest_hour is not None:
        record.digest_hour = digest_hour
    if proactive_daily_cap is not None:
        record.proactive_daily_cap = proactive_daily_cap
    record.updated_at = _now()
    session.add(record)
    # Queued discoveries must obey the owner's new policy too. Explicit task
    # reminders and already-delivered history are independent of this setting.
    pending = (await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_user_id,
        Notification.status == "pending",
        Notification.kind.in_(["memory_digest", "attention_consequence"]),
    ))).scalars().all()
    allowed_kind = {
        AttentionLevel.DIGEST.value: "memory_digest",
        AttentionLevel.INTERRUPT_FOR_CONSEQUENCES.value: "attention_consequence",
    }.get(level)
    for notification in pending:
        if notification.kind != allowed_kind:
            notification.status = "cancelled"
            session.add(notification)
    await session.flush()
    return record


async def surface_discovery(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    finding: AttentionFinding,
) -> Notification | None:
    """Turn one passive finding into an interruption, a digest item, or nothing.

    Deterministic necessity gate (§1/§5): no why-now citation, no surface.
    Budget (§4): daily cap + rolling weekly ceiling; P1 may preempt a
    still-pending non-P1 digest instead of being blocked by it, so a
    trivial morning discovery cannot spend the slot an evening escalation
    needs. P2/P3 findings never interrupt immediately — at the interrupt
    level they are held to the digest release window.
    """
    from app.services.audit import record_audit

    # AMENDMENTS-1 §2/§4.3: a proposal is never its own push, and
    # unratified or sensitive-tier structure never enters a push/digest
    # payload at any confidence. Neutral counts only, elsewhere.
    payload = finding.payload or {}
    if (
        finding.source_type in {"inferred_structure", "structure_proposal"}
        or payload.get("structure_id")
        or payload.get("sensitive_category")
        or payload.get("structure_state") in {
            "candidate", "tentative", "proposed", "withdrawn",
        }
    ):
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="proactive_suppressed",
            evidence_type=finding.source_type or None,
            evidence_id=finding.source_id,
            detail={"reason": "unratified_or_sensitive_structure",
                    "topic_key": finding.resolved_topic_key},
        )
        return None
    settings = await get_attention_settings(session, owner_user_id)
    if settings.level == AttentionLevel.OFF.value:
        return None
    if finding.priority is not None and finding.priority not in PRIORITIES:
        raise ValueError(f"priority must be one of {PRIORITIES}")
    if not await _source_visible(
        session,
        owner_user_id=owner_user_id,
        source_type=finding.source_type,
        source_id=finding.source_id,
    ):
        return None
    priority = finding.resolved_priority
    if settings.level == AttentionLevel.INTERRUPT_FOR_CONSEQUENCES.value:
        if not (
            finding.consequential
            and finding.verified
            and finding.confidence >= MINIMUM_INTERRUPT_CONFIDENCE
        ):
            return None
        kind = "attention_consequence" if priority == "P1" else "memory_digest"
    elif settings.level == AttentionLevel.DIGEST.value:
        kind = "memory_digest"
    else:
        return None
    tier = "T3" if kind == "attention_consequence" else "T2"
    why_now = build_why_now(finding, tier=tier)
    if why_now is None:
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="proactive_suppressed",
            evidence_type=finding.source_type or None,
            evidence_id=finding.source_id,
            detail={"kind": kind, "priority": priority,
                    "topic_key": finding.resolved_topic_key,
                    "reason": "missing_why_now"},
        )
        return None
    expires_raw = str(why_now.get("expires_at") or "")
    try:
        expires_at = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
        if expires_at.tzinfo is not None:
            expires_at = expires_at.astimezone(UTC).replace(tzinfo=None)
    except ValueError:
        expires_at = None
    if expires_at is not None and expires_at <= _now():
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="proactive_suppressed",
            evidence_type=finding.source_type, evidence_id=finding.source_id,
            detail={"kind": kind, "priority": priority,
                    "topic_key": finding.resolved_topic_key, "reason": "expired"},
        )
        return None
    # Carry the citation on the finding payload so both notification
    # builders (and direct callers of them) store the same shape.
    finding = AttentionFinding(
        title=finding.title, summary=finding.summary,
        source_type=finding.source_type, source_id=finding.source_id,
        consequential=finding.consequential, verified=finding.verified,
        confidence=finding.confidence,
        payload={**finding.payload, "why_now": why_now, "priority": priority,
                 "topic_key": finding.resolved_topic_key,
                 "label": None, "expires_at": why_now.get("expires_at")},
        priority=priority, why_now=why_now,
        topic_key=finding.resolved_topic_key,
        material_change=finding.material_change, deadline=finding.deadline,
    )

    existing = await _existing_proactive(session, owner_user_id, settings, kind, finding)
    contains = existing is not None and _existing_contains(existing, kind, finding)
    if contains:
        # Idempotent re-surface of the same finding: not a new action,
        # no second audit row, never resurrects a decided digest.
        return existing
    if existing is not None and existing.status != "pending":
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="proactive_suppressed",
            evidence_type=finding.source_type, evidence_id=finding.source_id,
            detail={"kind": kind, "priority": priority,
                    "topic_key": finding.resolved_topic_key,
                    "reason": "already_surfaced_today"},
        )
        return None

    # Per-topic cooldown (§4.2): P2/P3 topics rest 72h after a surface or a
    # wrong/should-have-stayed-silent label, unless state materially
    # changed. P1 is exempt — its gate already requires verified
    # consequence, and escalation buckets are material by construction.
    if priority != "P1" and not finding.material_change and await _topic_in_cooldown(
        session, owner_user_id, finding.resolved_topic_key,
    ):
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="proactive_suppressed",
            evidence_type=finding.source_type, evidence_id=finding.source_id,
            detail={"kind": kind, "priority": priority,
                    "topic_key": finding.resolved_topic_key,
                    "reason": "topic_cooldown"},
        )
        return None

    # Hard proactive bound: at most ``proactive_daily_cap`` NEW proactive
    # notifications per owner-local day (default 1) and the rolling weekly
    # ceiling. DG: the weekly ceiling binds non-P1 proactive only -- it
    # must never block a named due-S1 (P1); the daily cap still binds
    # every priority (P1 preempts a pending digest within the day).
    # Appending to today's existing digest is not a new action.
    created = existing is None
    if created:
        daily_full = await _proactive_created_today(session, owner_user_id) >= (
            settings.proactive_daily_cap
        )
        weekly_full = priority != "P1" and await _proactive_created_since(
            session, owner_user_id, _now() - timedelta(days=7),
        ) >= weekly_cap_for(settings.proactive_daily_cap)
        if daily_full or weekly_full:
            preempted = (
                priority == "P1"
                and settings.proactive_daily_cap > 0
                and await preempt_pending_digest(session, owner_user_id)
            )
            if not preempted:
                await record_audit(
                    session, owner_user_id=owner_user_id, actor_type="proactive",
                    action="proactive_suppressed",
                    evidence_type=finding.source_type, evidence_id=finding.source_id,
                    detail={"kind": kind, "priority": priority,
                            "topic_key": finding.resolved_topic_key,
                            "cap": settings.proactive_daily_cap,
                            "weekly_cap": weekly_cap_for(settings.proactive_daily_cap),
                            "reason": "weekly_cap" if weekly_full and not daily_full
                            else "proactive_cap"},
                )
                return None
    if kind == "attention_consequence":
        notification = await _interrupt_notification(session, owner_user_id, finding)
    else:
        notification = await _digest_notification(session, owner_user_id, settings, finding)
    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="proactive",
        action="proactive_created" if created else "proactive_appended",
        target_type="notification", target_id=notification.id,
        evidence_type=finding.source_type, evidence_id=finding.source_id,
        detail={"kind": kind, "priority": priority, "tier": tier,
                "topic_key": finding.resolved_topic_key,
                "trigger": why_now.get("trigger"),
                "cap": settings.proactive_daily_cap,
                "cooldown_until": (_now() + TOPIC_COOLDOWN).isoformat()},
    )
    return notification


def _existing_contains(
    existing: Notification, kind: str, finding: AttentionFinding,
) -> bool:
    if kind == "attention_consequence":
        return True  # idempotency key is per-source
    return any(
        item.get("source_type") == finding.source_type
        and str(item.get("source_id")) == str(finding.source_id)
        for item in ((existing.payload or {}).get("items") or [])
        if isinstance(item, dict)
    )


async def _topic_in_cooldown(
    session: AsyncSession, owner_user_id: uuid.UUID, topic_key: str,
) -> bool:
    from app.models.ownership import AgentAuditEvent

    rows = list((await session.execute(select(AgentAuditEvent).where(
        AgentAuditEvent.owner_user_id == owner_user_id,
        AgentAuditEvent.created_at >= _now() - timedelta(days=14),
    ))).scalars())
    now = _now()
    for row in rows:
        detail = row.detail or {}
        if detail.get("topic_key") != topic_key:
            continue
        until_raw = detail.get("cooldown_until")
        if not until_raw:
            continue
        try:
            until = datetime.fromisoformat(str(until_raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if until.tzinfo is not None:
            until = until.astimezone(UTC).replace(tzinfo=None)
        if until > now:
            return True
    return False


async def _proactive_created_since(
    session: AsyncSession, owner_user_id: uuid.UUID, since: datetime,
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


async def preempt_pending_digest(
    session: AsyncSession, owner_user_id: uuid.UUID,
) -> bool:
    """Cancel a still-pending non-P1 digest so a P1 surface can take the slot.

    The digest items fall back to pull (Inbox/brief, T1) — they are not
    deleted from memory, only un-pushed. A delivered digest cannot be
    preempted; repetition already happened.
    """
    from app.services.audit import record_audit

    pending = list((await session.execute(select(Notification).where(
        Notification.owner_user_id == owner_user_id,
        Notification.kind == "memory_digest",
        Notification.status == "pending",
    ).order_by(Notification.created_at.desc()))).scalars())
    for notification in pending:
        items = [
            item for item in ((notification.payload or {}).get("items") or [])
            if isinstance(item, dict)
        ]
        if items and all(item.get("priority") == "P1" for item in items):
            continue
        notification.status = "cancelled"
        notification.payload = {
            **(notification.payload or {}),
            "label": "dismissed",
            "suppressed_reason": "preempted_by_p1",
        }
        session.add(notification)
        await session.flush()
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="proactive_suppressed",
            target_type="notification", target_id=notification.id,
            detail={"kind": "memory_digest", "reason": "preempted_by_p1",
                    "count": len(items)},
        )
        return True
    return False


async def apply_proactive_label(
    session: AsyncSession,
    notification: Notification,
    label: str,
    *,
    actor_type: str = "owner",
) -> Notification:
    """Write a terminal feedback label (§9) onto a proactive notification.

    ``wrong`` / ``should_have_stayed_silent`` also cancel a pending surface
    and start the topic cooldown: true-but-not-worth-pushing must change
    future behaviour, not just be recorded.
    """
    from app.services.audit import record_audit

    if notification.kind not in PROACTIVE_KINDS:
        raise ValueError("Feedback labels apply to proactive notifications only")
    if label not in FEEDBACK_LABELS:
        raise ValueError(f"label must be one of {sorted(FEEDBACK_LABELS)}")
    payload = dict(notification.payload or {})
    payload["label"] = label
    payload["labelled_at"] = _now().replace(tzinfo=UTC).isoformat()
    notification.payload = payload
    if label in {"wrong", "should_have_stayed_silent"} and notification.status == "pending":
        notification.status = "cancelled"
        payload["suppressed_reason"] = label
        notification.payload = payload
    session.add(notification)
    await session.flush()
    detail: dict = {"kind": notification.kind, "label": label,
                    "topic_key": payload.get("topic_key")}
    if label in {"wrong", "should_have_stayed_silent", "dismissed"}:
        detail["cooldown_until"] = (_now() + TOPIC_COOLDOWN).isoformat()
    await record_audit(
        session, owner_user_id=notification.owner_user_id, actor_type=actor_type,
        action="proactive_labelled",
        target_type="notification", target_id=notification.id,
        detail=detail,
    )
    return notification


async def defer_proactive(
    session: AsyncSession,
    notification: Notification,
    *,
    until: datetime,
) -> tuple[Notification, bool]:
    """Defer-once-then-suppress (§4.4). Returns (notification, suppressed)."""
    from app.services.audit import record_audit

    if notification.kind not in PROACTIVE_KINDS:
        raise ValueError("Defer applies to proactive notifications only")
    payload = dict(notification.payload or {})
    defer_count = int(payload.get("defer_count") or 0)
    if defer_count >= 1:
        payload["label"] = "deferred"
        payload["suppressed_reason"] = "deferred_twice"
        notification.payload = payload
        if notification.status in {"pending", "delivered"}:
            notification.status = "cancelled"
        session.add(notification)
        await session.flush()
        await record_audit(
            session, owner_user_id=notification.owner_user_id, actor_type="owner",
            action="proactive_suppressed",
            target_type="notification", target_id=notification.id,
            detail={"kind": notification.kind, "reason": "deferred_twice",
                    "topic_key": payload.get("topic_key"),
                    "cooldown_until": (_now() + TOPIC_COOLDOWN).isoformat()},
        )
        return notification, True
    payload["defer_count"] = 1
    payload["label"] = "deferred"
    payload["deferred_until"] = until.replace(tzinfo=UTC).isoformat()
    notification.payload = payload
    notification.scheduled_for = until
    if notification.status == "delivered":
        notification.status = "pending"
        notification.delivered_at = None
    session.add(notification)
    await session.flush()
    await record_audit(
        session, owner_user_id=notification.owner_user_id, actor_type="owner",
        action="proactive_deferred",
        target_type="notification", target_id=notification.id,
        detail={"kind": notification.kind, "topic_key": payload.get("topic_key")},
    )
    return notification, False


async def proactive_defer_time(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    when: str,
    *,
    now: datetime | None = None,
) -> datetime:
    """The two spoken defer options (§4.4): tonight (18:00 local) or tomorrow morning (09:00)."""
    if when not in {"tonight", "tomorrow_morning"}:
        raise ValueError("when must be tonight or tomorrow_morning")
    profile = await _profile(session, owner_user_id)
    zone = ZoneInfo(profile.timezone if profile else "UTC")
    moment = (now or _now()).replace(tzinfo=UTC).astimezone(zone)
    if when == "tonight":
        target = datetime.combine(moment.date(), time(18), tzinfo=zone)
        if target <= moment:
            target += timedelta(days=1)
    else:
        target = datetime.combine(moment.date() + timedelta(days=1), time(9), tzinfo=zone)
    return target.astimezone(UTC).replace(tzinfo=None)
async def _digest_schedule(
    session: AsyncSession, owner_user_id: uuid.UUID, settings: AttentionSettings,
) -> tuple[datetime, str]:
    """Next digest instant + idempotency day label.

    With a ratified personal-day anchor the digest follows the owner's
    wake (start-of-day + offset) and is keyed by personal-day label, so
    a night-shift owner's digest never lands mid-sleep or mid-shift at
    a calendar 18:00. Without an anchor, legacy calendar behaviour.
    """
    from app.services.personal_day import (
        anchor_config,
        next_digest_instant,
        shift_out_of_sleep,
    )

    profile = await _profile(session, owner_user_id)
    timezone_name = profile.timezone if profile else "UTC"
    config = anchor_config(profile.data if profile else None)
    if config is not None:
        scheduled, label = next_digest_instant(_now(), timezone_name, config)
        scheduled, _reason = shift_out_of_sleep(scheduled, timezone_name, config)
        return scheduled, label.isoformat()
    zone = ZoneInfo(timezone_name)
    local_now = _now().replace(tzinfo=UTC).astimezone(zone)
    digest_local = datetime.combine(local_now.date(), time(settings.digest_hour), tzinfo=zone)
    if digest_local <= local_now:
        digest_local += timedelta(days=1)
    scheduled = _respect_quiet_hours(
        digest_local.astimezone(UTC).replace(tzinfo=None),
        timezone_name=timezone_name,
        quiet_hours=profile.quiet_hours if profile else {},
    )
    delivery_date = scheduled.replace(tzinfo=UTC).astimezone(zone).date()
    return scheduled, delivery_date.isoformat()


async def _existing_proactive(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    settings: AttentionSettings,
    kind: str,
    finding: AttentionFinding,
) -> Notification | None:
    if kind == "attention_consequence":
        key = f"attention-consequence:{finding.source_type}:{finding.source_id}"
    else:
        _scheduled, label = await _digest_schedule(session, owner_user_id, settings)
        key = f"attention-digest:{owner_user_id}:{label}"
    return (
        await session.execute(
            select(Notification).where(Notification.idempotency_key == key)
        )
    ).scalars().first()


async def _proactive_created_today(session: AsyncSession, owner_user_id: uuid.UUID) -> int:
    """Count proactive creations in the owner's current personal day."""
    from sqlalchemy import func

    from app.models.ownership import AgentAuditEvent

    profile = await _profile(session, owner_user_id)
    # Cap window is the personal day when anchored (wake-to-wake), else
    # the legacy owner-local calendar day (boundary 00:00 = same thing).
    from app.services.personal_day import anchor_config, resolve_personal_day

    personal = resolve_personal_day(
        _now(), profile.timezone if profile else "UTC",
        anchor_config(profile.data if profile else None),
    )
    start_utc, end_utc = personal.start_utc, personal.end_utc
    count = (
        await session.execute(
            select(func.count()).select_from(AgentAuditEvent).where(
                AgentAuditEvent.owner_user_id == owner_user_id,
                AgentAuditEvent.action == "proactive_created",
                AgentAuditEvent.created_at >= start_utc,
                AgentAuditEvent.created_at < end_utc,
            )
        )
    ).scalar_one()
    return int(count)


async def surface_claim_consequence(
    session: AsyncSession,
    claim: MemoryClaim,
) -> Notification | None:
    """Surface a correction that was already applied to a canonical target."""
    if not claim.data.get("correction_applied"):
        return None
    if claim.invalidated_at is not None or claim.reconciliation_status in {
        "superseded",
        "rejected",
    }:
        return None
    if claim.extractor == "inference" and (
        claim.reconciliation_status != "accepted"
        or (claim.data or {}).get("sensitive_category")
    ):
        return None
    verified = claim.authority_class == "direct_user" and not claim.data.get("attribution")
    consequential = (
        str(claim.data.get("consequence") or "none") in {"medium", "high"}
        or claim.canonical_target_type == "commitment"
    )
    title = str(
        claim.data.get("commitment_title")
        or (claim.value or {}).get("title")
        or claim.data.get("statement")
        or "Memory updated"
    )
    return await surface_discovery(
        session,
        owner_user_id=claim.owner_user_id,
        finding=AttentionFinding(
            title=f"LifeLog updated: {title}",
            summary=claim.data.get("statement"),
            source_type="memory_claim",
            source_id=claim.id,
            consequential=consequential,
            verified=verified,
            confidence=float(claim.conclusion_confidence or claim.quality_score or 0.0),
            payload={
                "claim_id": str(claim.id),
                "prior_claim_id": claim.data.get("prior_claim_id"),
                "commitment_id": (
                    str(claim.canonical_target_id)
                    if claim.canonical_target_type == "commitment"
                    else None
                ),
                "reason": "verified_consequential_correction",
            },
        ),
    )


async def surface_claim_conflict(
    session: AsyncSession,
    claim: MemoryClaim,
    *,
    review_item_id: uuid.UUID | None = None,
) -> Notification | None:
    """Put an unresolved conflict in the digest if the owner requested one."""
    if claim.extractor == "inference" and (
        claim.reconciliation_status != "accepted"
        or (claim.data or {}).get("sensitive_category")
    ):
        return None
    return await surface_discovery(
        session,
        owner_user_id=claim.owner_user_id,
        finding=AttentionFinding(
            title="Conflicting memory needs review",
            summary=claim.data.get("statement"),
            source_type="memory_claim",
            source_id=claim.id,
            consequential=claim.kind in {"commitment", "measurement"},
            verified=False,
            confidence=float(claim.conclusion_confidence or claim.quality_score or 0.0),
            payload={
                "claim_id": str(claim.id),
                "review_item_id": str(review_item_id) if review_item_id else None,
                "reason": "unresolved_conflict",
            },
        ),
    )


async def remove_attention_sources(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    claim_ids: set[uuid.UUID],
) -> None:
    """Remove erased claims from pending digests and consequence notices."""
    if not claim_ids:
        return
    doomed = {str(claim_id) for claim_id in claim_ids}
    notifications = list(
        (
            await session.execute(
                select(Notification).where(
                    Notification.owner_user_id == owner_user_id,
                    Notification.kind.in_(["memory_digest", "attention_consequence"]),
                )
            )
        ).scalars().all()
    )
    for notification in notifications:
        payload = dict(notification.payload or {})
        if notification.kind == "attention_consequence":
            if str(payload.get("source_id")) in doomed:
                notification.status = "cancelled"
                notification.title = "Cancelled memory notification"
                notification.body = None
                notification.payload = {}
                session.add(notification)
            continue
        items = [
            item
            for item in (payload.get("items") or [])
            if not (
                item.get("source_type") == "memory_claim"
                and str(item.get("source_id")) in doomed
            )
        ]
        if not items:
            if notification.status == "pending":
                notification.status = "cancelled"
            notification.payload = {**payload, "items": []}
            notification.body = "No quiet updates remain."
        else:
            notification.payload = {**payload, "items": items}
            notification.body = f"{len(items)} quiet update(s) from your memory."
        session.add(notification)
    await session.flush()


async def _source_visible(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    source_type: str,
    source_id: uuid.UUID,
) -> bool:
    claim: MemoryClaim | None = None
    reading: MemoryReading | None = None
    if source_type == "memory_claim":
        claim = await session.get(MemoryClaim, source_id)
        if claim is None or claim.owner_user_id != owner_user_id:
            return False
        if claim.invalidated_at is not None or claim.reconciliation_status in {
            "superseded",
            "rejected",
        }:
            return False
        if claim.data.get("source_type") == "conversation_turn":
            turn_id = claim.data.get("source_id")
            try:
                turn = await session.get(ConversationTurn, uuid.UUID(str(turn_id)))
            except (TypeError, ValueError):
                return False
            if turn is None:
                return False
            if turn.retracted_at is not None:
                return False
            conversation = await session.get(Conversation, turn.conversation_id)
            if conversation is None or conversation.owner_user_id != owner_user_id:
                return False
            if conversation.memory_mode != "contribute":
                return False
            policy = (
                await session.execute(
                    select(MemoryPolicy).where(
                        MemoryPolicy.user_id == owner_user_id,
                        MemoryPolicy.target_type == "memory_claim",
                        MemoryPolicy.target_id == claim.id,
                    )
                )
            ).scalars().first()
            if policy is not None and policy.visibility == "private":
                return False
    elif source_type == "memory_reading":
        reading = await session.get(MemoryReading, source_id)
        if reading is None or reading.owner_user_id != owner_user_id:
            return False
    else:
        return True
    target_type = "memory_claim" if claim is not None else "memory_reading"
    target_id = claim.id if claim is not None else reading.id if reading is not None else None
    if target_id is None:
        return False
    policy = (
        await session.execute(
            select(MemoryPolicy).where(
                MemoryPolicy.user_id == owner_user_id,
                MemoryPolicy.target_type == target_type,
                MemoryPolicy.target_id == target_id,
            )
        )
    ).scalars().first()
    return policy is None or policy.visibility != "private"



def _enriched_payload(finding: AttentionFinding, *, tier: str) -> dict:
    """Payload with why-now/priority/topic/label, whoever the caller was."""
    payload = dict(finding.payload)
    why_now = payload.get("why_now") or build_why_now(finding, tier=tier)
    if why_now is not None:
        payload.setdefault("why_now", why_now)
        payload.setdefault("expires_at", why_now.get("expires_at"))
    payload.setdefault("priority", finding.resolved_priority)
    payload.setdefault("topic_key", finding.resolved_topic_key)
    payload.setdefault("label", None)
    return payload


def _push_body(finding: AttentionFinding) -> str | None:
    """§5.2 push body: summary plus the spoken why-now clause."""
    why_now = (finding.payload or {}).get("why_now") or build_why_now(finding, tier="T3")
    spoken = str((why_now or {}).get("spoken") or "").strip()
    summary = (finding.summary or "").strip()
    if spoken and summary:
        return f"{summary} Why now: {spoken}."
    if spoken:
        return f"Why now: {spoken}."
    return finding.summary


async def _interrupt_notification(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    finding: AttentionFinding,
) -> Notification:
    idempotency_key = f"attention-consequence:{finding.source_type}:{finding.source_id}"
    existing = (
        await session.execute(
            select(Notification).where(Notification.idempotency_key == idempotency_key)
        )
    ).scalars().first()
    if existing is not None:
        return existing
    profile = await _profile(session, owner_user_id)
    scheduled = _respect_quiet_hours(
        _now(),
        timezone_name=profile.timezone if profile else "UTC",
        quiet_hours=profile.quiet_hours if profile else {},
    )
    from app.services.personal_day import anchor_config, shift_out_of_sleep

    scheduled, _reason = shift_out_of_sleep(
        scheduled, profile.timezone if profile else "UTC",
        anchor_config(profile.data if profile else None),
    )
    notification = Notification(
        owner_user_id=owner_user_id,
        kind="attention_consequence",
        idempotency_key=idempotency_key,
        throttle_key=f"attention:{finding.source_type}:{finding.source_id}",
        channel="local",
        title=finding.title[:500],
        body=_push_body(finding),
        scheduled_for=scheduled,
        deep_link="lifelog://inbox",
        payload={**_enriched_payload(finding, tier="T3"),
                 "source_type": finding.source_type, "source_id": str(finding.source_id)},
    )
    session.add(notification)
    await session.flush()
    return notification


async def _digest_notification(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    settings: AttentionSettings,
    finding: AttentionFinding,
) -> Notification:
    scheduled, label = await _digest_schedule(session, owner_user_id, settings)
    idempotency_key = f"attention-digest:{owner_user_id}:{label}"
    existing = (
        await session.execute(
            select(Notification).where(Notification.idempotency_key == idempotency_key)
        )
    ).scalars().first()
    item = {
        "source_type": finding.source_type,
        "source_id": str(finding.source_id),
        "title": finding.title,
        "summary": finding.summary,
        "consequential": finding.consequential,
        "verified": finding.verified,
        "confidence": finding.confidence,
        **_enriched_payload(finding, tier="T2"),
    }
    if existing is None:
        existing = Notification(
            owner_user_id=owner_user_id,
            kind="memory_digest",
            idempotency_key=idempotency_key,
            throttle_key=f"attention-digest:{owner_user_id}",
            channel="local",
            title="Memory digest",
            body="Quiet updates from your memory.",
            scheduled_for=scheduled,
            deep_link="lifelog://inbox",
            payload={"items": [item], "label": None,
                     "priority": item.get("priority"),
                     "why_now": item.get("why_now"),
                     "expires_at": item.get("expires_at")},
        )
        session.add(existing)
        await session.flush()
        return existing
    # A retry must never resurrect a delivered or explicitly dismissed digest.
    if existing.status != "pending":
        return existing
    items = list((existing.payload or {}).get("items") or [])
    if not any(
        value.get("source_type") == finding.source_type
        and value.get("source_id") == str(finding.source_id)
        for value in items
    ):
        items.append(item)
    existing.payload = {**(existing.payload or {}), "items": items}
    existing.body = f"{len(items)} quiet update(s) from your memory."
    session.add(existing)
    await session.flush()
    return existing


async def _profile(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
) -> PlanningProfile | None:
    return (
        await session.execute(
            select(PlanningProfile).where(PlanningProfile.owner_user_id == owner_user_id)
        )
    ).scalars().first()


def _respect_quiet_hours(
    scheduled: datetime,
    *,
    timezone_name: str,
    quiet_hours: dict[str, str],
) -> datetime:
    from app.services.notifications import _after_quiet_hours

    return _after_quiet_hours(
        scheduled,
        timezone_name=timezone_name,
        quiet_hours=quiet_hours,
    )
