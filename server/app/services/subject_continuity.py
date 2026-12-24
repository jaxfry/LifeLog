"""Reversible subject identity from explicit references, shared URLs, or review."""

import re
import uuid
from datetime import UTC, datetime
from difflib import SequenceMatcher

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.claims import EntityMention, EntityResolutionDecision, MemoryClaim
from app.models.context import ContextLink
from app.models.intelligence import MemoryReading
from app.services.claims import index_claim
from app.services.context import copy_context, target_visible
from app.services.kernel import create_entity
from app.services.memory_dependencies import depend


def key(text: str | None) -> str:
    return " ".join(re.findall(r"\w+", (text or "").casefold()))


async def reconcile_subject_continuity(
    session: AsyncSession, claim: MemoryClaim, *, confirmed: bool = False,
) -> bool:
    data = claim.data
    if (data.get("relation") != "continues" or not claim.subject_mention_id
            or claim.invalidated_at or claim.reconciliation_status in {"rejected", "superseded"}
            or data.get("continuity_status") == "rejected"):
        return False
    try:
        prior_reading = await session.get(MemoryReading, uuid.UUID(str(data.get("related_reading_id"))))
        index = data.get("related_observation_index")
        if (prior_reading is None or prior_reading.owner_user_id != claim.owner_user_id
                or prior_reading.is_superseded or type(index) is not int
                or not 0 <= index < len(prior_reading.observations)):
            return False
        prior = await session.get(MemoryClaim, uuid.UUID(prior_reading.observations[index]["claim_id"]))
    except (ValueError, KeyError, TypeError):
        return False
    if (prior is None or prior.owner_user_id != claim.owner_user_id or prior.invalidated_at
            or prior.reconciliation_status in {"rejected", "superseded"} or not prior.subject_mention_id):
        return False
    current_subject, prior_subject = data.get("subject") or {}, prior.data.get("subject") or {}
    context = key(current_subject.get("context"))
    context_match = bool(context and context == key(prior_subject.get("context")))
    current_name, prior_name = key(current_subject.get("name")), key(prior_subject.get("name"))
    explicit = (data.get("continuity_basis") == "explicit_reference" and data.get("continuity_quote")
                and current_name and SequenceMatcher(None, current_name, prior_name).ratio() >= 0.75)
    # A URL in each grounded subject quote can establish the same document even
    # when its title changes. Shared hosts/home pages and ordinary words cannot.
    def urls(subject: dict) -> set[str]:
        return {url.rstrip(".,;)") for url in re.findall(r"https?://[^\s<>\"']+", subject.get("quote") or "")
                if len(url.split("/", 3)) == 4 and len(url.split("/", 3)[3]) > 8}
    shared_urls = urls(current_subject) & urls(prior_subject)
    automatic = bool(context_match and (explicit or shared_urls) and (claim.interpretation_confidence or 0) >= 0.9)
    areas = (await session.execute(select(ContextLink.life_area_id).where(
        ContextLink.target_type == "memory_claim", ContextLink.target_id == claim.id,
    ))).scalars().all()
    compatible_scope = False
    for area in [None, *areas]:
        if (await target_visible(session, user_id=claim.owner_user_id, target_type="memory_claim",
                                 target_id=claim.id, area_id=area)
                and await target_visible(session, user_id=claim.owner_user_id, target_type="memory_claim",
                                         target_id=prior.id, area_id=area)):
            compatible_scope = True
            break
    if not compatible_scope:
        return False
    mention = await session.get(EntityMention, claim.subject_mention_id)
    old_mention = await session.get(EntityMention, prior.subject_mention_id)
    if (mention is None or old_mention is None or mention.entity_type != old_mention.entity_type
            or mention.resolution_status == "rejected" or old_mention.resolution_status == "rejected"):
        return False
    if claim.subject_entity_id and claim.subject_entity_id != prior.subject_entity_id:
        return False  # Never merge two established subjects through this path.
    if not automatic and not confirmed:
        if (data.get("continuity_basis") not in {"contextual", "explicit_reference"}
                or not data.get("review_allowed", True) or (claim.interpretation_confidence or 0) < 0.7):
            return False
        from app.services.inbox import upsert_review_item

        review = await upsert_review_item(
            session, user_id=claim.owner_user_id, kind="subject_continuity",
            source_type="entity_mention", source_id=mention.id,
            title="Are these the same subject?",
            summary=f"{current_subject.get('name')} · {prior_subject.get('name')}",
            payload={"claim_id": str(claim.id), "prior_claim_id": str(prior.id),
                     "current_quote": data.get("quote"), "prior_quote": prior.data.get("quote"),
                     "context": current_subject.get("context")},
            choices=[{"id": "accept", "label": "Same subject"},
                     {"id": "reject", "label": "Different subjects"}, {"id": "dismiss", "label": "Later"}],
        )
        for evidence in (claim, prior):
            await depend(session, claim.owner_user_id, "memory_claim", evidence.id, "review_item", review.id)
        return False
    method = "confirmed_subject_reference" if confirmed else (
        "shared_subject_url" if shared_urls else "explicit_context_reference")
    if prior.subject_entity_id:
        rejected = await session.scalar(select(EntityResolutionDecision.id).where(
            EntityResolutionDecision.mention_id == mention.id,
            EntityResolutionDecision.candidate_entity_id == prior.subject_entity_id,
            EntityResolutionDecision.outcome == "rejected",
        ))
        if rejected:
            return False
        entity_id = prior.subject_entity_id
    else:
        entity = await create_entity(
            session, entity_type=old_mention.entity_type, name=prior_subject["name"],
            owner_user_id=claim.owner_user_id,
            data={"origin": method, "context": prior_subject.get("context")},
        )
        entity_id = entity.id
    for row, reference in ((prior, old_mention), (claim, mention)):
        row.subject_entity_id = entity_id
        reference.resolved_entity_id = entity_id
        reference.resolution_status = "resolved"
        reference.resolved_at = datetime.now(UTC).replace(tzinfo=None)
        session.add_all([row, reference])
        decision = await session.scalar(select(EntityResolutionDecision.id).where(
            EntityResolutionDecision.mention_id == reference.id,
            EntityResolutionDecision.candidate_entity_id == entity_id,
            EntityResolutionDecision.method == method,
        ))
        if not decision:
            session.add(EntityResolutionDecision(
                mention_id=reference.id, candidate_entity_id=entity_id, method=method,
                score=claim.interpretation_confidence, outcome="accepted",
                components={"explicit_reference": bool(explicit), "context_match": context_match,
                            "shared_urls": sorted(shared_urls), "user_confirmed": confirmed,
                            "supporting_claim_id": str(claim.id), "prior_claim_id": str(prior.id)},
                explanation=f"Reversible subject assignment: {method}.",
            ))
        await depend(session, claim.owner_user_id, "memory_claim", row.id, "entity", entity_id)
        await copy_context(session, from_type="memory_claim", from_id=row.id, to_type="entity", to_id=entity_id)
        await index_claim(session, row)
    claim.data = {**claim.data, "continuity_status": "linked", "prior_claim_id": str(prior.id)}
    session.add(claim)
    from app.services.dirty_scopes import mark_dirty_scope

    await mark_dirty_scope(session, owner_user_id=claim.owner_user_id, reason="subject_linked",
                           entity_ids=[entity_id], source_refs=[{"type": "memory_claim", "id": str(claim.id)}])
    await session.flush()
    return True


async def reject_subject_continuity(
    session: AsyncSession, *, owner_user_id: uuid.UUID, claim_id: uuid.UUID,
) -> bool:
    """Undo the later reference, preserving both original observations."""
    claim = await session.get(MemoryClaim, claim_id)
    if (claim is None or claim.owner_user_id != owner_user_id
            or claim.data.get("continuity_status") != "linked"):
        return False
    mention = await session.get(EntityMention, claim.subject_mention_id)
    decisions = (await session.execute(select(EntityResolutionDecision).where(
        EntityResolutionDecision.mention_id == mention.id,
        EntityResolutionDecision.method.in_([
            "explicit_context_reference", "shared_subject_url", "confirmed_subject_reference",
        ]),
    ))).scalars().all()
    for decision in decisions:
        decision.outcome = "superseded"
        session.add(decision)
    session.add(EntityResolutionDecision(
        mention_id=mention.id, candidate_entity_id=claim.subject_entity_id, method="user_constraint",
        score=1.0, outcome="rejected", explanation="User rejected this continuity assignment.",
    ))
    mention.resolved_entity_id, mention.resolution_status = None, "rejected"
    old_entity_id = claim.subject_entity_id
    claim.subject_entity_id = None
    claim.data = {**claim.data, "continuity_status": "rejected"}
    session.add_all([mention, claim])
    await index_claim(session, claim)
    from app.models.intelligence import MemorySummary
    from app.services.dirty_scopes import mark_dirty_scope
    from app.services.memory_dependencies import invalidate

    summaries = (await session.execute(select(MemorySummary.id).where(
        MemorySummary.owner_user_id == owner_user_id, MemorySummary.scope_type == "entity",
        MemorySummary.scope_id == old_entity_id, MemorySummary.is_superseded == False,
    ))).scalars().all()
    if summaries:
        await invalidate(session, owner_user_id, {("memory_summary", identifier) for identifier in summaries},
                         include_owner_memory=False)
    if old_entity_id:
        await mark_dirty_scope(session, owner_user_id=owner_user_id, reason="subject_link_rejected",
                               entity_ids=[old_entity_id], source_refs=[{"type": "memory_claim", "id": str(claim.id)}])
    await session.flush()
    return True
