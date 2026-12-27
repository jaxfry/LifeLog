"""Commitment-level forget: erase one commitment, keep capture and siblings.

Deleting the row is what propagates: reminders (notifications), brief,
workload and export all read commitments, so a forgotten commitment vanishes
from every surface at once. Dependent rows that could retain its title
(notifications, plan blocks, steps, progress, review items, search docs,
digest payloads) are deleted or scrubbed in the same transaction. The source
capture and sibling commitments from the same capture are untouched.

The only trace left is a content-free audit tombstone (old id + counts),
so the owner can prove a forget happened without the
forgotten content being retained anywhere.
"""

import uuid
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from app.models.claims import MemoryClaim
from app.models.context import ContextLink, MemoryPolicy, ReviewItem
from app.models.files import Commitment, CommitmentProgress, Notification, PlanBlock
from app.models.planning import WorkBreakdownItem, WorkSession
from app.models.retrieval import SearchDocument
from app.services.audit import record_audit


async def forget_commitment(
    session: AsyncSession, owner_user_id: uuid.UUID, commitment_id: uuid.UUID
) -> dict[str, Any] | None:
    """Erase one owned commitment. Returns summary, or None if not owned/found."""
    commitment = (await session.execute(
        select(Commitment).where(
            Commitment.id == commitment_id,
            Commitment.owner_user_id == owner_user_id,
        )
    )).scalars().first()
    if commitment is None:
        return None

    counts: dict[str, int] = {}

    async def _delete(model: Any, *conditions: Any) -> None:
        result = await session.execute(delete(model).where(*conditions))
        counts[model.__tablename__] = int(result.rowcount or 0)

    # Missed-reminder Inbox items key on the notification id (B5), not the
    # commitment: collect them first or forget leaves the title behind.
    notice_ids = list((await session.execute(
        select(Notification.id).where(Notification.commitment_id == commitment_id)
    )).scalars())
    if notice_ids:
        await _delete(
            ReviewItem,
            ReviewItem.user_id == owner_user_id,
            ReviewItem.source_type == "missed_reminder",
            col(ReviewItem.source_id).in_(notice_ids),
        )
    await _delete(Notification, Notification.owner_user_id == owner_user_id,
                  Notification.commitment_id == commitment_id)
    await _delete(PlanBlock, PlanBlock.owner_user_id == owner_user_id,
                  PlanBlock.commitment_id == commitment_id)
    await _delete(WorkSession, WorkSession.owner_user_id == owner_user_id,
                  WorkSession.commitment_id == commitment_id)
    await _delete(CommitmentProgress, CommitmentProgress.owner_user_id == owner_user_id,
                  CommitmentProgress.commitment_id == commitment_id)
    await _delete(WorkBreakdownItem, WorkBreakdownItem.owner_user_id == owner_user_id,
                  WorkBreakdownItem.commitment_id == commitment_id)
    await _delete(
        ContextLink,
        ContextLink.target_type == "commitment",
        ContextLink.target_id == commitment_id,
    )
    await _delete(
        MemoryPolicy,
        MemoryPolicy.user_id == owner_user_id,
        MemoryPolicy.target_type == "commitment",
        MemoryPolicy.target_id == commitment_id,
    )
    await _delete(
        ReviewItem,
        ReviewItem.user_id == owner_user_id,
        ReviewItem.source_type == "commitment",
        ReviewItem.source_id == commitment_id,
    )
    await _delete(
        SearchDocument,
        SearchDocument.owner_user_id == owner_user_id,
        SearchDocument.source_type == "commitment",
        SearchDocument.source_id == commitment_id,
    )

    # Claims that canonicalized into this commitment: invalidate + detach so
    # recall/brief cannot resurrect it. Claim evidence on the capture stays.
    claims = list((await session.execute(
        select(MemoryClaim).where(
            MemoryClaim.owner_user_id == owner_user_id,
            MemoryClaim.canonical_target_type == "commitment",
            MemoryClaim.canonical_target_id == commitment_id,
        )
    )).scalars())
    from datetime import UTC, datetime

    now = datetime.now(UTC).replace(tzinfo=None)
    for claim in claims:
        claim.invalidated_at = now
        claim.reconciliation_status = "rejected"
        claim.canonical_target_type = None
        claim.canonical_target_id = None
        # Scrub the forgotten title from the claim itself: value/data are
        # where the obligation text lives (proposed_action, quote), and
        # invalidated claims must not retain it in DB/export-adjacent rows.
        def _scrub(value: Any) -> Any:
            if isinstance(value, str):
                return value.replace(commitment.title, "[forgotten]") \
                    if commitment.title and commitment.title in value else value
            if isinstance(value, list):
                return [_scrub(item) for item in value]
            if isinstance(value, dict):
                return {key: _scrub(item) for key, item in value.items()
                        if key not in {"commitment_title"}}
            return value

        claim.value = _scrub(claim.value)
        claim.data = _scrub(dict(claim.data or {}))
        session.add(claim)
    counts["claims_invalidated"] = len(claims)

    # Inbox items that reference this commitment (accepted source
    # obligations carry its title in title/summary/payload) are erased too.
    referencing = list((await session.execute(
        select(ReviewItem).where(ReviewItem.user_id == owner_user_id)
    )).scalars())
    erased_items = 0
    claim_ids = {str(claim.id) for claim in claims}
    for item in referencing:
        payload = item.payload or {}
        if (str(payload.get("commitment_id")) == str(commitment_id)
                or (item.source_type == "memory_claim"
                    and str(item.source_id) in claim_ids)):
            await session.delete(item)
            erased_items += 1
    counts["review_items_erased"] = erased_items

    # Scrub proactive digest/consequence payloads that mention it by id.
    scrubbed = 0
    proactive = list((await session.execute(
        select(Notification).where(
            Notification.owner_user_id == owner_user_id,
            Notification.kind.in_(
                ["memory_digest", "attention_consequence", "inbox_escalation"],
            ),
        )
    )).scalars())
    for notification in proactive:
        payload = dict(notification.payload or {})
        changed = False
        if str(payload.get("commitment_id")) == str(commitment_id):
            notification.status = "cancelled"
            notification.title = "Cancelled memory notification"
            notification.body = None
            payload = {}
            changed = True
        items = payload.get("items") or []
        kept = [i for i in items if str(i.get("commitment_id")) != str(commitment_id)]
        if len(kept) != len(items):
            payload = {**payload, "items": kept}
            changed = True
            if not kept and notification.status == "pending":
                notification.status = "cancelled"
        if changed:
            notification.payload = payload
            session.add(notification)
            scrubbed += 1
    counts["proactive_notifications_scrubbed"] = scrubbed

    # Conversation copies: a chat answer quoting this commitment must not
    # survive its forget into export/recall.
    from app.services.conversation_scrub import (
        distinctive_needles,
        scrub_derived_copies,
    )

    needles = distinctive_needles([commitment.title, commitment.description])
    needles.add(str(commitment_id))
    if len(commitment.title.strip()) >= 4:
        needles.add(commitment.title.strip())
    counts.update(await scrub_derived_copies(
        session, owner_user_id, needles=needles,
    ))

    # Derived-layer forget: tombstone the invalidated claims' derivations
    # and cascade into structures / open-loop quotes / orphan entities.
    from app.services.forget_cascade import cascade_forget_derived
    from app.services.forget_tombstones import record_tombstones

    counts["tombstones_recorded"] = await record_tombstones(
        session, owner_user_id, "claim_derivation",
        [claim.derivation_key for claim in claims])
    cascade_counts = await cascade_forget_derived(
        session, owner_user_id,
        erased_ids={commitment_id, *(claim.id for claim in claims)},
        needles={commitment.title or "", commitment.description or ""},
        candidate_entity_ids={
            entity_id for claim in claims
            for entity_id in (claim.subject_entity_id, claim.object_entity_id)
            if entity_id is not None
        },
    )
    counts.update({f"derived_{k}": v for k, v in cascade_counts.items()})

    # Processing jobs targeting the commitment can quote its title in
    # output/error fields; the local LLM cache can hold a paraphrase.
    from app.models.captures import ProcessingJob

    result = await session.execute(delete(ProcessingJob).where(
        ProcessingJob.target_type == "commitment",
        ProcessingJob.target_id == commitment_id,
    ))
    counts["processing_jobs_deleted"] = int(result.rowcount or 0)

    await session.delete(commitment)
    await session.flush()
    from app.services.cache import invalidate_cache

    await invalidate_cache()
    await record_audit(
        session, owner_user_id=owner_user_id, actor_type="owner",
        action="commitment_forgotten",
        target_type="commitment", target_id=commitment_id,
        # Counts only: a mapping-key hash is dictionary-reversible
        # (keys look like "school:<contract>"), so it is not content-free.
        detail={"counts": counts},
    )
    from app.services.conversation_scrub import (
        RESIDUE_DISCLOSURE,
        verify_forget_residue,
    )

    # CE verification receipt. The source capture is kept by design
    # (commitment forget != capture forget), so captures are excluded
    # from the scan and that retention is disclosed, not hidden.
    verification = await verify_forget_residue(
        session, owner_user_id, needles=needles,
        exclude_classes={"captures"})
    return {"forgotten": True, "commitment_id": str(commitment_id),
            "counts": counts, "residue_verification": verification,
            "residue_disclosure": [
                *RESIDUE_DISCLOSURE,
                "source_capture_retained: forgetting a commitment "
                "keeps its source capture; forget the capture to "
                "erase the underlying text"]}
