"""Owner-visible egress ledger: writer + summary (CE R10-1, CN, DL).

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

DL promise, stated exactly: text that the sensitive screen detects
in a category goes to a *remote* model only under explicit
per-category consent -- derived packets and legacy raw text alike,
screened at their choke points before egress, with a local/template
fallback or a ``model_withheld`` ledger row when consent is absent.
The screen is a lexicon floor, not a proof of absence: a row says
``sensitive_screening=consent_checked`` and lists detected
categories, never "clean". EH: media that cannot be screened before
egress (audio transcription, image/file vision) is no longer merely
ledgered ``unscreenable_media`` and sent -- it is local-only unless
every sensitive category is consented (unscreened media could
contain any category, so partial consent cannot clear it), with a
``model_withheld`` row naming the off categories and the reason
when a remote attempt is skipped. Consented/local media egress
rows carry the same owner-visible reason.

No payload text is ever stored or returned: the writer below accepts
only counts and a payload to hash (never a free-form detail dict, so
a caller cannot smuggle content or a key into the ledger), and the
summary re-whitelists detail keys on the way out.
"""

import hashlib
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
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
    "purpose", "provider", "model", "remote", "egress_kind",
    "prompt_version",
    "prompt_hash", "packet_hash", "payload_bytes", "evidence_items",
    "candidates", "merge_pairs", "excluded", "scope_subject_id",
    "reason", "retry_after",
    # I15 CCxCE: count-only keys CC brief-phrasing records; dropping
    # them hid sensitive-title skips from the ledger surface.
    "admitted", "skipped_sensitive", "lines", "rejected",
    # CN legacy packet ledger: counts + operation name, same rule.
    "role", "message_count", "document_count", "operation", "batch_size",
    # DL: screening verdict (categories are owner-visible labels,
    # never content) + fallback name on withheld rows.
    "sensitive_screening", "sensitive_categories", "fallback",
    # EB: aggregated withheld accounting (count + owner-visible reason,
    # never content).
    "aggregated_count", "excluded_items", "withheld_reason",
    # EH: media kind + owner-visible egress/withheld reason.
    "media_kind", "egress_reason",
)

# EG: the ledger actions that make up the owner-visible egress record.
# Account export carries exactly these rows (detail re-whitelisted via
# safe_egress_detail) so exit/restore cannot erase the audit history
# of what left the machine; import replays them under the same rules.
EGRESS_LEDGER_ACTIONS = ("model_egress", "model_withheld", "model_queue")

_COVERAGE = {
    "packet_ledgered": [
        "nightly_inference", "obligation_extraction", "stakes_gate",
        "brief_phrasing", "ask_pipeline", "structure_labelling",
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
    "sensitive_screening": (
        "detected sensitive-category text goes to a remote model "
        "only under explicit per-category consent (derived packets "
        "and legacy raw paths screened at their choke points; "
        "absent consent = local/template fallback or a withheld "
        "ledger row). The lexicon screen is a floor, not a proof "
        "of absence. Audio/image/file media cannot be screened "
        "before egress, so it is local-only unless EVERY sensitive "
        "category is consented (it could contain any of them); "
        "otherwise the remote attempt is withheld and ledgered "
        "with the reason, never merely ledgered and sent"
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


# EN: a ``model_egress`` row is not proof anything left the machine.
# Local models and sim/test stand-ins ledger the same action (packet
# audit), so every row now names its kind and summaries/scorers count
# only ``remote`` (plus legacy ``unknown``) as egress. Stand-in
# providers are synthetic doubles for a remote client in tests/sim;
# they make no network call and must never read as a consent leak --
# nor may a row with no remote flag read as local (fail closed).
_STANDIN_PROVIDERS = frozenset({"fake", "stub", "test"})


def egress_kind_for(provider: str | None, remote: bool | None) -> str:
    """``remote`` | ``standin`` | ``local`` | ``unknown`` for a row.

    ``remote=True`` wins over a stand-in name (a mislabelled row must
    overstate, never understate). ``remote=None`` (legacy rows with
    no flag, e.g. the ask-pipeline purpose row) is ``unknown`` --
    counted with remote by consent scorers, never silently local.
    """
    if remote:
        return "remote"
    if (provider or "").casefold() in _STANDIN_PROVIDERS:
        return "standin"
    if remote is False:
        return "local"
    return "unknown"


def egress_kind_of(detail: dict | None) -> str:
    """Kind of a stored row, derived from provider/remote.

    The stamped ``egress_kind`` is readability only; derivation is
    authoritative so a crafted/restored row cannot stamp itself
    ``local`` over a remote or unknown provider (EG import).
    """
    detail = detail or {}
    return egress_kind_for(detail.get("provider"), detail.get("remote"))


class SensitiveEgressBlocked(RuntimeError):
    """Remote egress withheld: detected sensitive category, no consent.

    Callers with a local/template/deterministic fallback should catch
    this (or its provider-unavailable supertype where wrapped) and
    use it; the withheld attempt is ledgered before this is raised
    whenever an owner/session exists to ledger against.
    """

    def __init__(self, categories: tuple[str, ...] = ()):
        self.categories = tuple(categories)
        super().__init__(
            "sensitive egress withheld without category consent: "
            + ", ".join(self.categories or ("unknown",)))


def sensitive_egress_decision(
    texts: list[str] | tuple[str, ...],
    consent: dict[str, bool] | None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(detected, blocked) categories for raw text at a choke point.

    ``consent=None`` is consent absent. Detection is the lexicon
    floor: no detected category is not a proof of absence.
    """
    from app.services.amendments import (
        sensitive_blocks_remote,
        sensitive_categories_for,
    )

    detected: list[str] = []
    for text in texts:
        if not text:
            continue
        for category in sensitive_categories_for(None, str(text)):
            if category not in detected:
                detected.append(category)
    blocked = tuple(
        c for c in detected if sensitive_blocks_remote(c, consent))
    return tuple(detected), blocked


def media_blocked_categories(
    consent: dict[str, bool] | None,
) -> tuple[str, ...]:
    """EH: categories keeping unscreenable media off remote models.

    Media (audio/image/file) cannot be screened before egress, so
    its category is unknown and could be any of them: remote media
    needs EVERY category consented. ``consent=None`` (no owner /
    no session / never set) blocks on all of them. Partial consent
    never clears media -- that would weaken the consent wall for
    exactly the content nobody screened.
    """
    from app.services.amendments import SENSITIVE_CATEGORIES

    return tuple(c for c in SENSITIVE_CATEGORIES
                 if not (consent or {}).get(c))


def media_withheld_reason(
        media_kind: str, blocked: tuple[str, ...]) -> str:
    """Owner-visible, content-free reason a remote media call held."""
    return (
        f"{media_kind} cannot be screened for sensitive content "
        "before sending, so it stays on this machine (local model "
        "or no model) unless every sensitive category is consented "
        "in sensitive-consent settings; consent is off for: "
        + ", ".join(blocked or ("unknown",))
        + "; nothing was sent to the remote model")


def media_egress_reason(media_kind: str, *, remote: bool) -> str:
    """Owner-visible reason media egressed (local or all-consent)."""
    if remote:
        return (
            f"{media_kind} was sent to a remote model without "
            "screening because every sensitive category is "
            "consented in sensitive-consent settings")
    return (
        f"{media_kind} stayed on this machine (local model); it "
        "was not screened and nothing left the machine")


async def _write_ledger_row(
    session: AsyncSession | None,
    owner_user_id: uuid.UUID | None,
    *, action: str, purpose: str, detail: dict[str, Any],
    target_type: str | None = None, target_id: uuid.UUID | None = None,
) -> bool:
    if session is None or owner_user_id is None:
        return False
    row = AgentAuditEvent(
        owner_user_id=owner_user_id, actor_type="system",
        action=action, target_type=(target_type or purpose)[:80],
        target_id=str(target_id) if target_id is not None else None,
        detail=detail)
    bind = getattr(session, "bind", None)
    if isinstance(bind, AsyncEngine):
        try:
            # Pin one pooled connection for the whole side write:
            # a bare session commit releases its connection back to
            # the pool, so the busy_timeout restore below could land
            # on a different connection and leak the 100ms budget.
            async with bind.connect() as conn:
                factory = async_sessionmaker(
                    bind=conn, class_=AsyncSession,
                    expire_on_commit=False)
                ledger_session = factory()
                prior_timeout = None
                if bind.dialect.name == "sqlite":
                    # DN: if the caller already holds an uncommitted
                    # write transaction this commit can never win; the
                    # default busy_timeout just stalls every model call
                    # before the fallback below. Fail fast instead.
                    # When the caller holds no write lock the side
                    # commit still succeeds independently -- that
                    # matters: flushing in the caller's transaction
                    # instead would hold SQLite's write lock across the
                    # provider call and deadlock concurrent writers
                    # (c2 rescope hook). Ported into this shared helper
                    # at integration-26 (DN predated the refactor), so
                    # withheld/queue rows fail fast the same way.
                    prior_timeout = (await ledger_session.execute(
                        text("PRAGMA busy_timeout"))).scalar()
                    await ledger_session.execute(
                        text("PRAGMA busy_timeout = 100"))
                try:
                    ledger_session.add(row)
                    await ledger_session.commit()
                finally:
                    if prior_timeout is not None:
                        # busy_timeout is per-connection and this
                        # connection returns to the pool: leaking the
                        # 100ms budget would make every later writer
                        # on it flake locked under contention (DN
                        # conftest sets 10000 on connect only, which
                        # pooled checkouts never re-fire). Restore
                        # whatever the connection arrived with.
                        await ledger_session.rollback()
                        await conn.rollback()
                        await conn.execute(text(
                            f"PRAGMA busy_timeout = {int(prior_timeout)}"))
                        await conn.commit()
                await ledger_session.close()
            return True
        except OperationalError as exc:
            # SQLite single-writer fallback (see record_model_egress).
            if "locked" not in str(exc).casefold():
                raise
    session.add(row)
    await session.flush()
    return True


async def record_model_withheld(
    session: AsyncSession | None,
    owner_user_id: uuid.UUID | None,
    *,
    purpose: str,
    provider: str | None,
    model: str | None,
    remote: bool,
    sensitive_categories: list[str] | tuple[str, ...] = (),
    fallback: str | None = None,
    operation: str | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | None = None,
    excluded_items: int | None = None,
    aggregate_window_hours: float | None = None,
    screening: str = "consent_checked",
    media_kind: str | None = None,
    reason: str | None = None,
) -> bool:
    """Ledger a withheld remote attempt. Content-free by type.

    No egress happened; the row exists so the ledger promise matches
    reality -- blocked sensitive egress is visible, not silent.

    EB: with ``aggregate_window_hours`` the same owner/purpose/
    category-set withhold inside the window increments the existing
    row's ``aggregated_count`` instead of minting a row per scope
    (c27 p2: 109 synthesis rows for one standing consent state).
    The count stays exact and owner-visible; only row volume is
    bounded. Returns False when aggregated into an existing row.
    """
    categories = [str(c)[:40] for c in sensitive_categories][:12]
    detail: dict[str, Any] = {
        "purpose": purpose,
        "provider": provider or "unknown",
        "model": model or "unknown",
        "remote": bool(remote),
        "sensitive_screening": str(screening)[:40],
        "sensitive_categories": categories,
        # Owner-visible reason, closed vocabulary only: which
        # categories are off, never what the content said. EH
        # media withholds pass their own reason (unscreenable).
        "withheld_reason": reason or (
            "sensitive category consent is off for: "
            + ", ".join(categories or ["unknown"])
            + "; nothing was sent to the remote model"),
    }
    if media_kind is not None:
        detail["media_kind"] = str(media_kind)[:20]
    if fallback is not None:
        detail["fallback"] = str(fallback)[:60]
    if operation is not None:
        detail["operation"] = operation
    if excluded_items is not None:
        detail["excluded_items"] = int(excluded_items)
    # I28 (DY x EB): aggregation folds only into a prior aggregated,
    # untargeted row. A per-capture targeted withheld row (DY
    # sensitive split) is provenance for that capture; folding a
    # standing-state count into it (or folding a targeted withhold
    # into the aggregate) destroys both accountings.
    if aggregate_window_hours and target_id is None \
            and session is not None and owner_user_id is not None:
        since = datetime.now(UTC).replace(tzinfo=None) - timedelta(
            hours=float(aggregate_window_hours))
        rows = list((await session.execute(
            select(AgentAuditEvent).where(
                AgentAuditEvent.owner_user_id == owner_user_id,
                AgentAuditEvent.action == "model_withheld",
                col(AgentAuditEvent.created_at) >= since,
            ).order_by(col(AgentAuditEvent.created_at).desc())
        )).scalars())
        for row in rows:
            prior = row.detail or {}
            if str(prior.get("purpose") or "") != purpose:
                continue
            if sorted(prior.get("sensitive_categories") or []) \
                    != sorted(categories):
                continue
            if str(prior.get("sensitive_screening") or "") \
                    != str(screening):
                continue
            if row.target_id is not None \
                    or "aggregated_count" not in prior:
                continue
            row.detail = {
                **prior,
                "aggregated_count": int(
                    prior.get("aggregated_count") or 1) + 1,
                "excluded_items": int(prior.get("excluded_items") or 0)
                + int(excluded_items or 0),
            }
            session.add(row)
            await session.flush()
            return False
        detail["aggregated_count"] = 1
    return await _write_ledger_row(
        session, owner_user_id, action="model_withheld",
        purpose=purpose, detail=detail,
        target_type=target_type, target_id=target_id)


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
    sensitive_screening: str | None = None,
    sensitive_categories: list[str] | tuple[str, ...] | None = None,
    batch_size: int | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | None = None,
    excluded: dict[str, int] | None = None,
    media_kind: str | None = None,
    egress_reason: str | None = None,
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
        "egress_kind": egress_kind_for(provider, bool(remote)),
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
    if sensitive_screening is not None:
        detail["sensitive_screening"] = str(sensitive_screening)[:40]
    if sensitive_categories:
        # Category names only (closed vocabulary), never content.
        detail["sensitive_categories"] = [
            str(c)[:40] for c in sensitive_categories][:12]
    if batch_size is not None:
        # DY: per-capture rows for one batched call share the packet
        # hash; batch_size names how many captures that call carried.
        detail["batch_size"] = int(batch_size)
    if excluded:
        # EB per-item partition accounting: counts by reason/category
        # for items withheld from an otherwise-egressing packet.
        detail["excluded"] = {
            str(k)[:60]: int(v) for k, v in excluded.items() if int(v)}
    if media_kind is not None:
        detail["media_kind"] = str(media_kind)[:20]
    if egress_reason is not None:
        # EH owner-visible reason (closed vocabulary from
        # media_egress_reason), never content.
        detail["egress_reason"] = str(egress_reason)[:300]
    # Side-session commit when possible so the row survives a caller
    # rollback; SQLite single-writer falls back to the caller's
    # transaction (ordering -- row before egress -- still holds).
    # Any other ledger failure still blocks egress.
    return await _write_ledger_row(
        session, owner_user_id, action="model_egress",
        purpose=purpose, detail=detail,
        target_type=target_type, target_id=target_id)


def safe_egress_detail(
        detail: dict | None, *, action: str = "model_egress",
) -> dict[str, Any]:
    """Whitelist a ledger detail dict to owner-safe keys (EG export)."""
    detail = detail or {}
    out = {k: detail[k] for k in _SAFE_DETAIL_KEYS if k in detail}
    if action == "model_egress":
        # EN: pre-EN rows carry no kind; surface the derived one so
        # the owner/export view distinguishes stand-in/local from
        # remote. INTEGRATION-30 (EN x EG): withheld/queue rows
        # never egressed -- stamping them egress_kind="remote" on
        # export broke exact exit/restore round-trip and reads as
        # egress that happened. Kind belongs to model_egress only;
        # a planted kind on a withheld row is dropped.
        out["egress_kind"] = egress_kind_of(detail)
    else:
        out.pop("egress_kind", None)
    return out


_safe_detail = safe_egress_detail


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
    # EN kind split: remote is the only kind that left the machine;
    # standin/local rows are packet audit for on-machine calls and
    # unknown (legacy, no remote flag) fails closed beside remote.
    by_kind: Counter = Counter()
    by_purpose_by_kind: dict[str, Counter] = {
        kind: Counter()
        for kind in ("remote", "local", "standin", "unknown")}
    remote_calls = 0
    total_bytes = 0
    remote_bytes = 0
    last_remote_at = None
    total_items = 0
    excluded_totals: Counter = Counter()
    for row in egress:
        detail = row.detail or {}
        purpose = str(detail.get("purpose") or "unknown")
        by_purpose[purpose] += 1
        kind = egress_kind_of(detail)
        by_kind[kind] += 1
        by_purpose_by_kind[kind][purpose] += 1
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

    media_remote_calls = sum(
        1 for r in egress
        if (r.detail or {}).get("media_kind")
        and (r.detail or {}).get("remote"))
    media_local_calls = sum(
        1 for r in egress
        if (r.detail or {}).get("media_kind")
        and not (r.detail or {}).get("remote"))
    withheld_rows = [r for r in rows if r.action == "model_withheld"]
    withheld_media_calls = sum(
        int((r.detail or {}).get("aggregated_count") or 1)
        for r in withheld_rows
        if (r.detail or {}).get("media_kind"))
    withheld_by_purpose: Counter = Counter()
    withheld_categories: Counter = Counter()
    withheld_calls = 0
    withheld_excluded_items = 0
    for row in withheld_rows:
        detail = row.detail or {}
        count = int(detail.get("aggregated_count") or 1)
        withheld_calls += count
        withheld_by_purpose[
            str(detail.get("purpose") or "unknown")] += count
        for category in detail.get("sensitive_categories") or []:
            withheld_categories[str(category)] += count
        withheld_excluded_items += int(detail.get("excluded_items") or 0)
    # Items partitioned out of egressing packets count as withheld
    # too, under their category (EB synthesis partition).
    for key, value in excluded_totals.items():
        if key.startswith("sensitive:"):
            withheld_categories[key.removeprefix("sensitive:")] += value
            withheld_excluded_items += value

    return {
        "ledger_calls": len(egress),
        "remote_calls": remote_calls,
        # local_calls keeps its pre-EN meaning (every non-remote
        # row); the kind split below separates true local models
        # from sim/test stand-ins and legacy unknown rows.
        "local_calls": len(egress) - remote_calls,
        "standin_calls": by_kind["standin"],
        "unknown_calls": by_kind["unknown"],
        "by_kind": dict(by_kind),
        "remote_by_purpose": dict(by_purpose_by_kind["remote"]),
        "local_by_purpose": dict(by_purpose_by_kind["local"]),
        "standin_by_purpose": dict(by_purpose_by_kind["standin"]),
        "unknown_by_purpose": dict(by_purpose_by_kind["unknown"]),
        "payload_bytes": total_bytes,
        "remote_payload_bytes": remote_bytes,
        "last_remote_egress_at": last_remote_at,
        "evidence_items": total_items,
        "by_purpose": dict(by_purpose),
        "by_provider_model": dict(by_provider),
        "excluded_before_egress": dict(excluded_totals),
        "withheld_calls": withheld_calls,
        "withheld_rows": len(withheld_rows),
        "withheld_by_purpose": dict(withheld_by_purpose),
        "withheld_categories": dict(withheld_categories),
        "withheld_excluded_items": withheld_excluded_items,
        "withheld_media_calls": withheld_media_calls,
        "media_remote_calls": media_remote_calls,
        "media_local_calls": media_local_calls,
        "withheld_reason": (
            "Remote model calls were withheld because sensitive "
            "category consent is off for: "
            + ", ".join(sorted(withheld_categories))
            + ". Nothing in those categories was sent; turning a "
            "category on in sensitive-consent settings lets it "
            "egress, leaving it off keeps the local/deterministic "
            "fallback."
            + (" Unscreenable media (audio/image/file) was also "
               "held local: it needs every category consented "
               "before it can go to a remote model."
               if withheld_media_calls else "")
            if withheld_categories else None),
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
                "detail": _safe_detail(row.detail, action=row.action),
            }
            for row in rows[:limit]
        ],
    }
