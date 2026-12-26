"""Dry-run inference rules: disabled -> dry_run -> ratify-enable.

Lifecycle invariants, enforced here (not by prompt or UI):
- A proposed rule starts ``disabled`` and evaluates to a no-op.
- Only the owner moves it to ``dry_run``; dry-run evaluations record
  would-fire hits and have *no* side effects.
- Only the owner ratifies it to ``enabled``, and only from ``dry_run``
  after at least one dry-run evaluation -- the dry-run step cannot be
  skipped, and a model/client grant can never call these transitions
  (they require the owner's user id and are not MCP tools).
- Even enabled, firing only stages a pending Inbox proposal; the owner
  still confirms the concrete action. Rules expire; expired rules do
  not fire.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.context import ReviewItem
from app.models.inference_rules import InferenceRule

VALID_STREAMS = ("captures", "commitments", "timeline", "user_context", "evidence", "brief")
DRY_RUN_LOG_CAP = 50


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def propose_rule(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    name: str,
    evidence: str,
    condition: dict[str, Any],
    effect: dict[str, Any],
    expires_in_days: int | None = 90,
) -> InferenceRule:
    """Record an inferred rule proposal. Always starts disabled."""
    if not name.strip() or not evidence.strip():
        raise ValueError("A rule proposal needs a name and the evidence for it.")
    stream = str(condition.get("stream") or "captures")
    if stream not in VALID_STREAMS:
        raise ValueError(f"condition.stream must be one of {VALID_STREAMS}.")
    if not str(effect.get("action_type") or "").strip():
        raise ValueError("effect.action_type is required.")
    now = _utcnow()
    rule = InferenceRule(
        owner_user_id=owner_user_id,
        name=name.strip()[:160],
        evidence=evidence.strip(),
        condition=dict(condition),
        effect=dict(effect),
        state="disabled",
        expires_at=now + timedelta(days=expires_in_days) if expires_in_days else None,
        created_at=now,
        updated_at=now,
    )
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return rule


async def _owned_rule(
    session: AsyncSession, owner_user_id: uuid.UUID, rule_id: uuid.UUID
) -> InferenceRule:
    rule = await session.scalar(
        select(InferenceRule).where(
            InferenceRule.id == rule_id,
            InferenceRule.owner_user_id == owner_user_id,
        )
    )
    if rule is None:
        raise ValueError("Inference rule not found for this owner.")
    return rule


async def list_rules(session: AsyncSession, owner_user_id: uuid.UUID) -> list[InferenceRule]:
    return list(
        (
            await session.execute(
                select(InferenceRule)
                .where(InferenceRule.owner_user_id == owner_user_id)
                .order_by(InferenceRule.created_at.desc())
            )
        ).scalars()
    )


async def start_dry_run(
    session: AsyncSession, *, owner_user_id: uuid.UUID, rule_id: uuid.UUID
) -> InferenceRule:
    rule = await _owned_rule(session, owner_user_id, rule_id)
    if rule.state not in {"disabled", "dry_run"}:
        raise ValueError(f"Cannot start dry-run from state {rule.state!r}.")
    rule.state = "dry_run"
    rule.updated_at = _utcnow()
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return rule


async def ratify_enable(
    session: AsyncSession, *, owner_user_id: uuid.UUID, rule_id: uuid.UUID
) -> InferenceRule:
    """Owner ratification. The only path to enabled; dry-run is mandatory."""
    rule = await _owned_rule(session, owner_user_id, rule_id)
    if rule.state != "dry_run":
        raise ValueError(
            f"Rule must pass through dry_run before ratification (state is {rule.state!r})."
        )
    if rule.dry_run_evaluations < 1:
        raise ValueError("Rule needs at least one dry-run evaluation before ratification.")
    if rule.expires_at is not None and rule.expires_at <= _utcnow():
        raise ValueError("Rule has expired; re-propose it instead of ratifying.")
    rule.state = "enabled"
    rule.ratified_at = _utcnow()
    rule.updated_at = rule.ratified_at
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return rule


async def disable_rule(
    session: AsyncSession, *, owner_user_id: uuid.UUID, rule_id: uuid.UUID
) -> InferenceRule:
    rule = await _owned_rule(session, owner_user_id, rule_id)
    rule.state = "disabled"
    rule.updated_at = _utcnow()
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return rule


async def reject_rule(
    session: AsyncSession, *, owner_user_id: uuid.UUID, rule_id: uuid.UUID
) -> InferenceRule:
    rule = await _owned_rule(session, owner_user_id, rule_id)
    rule.state = "rejected"
    rule.updated_at = _utcnow()
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return rule


def _matches(rule: InferenceRule, event: dict[str, Any]) -> bool:
    condition = rule.condition or {}
    if str(condition.get("stream") or "captures") != str(event.get("stream") or "captures"):
        return False
    needle = str(condition.get("contains") or "").strip().casefold()
    if needle and needle not in str(event.get("text") or "").casefold():
        return False
    area_id = condition.get("area_id")
    return not (area_id and str(event.get("area_id") or "") != str(area_id))


async def evaluate_rule(
    session: AsyncSession, rule: InferenceRule, event: dict[str, Any]
) -> dict[str, Any]:
    """Evaluate one event. Disabled/rejected/expired: no-op, no record.
    Dry-run: record would-fire, no side effect. Enabled: stage a pending
    Inbox proposal (owner still confirms the concrete action)."""
    now = _utcnow()
    if rule.state in {"disabled", "rejected"}:
        return {"fired": False, "state": rule.state, "reason": "rule not active"}
    if rule.expires_at is not None and rule.expires_at <= now:
        return {"fired": False, "state": rule.state, "reason": "rule expired"}
    matched = _matches(rule, event)
    rule.last_evaluated_at = now
    rule.updated_at = now
    if rule.state == "dry_run":
        rule.dry_run_evaluations += 1
        if matched:
            rule.dry_run_hits += 1
            log = list(rule.dry_run_log or [])
            log.append(
                {
                    "at": now.isoformat(),
                    "stream": event.get("stream"),
                    "text_excerpt": str(event.get("text") or "")[:200],
                    "would_stage": rule.effect,
                }
            )
            rule.dry_run_log = log[-DRY_RUN_LOG_CAP:]
        session.add(rule)
        await session.commit()
        return {"fired": False, "state": "dry_run", "would_fire": matched}
    # enabled
    if not matched:
        session.add(rule)
        await session.commit()
        return {"fired": False, "state": "enabled", "would_fire": False}
    summary = str(
        rule.effect.get("summary_template") or f"Rule {rule.name!r} matched new evidence."
    )[:1000]
    item = ReviewItem(
        user_id=rule.owner_user_id,
        kind="proposed_action",
        source_type="inference_rule",
        source_id=uuid.uuid4(),
        title=summary[:200],
        summary=summary,
        payload={
            "rule_id": str(rule.id),
            "rule_name": rule.name,
            "action": {"type": rule.effect.get("action_type"), **{
                k: v for k, v in rule.effect.items()
                if k not in {"action_type", "summary_template"}
            }},
            "event_excerpt": str(event.get("text") or "")[:500],
        },
        status="pending",
    )
    session.add(item)
    session.add(rule)
    await session.commit()
    await session.refresh(item)
    return {"fired": True, "state": "enabled", "review_item_id": str(item.id)}
