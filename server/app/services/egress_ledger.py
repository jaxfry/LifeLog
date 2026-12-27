"""Owner-visible egress ledger: writer + summary (CE R10-1, CN).

The model lanes (BF/BU/BQ/BN) already write a content-free
``model_egress`` audit row BEFORE each call. CN closes the legacy gap
CE named: the shared legacy choke points -- ``call_llm`` (note
reading, OCR/vision, summaries, timelines, recaps, ask checks),
embeddings, transcription, and the pydantic-ai ``AccountedModel``
wrapper (incremental interpretation, interactive assistant, memory
synthesis) -- now write the same packet-ledger row (purpose/provider/
model/remote/bytes/items/SHA-256 of the exact payload) BEFORE each
provider attempt, fallback attempts included. AIUsage remains the
after-the-call cost record; it is no longer the only record.

No payload text is ever stored or returned: the writer below accepts
only counts and a payload to hash (never a free-form detail dict, so
a caller cannot smuggle content or a key into the ledger), and the
summary re-whitelists detail keys on the way out.
"""

import hashlib
import uuid
from collections import Counter
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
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
    # CN legacy packet ledger: counts + operation name, same rule.
    "role", "message_count", "document_count", "operation",
)

_COVERAGE = {
    "packet_ledgered": [
        "nightly_inference", "obligation_extraction", "stakes_gate",
        "brief_phrasing", "ask_pipeline",
        # CN: legacy paths, ledgered at their shared choke points
        # before each provider attempt (fallbacks included).
        "legacy_interpretation", "legacy_embedding",
        "legacy_transcription", "incremental_interpretation",
        "interactive_assistant", "longitudinal_synthesis",
    ],
    "usage_accounted_only": (
        "AIUsage rows from before packet ledgering (and any call made "
        "with no owner or no database session, which cannot be "
        "owner-ledgered) are recorded after the call with "
        "provider/model/tokens only, without a pre-egress packet "
        "hash; their totals are included below, but exact-payload "
        "audit does not cover those rows"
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

_LOCAL_PROVIDERS = frozenset({"fake", "stub", "test", "local"})
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def is_remote_endpoint(
        api_base: str | None, provider: str | None = None) -> bool:
    """Remote unless provably local. Unknown endpoint = remote.

    A loopback/LAN-name base URL is local; a known test/fake provider
    is local; everything else -- including a provider with no base
    URL recorded (LiteLLM/Gemini defaults) -- counts as leaving the
    machine. Fail toward overstating egress, never understating it.
    """
    if (provider or "").casefold() in _LOCAL_PROVIDERS:
        return False
    host = urlparse(api_base).hostname if api_base else None
    if host is None:
        return True
    host = host.casefold()
    return not (
        host in _LOCAL_HOSTS or host.endswith(".local")
        or host.startswith("127."))


async def record_model_egress(
    session: AsyncSession | None,
    owner_user_id: uuid.UUID | None,
    *,
    purpose: str,
    provider: str | None,
    model: str | None,
    remote: bool,
    payload: bytes | None = None,
    packet_hash: str | None = None,
    payload_bytes: int | None = None,
    evidence_items: int | None = None,
    role: str | None = None,
    operation: str | None = None,
    message_count: int | None = None,
    document_count: int | None = None,
) -> bool:
    """Write the pre-egress packet-ledger row. Content-free by type.

    ``payload`` is hashed and measured, never stored. There is no
    detail-dict parameter on purpose: counts/hashes only, so no
    caller can put note text or key material in the ledger. Returns
    False (and writes nothing) when there is no session/owner to
    ledger against -- callers surface that in ``coverage`` rather
    than pretending the call was recorded. Flushes so the row exists
    before the provider call within the caller's transaction, the
    same contract the model lanes already use.
    """
    if session is None or owner_user_id is None:
        return False
    detail: dict[str, Any] = {
        "purpose": purpose,
        "provider": provider or "unknown",
        "model": model or "unknown",
        "remote": bool(remote),
    }
    if payload is not None:
        detail["packet_hash"] = hashlib.sha256(payload).hexdigest()
        detail["payload_bytes"] = len(payload)
    elif packet_hash is not None:
        # Pre-hashed by the caller (e.g. streamed audio file).
        detail["packet_hash"] = packet_hash
        if payload_bytes is not None:
            detail["payload_bytes"] = int(payload_bytes)
    if evidence_items is not None:
        detail["evidence_items"] = int(evidence_items)
    if role is not None:
        detail["role"] = role
    if operation is not None:
        detail["operation"] = operation
    if message_count is not None:
        detail["message_count"] = int(message_count)
    if document_count is not None:
        detail["document_count"] = int(document_count)
    row = AgentAuditEvent(
        owner_user_id=owner_user_id, actor_type="system",
        action="model_egress", target_type=purpose[:80],
        detail=detail)
    bind = getattr(session, "bind", None)
    if isinstance(bind, AsyncEngine):
        factory = async_sessionmaker(bind, class_=AsyncSession,
                                     expire_on_commit=False)
        try:
            async with factory() as ledger_session:
                if bind.dialect.name == "sqlite":
                    # DN: if the caller already holds an uncommitted
                    # write transaction this commit can never win; the
                    # 5s default busy_timeout just stalls every model
                    # call before the fallback below. Fail fast instead.
                    # When the caller holds no write lock the side
                    # commit still succeeds independently -- that matters:
                    # flushing in the caller's transaction instead would
                    # hold SQLite's write lock across the provider call
                    # and deadlock concurrent writers (c2 rescope hook).
                    await ledger_session.execute(
                        text("PRAGMA busy_timeout = 100"))
                ledger_session.add(row)
                await ledger_session.commit()
            return True
        except OperationalError as exc:
            # SQLite single-writer: the caller already holds an
            # uncommitted write transaction (e.g. budget reservation),
            # so the side session cannot write yet. Fall back to the
            # caller's transaction -- ordering (row before egress)
            # still holds; only the lock-holding window returns, on
            # SQLite only. Any other ledger failure still blocks.
            if "locked" not in str(exc).casefold():
                raise
    session.add(row)
    await session.flush()
    return True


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
    remote_bytes = 0
    last_remote_at = None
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
            remote_bytes += int(detail.get("payload_bytes") or 0)
            # Rows are newest-first: first remote row is the latest.
            if last_remote_at is None:
                last_remote_at = row.created_at.isoformat()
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
        "remote_payload_bytes": remote_bytes,
        "last_remote_egress_at": last_remote_at,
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
