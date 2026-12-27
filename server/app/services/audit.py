"""Queryable, content-free audit for proactive actions and agent writes."""

import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.ownership import AgentAuditEvent


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def record_audit(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    actor_type: str,
    action: str,
    actor_id: str | uuid.UUID | None = None,
    target_type: str | None = None,
    target_id: str | uuid.UUID | None = None,
    evidence_type: str | None = None,
    evidence_id: str | uuid.UUID | None = None,
    detail: dict | None = None,
) -> AgentAuditEvent:
    """Append one audit row. ``detail`` must stay content-free (counts/hashes)."""
    detail = dict(detail or {})
    if action == "model_egress":
        # EN: every egress row names its kind at write time, whoever
        # the writer is -- remote vs local vs sim/test stand-in vs
        # legacy unknown. Derived from provider/remote, never from
        # a caller-supplied kind that could understate egress.
        from app.services.egress_ledger import egress_kind_for

        detail["egress_kind"] = egress_kind_for(
            detail.get("provider"), detail.get("remote"))
    event = AgentAuditEvent(
        owner_user_id=owner_user_id,
        actor_type=actor_type,
        actor_id=str(actor_id) if actor_id is not None else None,
        action=action,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        evidence_type=evidence_type,
        evidence_id=str(evidence_id) if evidence_id is not None else None,
        detail=detail,
    )
    session.add(event)
    await session.flush()
    return event


async def list_audit(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    action: str | None = None,
    limit: int = 100,
) -> list[AgentAuditEvent]:
    stmt = (
        select(AgentAuditEvent)
        .where(AgentAuditEvent.owner_user_id == owner_user_id)
        .order_by(col(AgentAuditEvent.created_at).desc())
        .limit(max(1, min(limit, 500)))
    )
    if action:
        stmt = stmt.where(AgentAuditEvent.action == action)
    return list((await session.execute(stmt)).scalars())


def audit_payload(event: AgentAuditEvent) -> dict:
    return {
        "id": str(event.id),
        "actor_type": event.actor_type,
        "actor_id": event.actor_id,
        "action": event.action,
        "target_type": event.target_type,
        "target_id": event.target_id,
        "evidence_type": event.evidence_type,
        "evidence_id": event.evidence_id,
        "detail": event.detail or {},
        "revoked_at": event.revoked_at.isoformat() if event.revoked_at else None,
        "created_at": event.created_at.isoformat(),
    }
