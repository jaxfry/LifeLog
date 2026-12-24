"""One bounded proactive action per day, behind a flag, with audit.

The assistant may initiate; it may not spam. The bound is enforced by
checking today's audit entries before acting.
"""

import os
import uuid
from datetime import UTC, datetime, time, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.agent_first import AgentAuditEntry
from app.models.files import Notification
from app.services.brief import compile_brief
from app.services.client_tokens import audit
from app.services.homework import deliver_due_notifications


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def proactive_enabled() -> bool:
    return os.environ.get("LIFELOG_PROACTIVE_ENABLED", "").casefold() in ("1", "true", "yes")


async def run_daily_proactive(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    now: datetime | None = None,
    enabled: bool | None = None,
) -> dict:
    now = now or _utcnow()
    if enabled is None:
        enabled = proactive_enabled()
    if not enabled:
        return {"acted": False, "reason": "disabled"}
    day_start = datetime.combine(now.date(), time.min)
    already = (
        await session.execute(
            select(AgentAuditEntry).where(
                AgentAuditEntry.user_id == user_id,
                AgentAuditEntry.actor == "proactive",
                AgentAuditEntry.action == "proactive.daily",
                AgentAuditEntry.created_at >= day_start,
                AgentAuditEntry.created_at < day_start + timedelta(days=1),
            )
        )
    ).scalars().first()
    if already is not None:
        return {"acted": False, "reason": "already_acted_today"}
    brief = await compile_brief(session, user_id=user_id, moment="wake", now=now)
    delivered = await deliver_due_notifications(session, user_id=user_id, now=now)
    action = "brief_compiled"
    if brief["due_soon"]:
        top = brief["due_soon"][0]
        note = Notification(
            owner_user_id=user_id, channel="in_app",
            title=f"Today: {top['title']}",
            body=f"Due {top['due_at']} {top['citation']}",
            scheduled_for=now, status="delivered", delivered_at=now, attempts=1,
            payload={"type": "proactive_daily", "citation": top["citation"]},
        )
        session.add(note)
        action = "due_nudge"
    await audit(
        session, user_id=user_id, actor="proactive", action="proactive.daily",
        detail={"action": action, "due_count": brief["ambient"]["due_count"],
                "delivered_notifications": len(delivered),
                "brief_tokens": brief["estimated_tokens"]},
    )
    await session.flush()
    return {"acted": True, "action": action, "brief": brief}
