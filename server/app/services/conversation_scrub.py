"""Forget residue: derived copies must not outlive a forget.

The swarm probe: a canary typed into a pre-forget chat question survived
capture erasure in export ``conversations.json`` — chat turns are derived
copies outside the erase graph. FINAL-c7 finding 9 / review R06 named the
remaining residue classes; forgetting a capture/commitment/source now
scrubs, in the same transaction, every owner-scoped copy class that can
quote the forgotten id or its exact/distinctive text:

- conversation turns (content + structured result/citations)
- raw-log payloads and event data (any extension, not just iOS notes)
- claims (invalidated + scrubbed) and search projections (deleted)
- memory/daily summaries, timeline entries (paraphrase-shaped copies;
  lineage invalidation withdraws them when edges exist, needle scrub
  is the backstop when they quote distinctive tokens)
- notifications, review items, user-context declarations
- inferred-structure labels/patterns, open-loop secondary fields
  (the cascade owns loop title/evidence/draft tombstoning)
- AI-usage payloads, derivation-run refs, ask-ledger snapshots

Only the forgotten spans are redacted to ``[forgotten]``; unrelated
parts survive. What this cannot prove absent, and delete-time reports
disclose instead: paraphrases with no lineage edge and no distinctive
token, provider-side LLM/embedding copies, backups/prior exports, and
shared content-addressed blobs still referenced by surviving records.
"""

import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

REDACTION = "[forgotten]"

# Disclosed at delete time (R06: each residue class closed or disclosed
# in-product). These are the classes no local transaction can reach.
RESIDUE_DISCLOSURE = [
    "provider_side_copies: text already sent to an LLM/embedding "
    "provider is governed by that provider's retention, not this delete",
    "prior_exports_and_backups: archives/backups taken before this "
    "forget are unchanged",
    "paraphrases_without_lineage: a paraphrase with no lineage edge and "
    "no distinctive token cannot be proven absent",
    "content_hashes_retained: dedup/tombstone hashes are kept so the "
    "forgotten item cannot silently resurrect on re-import or re-poll",
]
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,}")


def distinctive_needles(texts: list[str | None]) -> set[str]:
    """Exact lines plus distinctive tokens (canaries, ids, codes).

    Whole lines catch verbatim quotes; long/digit-bearing tokens catch a
    canary copied into a chat question without the surrounding sentence.
    Short ordinary words are never needles — forgetting "the board" must
    not redact every conversation mentioning boards.
    """
    needles: set[str] = set()
    for text in texts:
        if not text:
            continue
        for line in str(text).splitlines():
            line = line.strip()
            if len(line) >= 8:
                needles.add(line)
        for token in _TOKEN.findall(str(text)):
            if (
                len(token) >= 16
                or any(char.isdigit() for char in token)
                or "-" in token
                or "_" in token
            ):
                needles.add(token)
    return needles


def _pattern(needles: set[str]) -> re.Pattern[str] | None:
    usable = sorted(
        {needle for needle in needles if needle and len(needle) >= 4},
        key=len, reverse=True,
    )
    if not usable:
        return None
    return re.compile("|".join(re.escape(needle) for needle in usable), re.IGNORECASE)


def _scrub_value(value: Any, pattern: re.Pattern[str]) -> Any:
    if isinstance(value, str):
        return pattern.sub(REDACTION, value)
    if isinstance(value, dict):
        # Keys can carry the forgotten text too (topic-token maps, labels).
        return {
            pattern.sub(REDACTION, key) if isinstance(key, str) else key:
                _scrub_value(item, pattern)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_scrub_value(item, pattern) for item in value]
    return value


# Owner-scoped copy classes scrubbed generically: (model path, owner
# attribute, text-bearing fields, count key). Fields are redacted in
# place; rows themselves survive unless another path deletes them.
_GENERIC_SCRUB: list[tuple[str, str, str, tuple[str, ...], str]] = [
    ("app.models.ingest", "RawLog", "owner_user_id",
     ("payload",), "raw_logs_scrubbed"),
    ("app.models.ingest", "Event", "owner_user_id",
     ("data", "actor_label", "subject_label"), "events_scrubbed"),
    ("app.models.intelligence", "MemorySummary", "owner_user_id",
     ("summary_text", "observations", "evidence_refs", "coverage"),
     "memory_summaries_scrubbed"),
    ("app.models.processing", "DailySummary", "owner_user_id",
     ("summary_text", "key_activities", "open_loops", "inferences", "mood"),
     "daily_summaries_scrubbed"),
    ("app.models.processing", "TimelineEntry", "owner_user_id",
     ("activity", "notes", "tags", "inferences", "evidence_event_ids"),
     "timeline_entries_scrubbed"),
    ("app.models.files", "Notification", "owner_user_id",
     ("title", "body", "payload"), "notifications_scrubbed"),
    ("app.models.context", "ReviewItem", "user_id",
     ("title", "summary", "payload", "choices"), "review_items_scrubbed"),
    ("app.models.assistant_context", "UserContext", "owner_user_id",
     ("content",), "user_context_scrubbed"),
    ("app.models.inference", "InferredStructure", "owner_user_id",
     ("label", "pattern", "confidence_components"),
     "inferred_structures_scrubbed"),
    # Loop title/evidence/draft are the cascade's tombstone decision;
    # scrub only the secondary fields it leaves behind on a partial keep.
    ("app.models.open_loops", "OpenLoop", "owner_user_id",
     ("counterparty_label", "why_now", "closure_evidence", "topic_tokens",
      "data", "surface_history"), "open_loops_scrubbed"),
    ("app.models.accounting", "AIUsage", "owner_user_id",
     ("data",), "ai_usage_scrubbed"),
    ("app.models.intelligence", "DerivationRun", "owner_user_id",
     ("policy_snapshot", "budget_snapshot", "output_refs"),
     "derivation_runs_scrubbed"),
    ("app.models.ask_ledger", "AskLedgerEntry", "owner_user_id",
     ("snapshot",), "ask_ledger_scrubbed"),
]


async def scrub_derived_copies(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    needles: set[str],
    preserve_search_source_ids: set[uuid.UUID] | None = None,
    invalidate_claims: bool = True,
) -> dict[str, int]:
    """Redact forgotten spans from every owner-scoped derived copy class."""
    counts = {
        "conversation_turns_scrubbed": 0,
        "claims_scrubbed": 0,
        "search_documents_scrubbed": 0,
        **{spec[4]: 0 for spec in _GENERIC_SCRUB},
    }
    pattern = _pattern(needles)
    if pattern is None:
        return counts

    from app.models.assistant_context import Conversation, ConversationTurn
    from app.models.claims import MemoryClaim
    from app.models.retrieval import EmbeddingRecord, SearchDocument

    turns = list((await session.execute(
        select(ConversationTurn)
        .join(Conversation, Conversation.id == ConversationTurn.conversation_id)
        .where(Conversation.owner_user_id == owner_user_id)
    )).scalars())
    for turn in turns:
        content = pattern.sub(REDACTION, turn.content or "")
        result = _scrub_value(turn.result or {}, pattern)
        if content != turn.content or result != (turn.result or {}):
            turn.content = content
            turn.result = result
            session.add(turn)
            counts["conversation_turns_scrubbed"] += 1

    import importlib

    for module_path, model_name, owner_attr, fields, count_key in _GENERIC_SCRUB:
        model = getattr(importlib.import_module(module_path), model_name)
        rows = list((await session.execute(
            select(model).where(getattr(model, owner_attr) == owner_user_id)
        )).scalars())
        for row in rows:
            changed = False
            for field in fields:
                value = getattr(row, field, None)
                if value is None:
                    continue
                scrubbed = _scrub_value(value, pattern)
                if scrubbed != value:
                    setattr(row, field, scrubbed)
                    changed = True
            if changed:
                session.add(row)
                counts[count_key] += 1

    now = datetime.now(UTC).replace(tzinfo=None)
    claims = list((await session.execute(select(MemoryClaim).where(
        MemoryClaim.owner_user_id == owner_user_id,
    ))).scalars())
    for claim in claims:
        blob = json.dumps(
            {"data": claim.data or {}, "value": claim.value or {}},
            ensure_ascii=False, default=str,
        )
        if not pattern.search(blob):
            continue
        claim.data = _scrub_value(claim.data or {}, pattern)
        if isinstance(claim.value, dict):
            claim.value = _scrub_value(claim.value, pattern)
        # Source erase passes invalidate_claims=False: a multi-source
        # claim survives on remaining evidence with the erased quote
        # redacted, rather than dying for quoting the erased source.
        if invalidate_claims and claim.invalidated_at is None:
            claim.invalidated_at = now
            claim.reconciliation_status = "rejected"
        session.add(claim)
        counts["claims_scrubbed"] += 1

    docs = list((await session.execute(select(SearchDocument).where(
        SearchDocument.owner_user_id == owner_user_id,
    ))).scalars())
    preserved = preserve_search_source_ids or set()
    doomed = [
        doc.id for doc in docs
        if doc.source_id not in preserved
        if pattern.search(doc.content or "")
        or pattern.search(doc.title or "")
        or pattern.search(json.dumps(doc.metadata_ or {}, default=str))
    ]
    if doomed:
        await session.execute(delete(EmbeddingRecord).where(
            EmbeddingRecord.search_document_id.in_(doomed),
        ))
        await session.execute(delete(SearchDocument).where(
            SearchDocument.id.in_(doomed),
        ))
        counts["search_documents_scrubbed"] = len(doomed)
    await session.flush()
    return counts


async def verify_forget_residue(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    *,
    needles: set[str],
    exclude_classes: set[str] | None = None,
) -> dict:
    """Post-forget verification receipt (CE, R06-2/R10-3).

    Re-scans every owner-scoped copy class the scrub covers -- plus
    captures/commitments themselves -- for the forgotten needles and
    reports residual row counts per class. Content-free: counts and
    class names only, never the matched text. ``verified`` is True
    only when zero residual rows match; a paraphrase with no lineage
    and no distinctive token remains unprovable and is disclosed via
    RESIDUE_DISCLOSURE, not claimed here. Needles that are too short/
    ordinary to be distinctive yield ``verified: None`` (unmeasurable),
    never a false pass.
    """
    import importlib

    pattern = _pattern(needles)
    if pattern is None:
        return {
            "verified": None,
            "reason": "no distinctive needle to verify against",
            "classes_checked": [],
            "residual_rows": {},
            "residual_total": 0,
        }
    residual: dict[str, int] = {}
    checked: list[str] = []

    def _hit(value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, str):
            return bool(pattern.search(value))
        return bool(pattern.search(
            json.dumps(value, ensure_ascii=False, default=str)))

    from app.models.assistant_context import Conversation, ConversationTurn
    from app.models.captures import Capture
    from app.models.claims import MemoryClaim
    from app.models.files import Commitment
    from app.models.retrieval import SearchDocument

    simple = [
        ("captures", Capture, "user_id",
         ("text_content", "intent", "summary")),
        ("commitments", Commitment, "owner_user_id",
         ("title", "description")),
        ("claims", MemoryClaim, "owner_user_id", ("data", "value")),
        ("search_documents", SearchDocument, "owner_user_id",
         ("title", "content", "metadata_")),
    ]
    excluded = exclude_classes or set()
    for name, model, owner_attr, fields in simple:
        if name in excluded:
            continue
        checked.append(name)
        rows = list((await session.execute(
            select(model).where(getattr(model, owner_attr) == owner_user_id)
        )).scalars())
        hits = sum(
            1 for row in rows
            if any(_hit(getattr(row, f, None)) for f in fields))
        if hits:
            residual[name] = hits

    checked.append("conversation_turns")
    turns = list((await session.execute(
        select(ConversationTurn)
        .join(Conversation, Conversation.id == ConversationTurn.conversation_id)
        .where(Conversation.owner_user_id == owner_user_id)
    )).scalars())
    hits = sum(1 for t in turns if _hit(t.content) or _hit(t.result))
    if hits:
        residual["conversation_turns"] = hits

    for module_path, model_name, owner_attr, fields, _key in _GENERIC_SCRUB:
        name = model_name
        checked.append(name)
        model = getattr(importlib.import_module(module_path), model_name)
        rows = list((await session.execute(
            select(model).where(getattr(model, owner_attr) == owner_user_id)
        )).scalars())
        hits = sum(
            1 for row in rows
            if any(_hit(getattr(row, f, None)) for f in fields))
        if hits:
            residual[name] = hits

    total = sum(residual.values())
    return {
        "verified": total == 0,
        "classes_checked": checked,
        "residual_rows": residual,
        "residual_total": total,
    }
