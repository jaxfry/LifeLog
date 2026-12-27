"""Owner-visible egress ledger summary (CE, R10 blocker 1).

The model lanes (BF/BU/BQ/BN) already write a content-free
``model_egress`` audit row BEFORE each call. What was missing is a
surface a privacy-maximalist owner can actually audit: totals by
purpose/provider/model, remote vs local, bytes/items/exclusions,
withheld and queued counts, and the most recent rows -- plus an honest
``coverage`` statement naming which egress paths are packet-ledgered
and which are only usage-accounted (legacy interpretation via
AIUsage), so the gap is visible rather than implied away.

No payload text is ever returned: audit detail is counts/hashes by
construction, and this module re-whitelists detail keys on the way out
so a future lane cannot leak content through the ledger surface.
"""

import uuid
from collections import Counter
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.accounting import AIUsage
from app.models.ownership import AgentAuditEvent

# Detail keys safe to surface. Anything else a lane recorded stays in
# the DB row and out of this response.
_SAFE_DETAIL_KEYS = (
    "purpose", "provider", "model", "remote", "prompt_version",
    "prompt_hash", "packet_hash", "payload_bytes", "evidence_items",
    "candidates", "merge_pairs", "excluded", "scope_subject_id",
    "reason", "retry_after",
    # I15 CCxCE: count-only keys CC brief-phrasing records; dropping
    # them hid sensitive-title skips from the ledger surface.
    "admitted", "skipped_sensitive", "lines", "rejected",
)

_COVERAGE = {
    "packet_ledgered": [
        "nightly_inference", "obligation_extraction", "stakes_gate",
        "brief_phrasing", "ask_pipeline",
    ],
    "usage_accounted_only": (
        "legacy interpretation/embedding/chat calls are recorded as "
        "AIUsage rows (provider/model/tokens) after the call, without "
        "a pre-egress packet hash; totals below include them, but "
        "exact-payload audit does not cover that path yet"
    ),
    "not_covered": (
        "connector pollers talk to their own providers with the "
        "owner's source credentials (that traffic is the source "
        "itself, not LifeLog egress); provider-side retention of "
        "anything already sent is governed by the provider; "
        "APNs alert pushes (CH, off unless configured) carry the "
        "notification title/body to Apple and are ledgered in the "
        "reminder delivery ledger, not this model-egress ledger"
    ),
}


def _safe_detail(detail: dict | None) -> dict[str, Any]:
    detail = detail or {}
    return {k: detail[k] for k in _SAFE_DETAIL_KEYS if k in detail}


async def egress_summary(
    session: AsyncSession, owner_user_id: uuid.UUID, *, limit: int = 50,
) -> dict[str, Any]:
    """Aggregate the owner's egress ledger. Content-free throughout."""
    limit = max(1, min(limit, 200))
    rows = list((await session.execute(
        select(AgentAuditEvent)
        .where(
            AgentAuditEvent.owner_user_id == owner_user_id,
            col(AgentAuditEvent.action).in_(
                ["model_egress", "model_withheld", "model_queue"]),
        )
        .order_by(col(AgentAuditEvent.created_at).desc())
    )).scalars())

    egress = [r for r in rows if r.action == "model_egress"]
    by_purpose: Counter = Counter()
    by_provider: Counter = Counter()
    remote_calls = 0
    total_bytes = 0
    total_items = 0
    excluded_totals: Counter = Counter()
    for row in egress:
        detail = row.detail or {}
        by_purpose[str(detail.get("purpose") or "unknown")] += 1
        by_provider[
            f"{detail.get('provider') or 'unknown'}:"
            f"{detail.get('model') or 'unknown'}"
        ] += 1
        if detail.get("remote"):
            remote_calls += 1
        total_bytes += int(detail.get("payload_bytes") or 0)
        total_items += int(detail.get("evidence_items") or 0)
        excluded = detail.get("excluded") or {}
        if isinstance(excluded, dict):
            for key, value in excluded.items():
                try:
                    excluded_totals[str(key)] += int(value)
                except (TypeError, ValueError):
                    continue
        # I15 CCxCE: CC sensitive-title phrasing skips are
        # excluded-before-egress too, under their own name.
        if isinstance(detail.get("skipped_sensitive"), int) \
                and detail["skipped_sensitive"]:
            excluded_totals["sensitive_title"] += \
                int(detail["skipped_sensitive"])

    usage_rows = list((await session.execute(
        select(AIUsage).where(AIUsage.owner_user_id == owner_user_id)
    )).scalars())
    usage_by_operation: Counter = Counter()
    usage_tokens = 0
    for usage in usage_rows:
        usage_by_operation[str(usage.operation or "unknown")] += 1
        usage_tokens += int(usage.input_tokens or 0)

    return {
        "ledger_calls": len(egress),
        "remote_calls": remote_calls,
        "local_calls": len(egress) - remote_calls,
        "payload_bytes": total_bytes,
        "evidence_items": total_items,
        "by_purpose": dict(by_purpose),
        "by_provider_model": dict(by_provider),
        "excluded_before_egress": dict(excluded_totals),
        "withheld_calls": sum(
            1 for r in rows if r.action == "model_withheld"),
        "queued_calls": sum(1 for r in rows if r.action == "model_queue"),
        "last_egress_at": (
            egress[0].created_at.isoformat() if egress else None),
        "usage_accounted": {
            "calls": len(usage_rows),
            "input_tokens": usage_tokens,
            "by_operation": dict(usage_by_operation),
        },
        "coverage": _COVERAGE,
        "recent": [
            {
                "action": row.action,
                "target_type": row.target_type,
                "created_at": row.created_at.isoformat(),
                "detail": _safe_detail(row.detail),
            }
            for row in rows[:limit]
        ],
    }
