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
    """Turn one passive finding into an interruption, a digest item, or nothing."""
    settings = await get_attention_settings(session, owner_user_id)
    if settings.level == AttentionLevel.OFF.value:
        return None
    if not await _source_visible(
        session,
        owner_user_id=owner_user_id,
        source_type=finding.source_type,
        source_id=finding.source_id,
    ):
        return None
    if settings.level == AttentionLevel.INTERRUPT_FOR_CONSEQUENCES.value:
        if not (
            finding.consequential
            and finding.verified
            and finding.confidence >= MINIMUM_INTERRUPT_CONFIDENCE
        ):
            return None
        kind = "attention_consequence"
    elif settings.level == AttentionLevel.DIGEST.value:
        kind = "memory_digest"
    else:
        return None

    # Hard proactive bound: at most ``proactive_daily_cap`` NEW proactive
    # notifications per owner-local day (default 1). Appending to today's
    # existing digest / returning an idempotent interrupt is not a new action.
    from app.services.audit import record_audit

    existing = await _existing_proactive(session, owner_user_id, settings, kind, finding)
    if existing is None and await _proactive_created_today(session, owner_user_id) >= (
        settings.proactive_daily_cap
    ):
        await record_audit(
            session, owner_user_id=owner_user_id, actor_type="proactive",
            action="proactive_suppressed",
            evidence_type=finding.source_type, evidence_id=finding.source_id,
            detail={"kind": kind, "cap": settings.proactive_daily_cap},
        )
        return None
    if kind == "attention_consequence":
        notification = await _interrupt_notification(session, owner_user_id, finding)
    else:
        notification = await _digest_notification(session, owner_user_id, settings, finding)
    created = existing is None
    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="proactive",
        action="proactive_created" if created else "proactive_appended",
        target_type="notification", target_id=notification.id,
        evidence_type=finding.source_type, evidence_id=finding.source_id,
        detail={"kind": kind, "cap": settings.proactive_daily_cap},
    )
    return notification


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
        body=finding.summary,
        scheduled_for=scheduled,
        deep_link="lifelog://inbox",
        payload={**finding.payload, "source_type": finding.source_type, "source_id": str(finding.source_id)},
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
        **finding.payload,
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
            payload={"items": [item]},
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
    existing.payload = {"items": items}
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
