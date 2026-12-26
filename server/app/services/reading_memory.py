"""Project grounded reading observations into the shared memory claim system.

A reading is an interpretation of evidence, not a second source of truth. This
module turns its observations into immutable, evidence-backed ``MemoryClaim``
rows and then hands them to the existing reconciliation service. The reading
keeps the interpretation; the claim layer owns shared knowledge and history.
"""

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.claims import ClaimEvidence, EntityMention, FactEvidence, MemoryClaim
from app.models.evidence import EvidenceSpan
from app.models.files import Commitment
from app.models.intelligence import MemoryReading
from app.services.context import copy_context, copy_policy
from app.services.evidence_authority import claim_conclusion_confidence
from app.services.ontology import ontology_registry
from app.services.textnorm import canonical_key, slugify
from app.services.textnorm import tokens as text_tokens

READING_EXTRACTOR = "core.note_reader"
READING_EXTRACTION_VERSION = 6


async def persist_reading_claims(
    session: AsyncSession,
    *,
    reading: MemoryReading,
    source_span: EvidenceSpan,
    observed_at: datetime,
    timezone_name: str,
    allow_projection: bool = True,
    allow_review: bool = True,
) -> list[MemoryClaim]:
    """Create exact spans and claims, then reconcile them as shared memory.

    Conversation readings use the same claim layer but suppress canonical task
    projection and user-facing review. They remain evidence, not obligations.
    """
    observations = [dict(item) for item in reading.observations]
    _infer_gap_subjects(observations)
    claims: list[MemoryClaim] = []
    for index, observation in enumerate(observations):
        quote = str(observation.get("quote") or "")
        time_expression = observation.get("time_expression")
        from app.services.date_phrases import (
            deadline_phrase_is_negated,
            resolve_obligation_deadline_detailed,
        )

        if time_expression and deadline_phrase_is_negated(quote, time_expression):
            # "I haven't done anything on it yet today" is progress commentary,
            # not a deadline. A negated mention must not become a due date.
            time_expression = None
        if not time_expression and (observation.get("action") or {}).get("due_expression"):
            time_expression = observation["action"]["due_expression"]
        if time_expression:
            action = observation.get("action") or observation.get("proposed_action") or {}
            resolution = resolve_obligation_deadline_detailed(
                time_expression, observed_at=observed_at, timezone_name=timezone_name,
                evidence_quote=quote,
                normalized_phrase=(
                    action.get("due_expression_normalized")
                    if action.get("due_expression") == time_expression else None
                ),
            )
            observation = {**observation, "time_expression": time_expression,
                           "resolved_time": resolution.due_at.isoformat() if resolution.due_at else None,
                           "resolved_date": resolution.due_date,
                           "time_precision": resolution.precision,
                           "time_status": resolution.status,
                           "time_flags": list(resolution.flags),
                           "time_candidates": list(resolution.candidates)}

        claim = await _claim_for_observation(
            session,
            reading=reading,
            observation=observation,
            observation_index=index,
            source_span=source_span,
            observed_at=observed_at,
            timezone_name=timezone_name,
            allow_projection=allow_projection,
            allow_review=allow_review,
        )
        if claim is None:
            continue
        claims.append(claim)
        observations[index] = {
            **observation,
            "observed_at": observed_at.isoformat(),
            "claim_id": str(claim.id),
            "claim_status": claim.reconciliation_status,
            "claim_relation_applied": bool(claim.data.get("correction_applied")),
        }
    reading.observations = observations
    session.add(reading)
    await session.flush()
    return claims


async def supersede_reading_claims(
    session: AsyncSession,
    reading: MemoryReading,
) -> int:
    """Keep a superseded reading's claims as history, not current knowledge."""
    from app.models.retrieval import SearchDocument

    claims = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.owner_user_id == reading.owner_user_id,
                MemoryClaim.extractor == READING_EXTRACTOR,
                MemoryClaim.invalidated_at.is_(None),
            )
        )
    ).scalars().all()
    superseded = 0
    for claim in claims:
        if claim.data.get("reading_id") != str(reading.id):
            continue
        claim.reconciliation_status = "superseded"
        claim.invalidated_at = datetime.now(UTC).replace(tzinfo=None)
        claim.data = {
            **claim.data,
            "superseded_reason": "reading_superseded",
            "superseded_by_reader_version": reading.reader_version,
        }
        session.add(claim)
        await session.execute(
            SearchDocument.__table__.update()
            .where(
                SearchDocument.source_type == "memory_claim",
                SearchDocument.source_id == claim.id,
            )
            .values(is_superseded=True)
        )
        superseded += 1
    await session.flush()
    return superseded


async def link_reading_claims_to_commitment(
    session: AsyncSession,
    commitment: Commitment,
) -> int:
    """Attach an already-created reading claim to the canonical obligation.

    Older pending intake decisions can still be approved after the reader
    has already attached claims to the original.
    """
    if commitment.owner_user_id is None:
        return 0
    claims = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.owner_user_id == commitment.owner_user_id,
                MemoryClaim.kind == "commitment",
                MemoryClaim.canonical_target_id.is_(None),
                MemoryClaim.invalidated_at.is_(None),
            )
        )
    ).scalars().all()
    linked = 0
    for claim in claims:
        if claim.data.get("projection_allowed") is False:
            continue
        if claim_conclusion_confidence(claim) < 0.8:
            continue
        hint = str(
            claim.data.get("commitment_title")
            or (claim.value or {}).get("title")
            or claim.data.get("statement")
            or ""
        )
        # BO: exact title only — similarity linking is a merge.
        from app.services.commitments import commitment_identity_tokens

        if commitment_identity_tokens(hint) != \
                commitment_identity_tokens(commitment.title):
            continue
        await _link_claim_to_commitment(session, claim, commitment)
        linked += 1
    return linked


async def link_reading_claims_to_user_context(
    session: AsyncSession,
    context: Any,
) -> int:
    """Attach a reading claim as evidence for an existing explicit declaration."""
    if context.owner_user_id is None:
        return 0
    claims = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.owner_user_id == context.owner_user_id,
                MemoryClaim.kind == "classification",
                MemoryClaim.canonical_target_id.is_(None),
                MemoryClaim.invalidated_at.is_(None),
            )
        )
    ).scalars().all()
    linked = 0
    for claim in claims:
        if claim.data.get("projection_allowed") is False:
            continue
        if claim_conclusion_confidence(claim) < 0.8:
            continue
        if _context_kind(claim.data.get("observation_kind")) != context.kind:
            continue
        if (claim.data.get("capture_id") != str(context.source_capture_id)
                or claim.data.get("quote") != context.content):
            continue
        await _link_claim_to_user_context(session, claim, context)
        linked += 1
    return linked


async def _claim_for_observation(
    session: AsyncSession,
    *,
    reading: MemoryReading,
    observation: dict[str, Any],
    observation_index: int,
    source_span: EvidenceSpan,
    observed_at: datetime,
    timezone_name: str,
    allow_projection: bool = True,
    allow_review: bool = True,
) -> MemoryClaim | None:
    span = await _ensure_observation_span(
        session,
        source_span,
        observation,
        owner_user_id=reading.owner_user_id,
    )
    if span is None:
        return None
    kind, predicate = _claim_shape(observation)
    value = _claim_value(observation)
    related_claim = await _related_claim(session, reading.owner_user_id, observation)
    derivation_key = _fingerprint(
        "reading-observation",
        str(reading.id),
        str(observation_index),
        str(span.id),
        READING_EXTRACTOR,
        READING_EXTRACTION_VERSION,
        ontology_registry.version,
    )
    claim = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.owner_user_id == reading.owner_user_id,
                MemoryClaim.derivation_key == derivation_key,
            )
        )
    ).scalars().first()
    if claim is not None:
        return claim
    if reading.source_type == "capture" and (kind == "commitment" or (
        related_claim is not None and (related_claim.kind == "commitment"
                                      or related_claim.canonical_target_type == "commitment")
    )):
        from app.services.commitments import action_policy

        policy = await action_policy(session, reading.owner_user_id)
        if policy != "automatic":
            allow_projection = False
        if policy == "off":
            allow_review = False
    data = {
        "reading_id": str(reading.id),
        "observation_index": observation_index,
        "observation_kind": observation.get("kind"),
        "statement": observation.get("statement"),
        "quote": observation.get("quote"),
        "proposed_quote": observation.get("proposed_quote"),
        "grounding_method": observation.get("grounding_method"),
        "grounding_score": observation.get("grounding_score"),
        "grounding_exact": observation.get("grounding_exact"),
        # Provenance of the span the reader quoted: a vision-description
        # span is model narration, not transcribed source text, and an
        # obligation proposed from it must be flagged regardless of
        # reader confidence (L19). The inbox preview reads this stamp.
        "evidence_origin": (source_span.locator or {}).get("evidence_origin"),
        "source_parser": (source_span.locator or {}).get("parser"),
        "interpretation_confidence": observation.get("interpretation_confidence"),
        "evidence_authority": observation.get("evidence_authority"),
        "authority_class": observation.get("authority_class"),
        "authority_reasons": observation.get("authority_reasons"),
        "conclusion_confidence": observation.get("conclusion_confidence"),
        "attribution": observation.get("attribution"),
        "consequence": observation.get("consequence"),
        "requires_review": observation.get("requires_review"),
        "preferred_block_minutes": observation.get("preferred_block_minutes"),
        "worth_revisiting": observation.get("worth_revisiting", False),
        "time_expression": observation.get("time_expression"),
        "resolved_date": observation.get("resolved_date"), "resolved_time": observation.get("resolved_time"),
        "time_precision": observation.get("time_precision"),
        "observed_at": observed_at.isoformat(),
        "timezone": timezone_name,
        "source_type": reading.source_type,
        "source_id": str(reading.source_id),
        "capture_id": str(reading.capture_id) if reading.capture_id else None,
        "user_communicated": reading.source_type in {"capture", "conversation_turn"}
        and observation.get("authority_class") in {None, "direct_user"},
        "verified": False,
        "relation": observation.get("relation", "unrelated"),
        "related_reading_id": observation.get("related_reading_id"),
        "related_observation_index": observation.get("related_observation_index"),
        "related_statement": observation.get("related_statement"),
        "continuity_status": "proposed" if observation.get("relation") == "continues" else None,
        "projection_allowed": allow_projection,
        "action": observation.get("action"),
        "proposed_action": observation.get("proposed_action"),
        "review_allowed": allow_review,
        "subject": observation.get("subject"),
        "information_gap": observation.get("information_gap"),
        "states": observation.get("states", []),
        "deadline_dependency": observation.get("deadline_dependency"),
        "continuity_basis": observation.get("continuity_basis"),
        "continuity_quote": observation.get("continuity_quote"),
    }
    subject = observation.get("subject")
    mention = None
    subject_span = await _ensure_observation_span(
        session, source_span, subject, owner_user_id=reading.owner_user_id,
    ) if subject else None
    if subject_span is not None:
        entity_type, known_type = ontology_registry.normalize_entity_type(subject["type"])
        mention = EntityMention(
            owner_user_id=reading.owner_user_id,
            span_id=subject_span.id,
            surface_text=subject["name"],
            normalized_text=canonical_key(subject["name"]),
            entity_type=entity_type,
            attributes={"context": subject.get("context"), "quote": subject["quote"],
                        "reading_id": str(reading.id), "ontology_type_known": known_type,
                        "raw_entity_type": subject["type"],
                        "proposed_entity_type": subject["type"]},
            confidence=_interpretation_confidence(observation),
            extractor=READING_EXTRACTOR,
            extraction_version=READING_EXTRACTION_VERSION,
            ontology_version=ontology_registry.version,
            derivation_key=_fingerprint("reading-subject", derivation_key),
        )
        session.add(mention)
        await session.flush()
        # A grounded mention is durable even when its identity is unknown.
        # Names or model-generated labels alone never establish equivalence.
        await copy_context(session, from_type="evidence_span", from_id=subject_span.id,
                           to_type="entity_mention", to_id=mention.id)
        await copy_policy(session, user_id=reading.owner_user_id,
                          from_type="evidence_span", from_id=subject_span.id,
                          to_type="entity_mention", to_id=mention.id)
    if related_claim is not None:
        relation = observation.get("relation")
        if relation in {"corrects", "contradicts"}:
            data[f"{relation}_claim_id"] = str(related_claim.id)
            data["prior_claim_id"] = str(related_claim.id)
    claim = MemoryClaim(
        owner_user_id=reading.owner_user_id,
        kind=kind,
        subject_mention_id=mention.id if mention else None,
        predicate=predicate,
        value=value,
        polarity=str(observation.get("polarity") or "positive"),
        modality=_claim_modality(observation),
        extraction_confidence=_interpretation_confidence(observation),
        interpretation_confidence=_interpretation_confidence(observation),
        evidence_authority=_evidence_authority(observation),
        authority_class=str(observation.get("authority_class") or "direct_user"),
        conclusion_confidence=_conclusion_confidence(observation),
        quality_score=_quality_score(observation),
        reconciliation_status="pending",
        extractor=READING_EXTRACTOR,
        extraction_version=READING_EXTRACTION_VERSION,
        ontology_version=ontology_registry.version,
        derivation_key=derivation_key,
        data=data,
    )
    session.add(claim)
    await session.flush()
    from app.services.memory_dependencies import depend

    await depend(session, reading.owner_user_id, "memory_reading", reading.id, "memory_claim", claim.id)
    await copy_context(
        session,
        from_type="evidence_span",
        from_id=span.id,
        to_type="memory_claim",
        to_id=claim.id,
    )
    await copy_policy(
        session,
        user_id=reading.owner_user_id,
        from_type="evidence_span",
        from_id=span.id,
        to_type="memory_claim",
        to_id=claim.id,
    )
    session.add(
        ClaimEvidence(
            claim_id=claim.id,
            span_id=span.id,
            role="correction" if related_claim is not None else "direct",
        )
    )
    for detail in (subject, observation.get("information_gap"), observation.get("deadline_dependency"),
                   *observation.get("states", [])):
        if not detail:
            continue
        context_span = await _ensure_observation_span(
            session, source_span, detail, owner_user_id=reading.owner_user_id,
        )
        if context_span is not None and context_span.id != span.id:
            existing_context = await session.scalar(select(ClaimEvidence.id).where(
                ClaimEvidence.claim_id == claim.id, ClaimEvidence.span_id == context_span.id,
                ClaimEvidence.role == "context",
            ))
            if existing_context is None:
                session.add(ClaimEvidence(claim_id=claim.id, span_id=context_span.id, role="context"))
                await session.flush()
    await session.flush()

    from app.services.subject_continuity import reconcile_subject_continuity

    await reconcile_subject_continuity(session, claim)

    if (
        allow_projection
        and (claim.conclusion_confidence or 0.0) >= 0.8
        and kind == "commitment"
        and not observation.get("action")
        and related_claim is None
    ):
        commitment = await _find_commitment(session, reading.owner_user_id, observation, None)
        if commitment is not None:
            await _link_claim_to_commitment(session, claim, commitment)
    elif (
        allow_projection
        and (claim.conclusion_confidence or 0.0) >= 0.8
        and kind == "classification"
        and observation.get("relation") in {"unrelated", "supports", "duplicates"}
    ):
        context = await _find_user_context(session, reading, observation)
        if context is not None:
            await _link_claim_to_user_context(session, claim, context)

    from app.services.reconciliation import reconcile_claim

    await reconcile_claim(
        session,
        owner_user_id=reading.owner_user_id,
        claim_id=claim.id,
        allow_state_change=allow_projection,
        allow_review=allow_review,
    )
    await session.refresh(claim)
    return claim


async def _ensure_observation_span(
    session: AsyncSession,
    source_span: EvidenceSpan,
    observation: dict[str, Any],
    *,
    owner_user_id: uuid.UUID,
) -> EvidenceSpan | None:
    quote = str(observation.get("quote") or "")
    if not quote:
        return None
    base = source_span.char_start or 0
    absolute_start = int(observation.get("char_start") or 0)
    absolute_end = int(observation.get("char_end") or 0)
    relative_start = absolute_start - base
    relative_end = absolute_end - base
    if relative_start < 0 or relative_end <= relative_start:
        return None
    if source_span.text[relative_start:relative_end] != quote:
        # The claim layer only accepts a genuine source substring.
        return None
    content_hash = _hash_text(quote)
    existing = (
        await session.execute(
            select(EvidenceSpan).where(
                EvidenceSpan.document_id == source_span.document_id,
                EvidenceSpan.char_start == absolute_start,
                EvidenceSpan.char_end == absolute_end,
                EvidenceSpan.content_hash == content_hash,
            )
        )
    ).scalars().first()
    if existing is not None:
        return existing
    maximum = (
        await session.execute(
            select(EvidenceSpan.sequence)
            .where(EvidenceSpan.document_id == source_span.document_id)
            .order_by(EvidenceSpan.sequence.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    span = EvidenceSpan(
        document_id=source_span.document_id,
        sequence=(maximum or 0) + 1,
        text=quote,
        char_start=absolute_start,
        char_end=absolute_end,
        page_number=source_span.page_number,
        bounding_box=source_span.bounding_box,
        start_seconds=source_span.start_seconds,
        end_seconds=source_span.end_seconds,
        speaker_label=source_span.speaker_label,
        structural_path=source_span.structural_path,
        locator={
            **source_span.locator,
            "parent_span_id": str(source_span.id),
            "grounding_method": observation.get("grounding_method"),
            "grounding_score": observation.get("grounding_score"),
            "proposed_quote": observation.get("proposed_quote"),
        },
        content_hash=content_hash,
    )
    session.add(span)
    await session.flush()
    await copy_context(
        session,
        from_type="evidence_span",
        from_id=source_span.id,
        to_type="evidence_span",
        to_id=span.id,
    )
    await copy_policy(
        session,
        user_id=owner_user_id,
        from_type="evidence_span",
        from_id=source_span.id,
        to_type="evidence_span",
        to_id=span.id,
    )
    return span


async def _related_claim(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    observation: dict[str, Any],
) -> MemoryClaim | None:
    if observation.get("relation") not in {"corrects", "contradicts"}:
        return None
    related_reading_id = observation.get("related_reading_id")
    related_index = observation.get("related_observation_index")
    if not isinstance(related_index, int) or isinstance(related_index, bool):
        return None
    try:
        prior_id = uuid.UUID(str(related_reading_id))
    except (TypeError, ValueError):
        return None
    prior = await session.get(MemoryReading, prior_id)
    if prior is None or prior.owner_user_id != owner_user_id:
        return None
    if not 0 <= related_index < len(prior.observations):
        return None
    claim_id = prior.observations[related_index].get("claim_id")
    if not claim_id:
        return None
    try:
        claim = await session.get(MemoryClaim, uuid.UUID(str(claim_id)))
    except (TypeError, ValueError):
        return None
    if claim is None or claim.owner_user_id != owner_user_id:
        return None
    return claim


async def _find_commitment(
    session: AsyncSession,
    owner_user_id: uuid.UUID,
    observation: dict[str, Any],
    related_claim: MemoryClaim | None,
) -> Commitment | None:
    if (
        related_claim is not None
        and related_claim.canonical_target_type == "commitment"
        and related_claim.canonical_target_id is not None
    ):
        return await session.get(Commitment, related_claim.canonical_target_id)
    value = observation.get("value") or {}
    hint = str(value.get("commitment_title") or observation.get("statement") or "")
    if not hint.strip():
        return None
    candidates = (
        await session.execute(
            select(Commitment)
            .where(
                Commitment.owner_user_id == owner_user_id,
                Commitment.status.notin_(("cancelled", "completed")),
            )
            .order_by(Commitment.created_at.desc())
            .limit(100)
        )
    ).scalars().all()
    # BO/BJ: similarity never links a claim to a commitment (that is
    # a merge by another name). Exact normalized title only; a
    # similar-but-non-exact hint stays unlinked and surfaces as a
    # possible-duplicate candidate pair for nightly adjudication.
    from app.services.commitments import commitment_identity_tokens

    wanted = commitment_identity_tokens(hint)
    exact = [c for c in candidates
             if commitment_identity_tokens(c.title) == wanted]
    return exact[0] if len(exact) == 1 else None


async def _link_claim_to_commitment(
    session: AsyncSession,
    claim: MemoryClaim,
    commitment: Commitment,
) -> None:
    claim.canonical_target_type = "commitment"
    claim.canonical_target_id = commitment.id
    claim.data = {
        **claim.data,
        "commitment_id": str(commitment.id),
        "commitment_title": commitment.title,
    }
    if claim.reconciliation_status not in {"accepted", "corroborating", "conflicting"}:
        claim.reconciliation_status = "accepted"
    session.add(claim)
    exists = (
        await session.execute(
            select(FactEvidence.id).where(
                FactEvidence.target_type == "commitment",
                FactEvidence.target_id == commitment.id,
                FactEvidence.claim_id == claim.id,
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        session.add(
            FactEvidence(
                target_type="commitment",
                target_id=commitment.id,
                claim_id=claim.id,
                role="support",
            )
        )
    await session.flush()
    from app.services.claims import index_claim

    await index_claim(session, claim)


async def _find_user_context(
    session: AsyncSession, reading: MemoryReading, observation: dict[str, Any],
) -> Any | None:
    """Only the exact declaration supports an existing profile revision."""
    from app.models.assistant_context import UserContext

    kind = _context_kind(observation.get("kind"))
    if not kind or not reading.capture_id:
        return None
    return await session.scalar(select(UserContext).where(
        UserContext.owner_user_id == reading.owner_user_id,
        UserContext.source_capture_id == reading.capture_id,
        UserContext.content == observation.get("quote"),
        UserContext.kind == kind, UserContext.is_current == True,
        UserContext.withdrawn_at.is_(None),
    ))


async def _link_claim_to_user_context(
    session: AsyncSession,
    claim: MemoryClaim,
    context: Any,
) -> None:
    claim.canonical_target_type = "user_context"
    claim.canonical_target_id = context.id
    claim.data = {
        **claim.data,
        "user_context_id": str(context.id),
        "user_context_kind": context.kind,
    }
    if claim.reconciliation_status not in {"accepted", "corroborating", "conflicting"}:
        claim.reconciliation_status = "accepted"
    session.add(claim)
    exists = (
        await session.execute(
            select(FactEvidence.id).where(
                FactEvidence.target_type == "user_context",
                FactEvidence.target_id == context.id,
                FactEvidence.claim_id == claim.id,
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        session.add(
            FactEvidence(
                target_type="user_context",
                target_id=context.id,
                claim_id=claim.id,
                role="support",
            )
        )
    await session.flush()
    from app.services.claims import index_claim

    await index_claim(session, claim)


def _context_kind(value: Any) -> str | None:
    kind = str(value or "")
    return kind if kind in {"background", "goal", "instruction", "preference", "decision"} else None


def _claim_shape(observation: dict[str, Any]) -> tuple[str, str]:
    kind = str(observation.get("kind") or "statement")
    if kind == "commitment" or (observation.get("action") or {}).get("intent") == "obligation":
        return "commitment", "scheduled_for"
    if kind == "measurement":
        metric = (observation.get("value") or {}).get("metric") or "measurement"
        return "measurement", _slug(str(metric))
    return "classification", f"reading.{_slug(kind)}"


def _claim_value(observation: dict[str, Any]) -> dict[str, Any]:
    value = dict(observation.get("value") or {})
    value.update(
        {
            "statement": observation.get("statement"),
            "kind": observation.get("kind"),
            "attribution": observation.get("attribution"),
            "time_expression": observation.get("time_expression"),
            "resolved_date": observation.get("resolved_date"),
            "resolved_time": observation.get("resolved_time"),
            "time_precision": observation.get("time_precision"),
        }
    )
    if observation.get("action"):
        value["title"] = observation["action"]["title"]
    if observation.get("kind") == "commitment":
        value.setdefault("title", value.get("commitment_title") or observation.get("statement"))
    return value


def _claim_modality(observation: dict[str, Any]) -> str:
    modality = str(observation.get("modality") or "asserted")
    if modality in {"asserted", "reported"}:
        return "asserted"
    if modality in {"possible", "uncertain"}:
        return "possible"
    if modality in {"planned", "requested", "inferred"}:
        return modality
    return "asserted"


def _interpretation_confidence(observation: dict[str, Any]) -> float:
    value = observation.get("interpretation_confidence")
    if value is None:
        value = observation.get("confidence")
    return round(min(1.0, max(0.0, float(value or 0.0))), 4)


def _evidence_authority(observation: dict[str, Any]) -> float:
    value = observation.get("evidence_authority")
    return round(min(1.0, max(0.0, float(value if value is not None else 1.0))), 4)


def _conclusion_confidence(observation: dict[str, Any]) -> float:
    value = observation.get("conclusion_confidence")
    if value is None:
        # A legacy observation made before authority was separated keeps its
        # evidence quality as the conservative factual estimate.
        return _quality_score(observation)
    return round(min(1.0, max(0.0, float(value))), 4)


def _quality_score(observation: dict[str, Any]) -> float:
    grounding = 1.0 if observation.get("grounding_exact") else float(
        observation.get("grounding_score") or 0.0
    )
    interpretation = _interpretation_confidence(observation)
    quality = 0.7 * grounding + 0.3 * interpretation
    if not observation.get("grounding_exact"):
        quality = min(quality, 0.9)
    return round(min(1.0, max(0.0, quality)), 4)


def _commitment_similarity(left: str, right: str) -> float:
    left_tokens = _tokens(left)
    right_tokens = _tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    overlap = len(left_tokens & right_tokens)
    if overlap == 0:
        return 0.0
    score = overlap / min(len(left_tokens), len(right_tokens))
    if overlap == 1 and min(len(left_tokens), len(right_tokens)) > 1:
        return 0.0
    return score


def _same_commitment_hint(left: str, right: str) -> bool:
    return _commitment_similarity(left, right) >= 0.6


def _infer_gap_subjects(observations: list[dict[str, Any]]) -> None:
    """Recover an unknown's event subject from the deadline that depends on it.

    The reader is asked to use the same event name for an information gap and the
    obligation tied to it. When the model records the dependency but leaves the
    unknown subjectless, the reading still names the event in the user's words, so
    attach it deterministically. Without a subject context the authorized lookup
    cannot know which records are in scope, so the unknown would be stranded.
    """
    dependencies = [
        observation["deadline_dependency"]
        for observation in observations
        if observation.get("deadline_dependency")
    ]
    for observation in observations:
        gap = observation.get("information_gap")
        if not gap or observation.get("subject"):
            continue
        names = [str(gap.get("question") or ""), *[str(item) for item in (gap.get("affects") or [])]]
        for dependency in dependencies:
            subject_name = dependency.get("subject_name")
            if not subject_name or not any(_same_commitment_hint(name, subject_name) for name in names):
                continue
            observation["subject"] = {
                "name": subject_name,
                "type": "event",
                "context": dependency.get("context"),
                "quote": dependency.get("quote"),
                "char_start": dependency.get("char_start"),
                "char_end": dependency.get("char_end"),
            }
            break


def _tokens(value: str) -> set[str]:
    return set(text_tokens(value))


def _slug(value: str) -> str:
    normalized = slugify(value, separator="_")
    return normalized or "observation"


def _fingerprint(*parts: object) -> str:
    payload = "\x1f".join(str(part) for part in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def remember_declaration(
    session: AsyncSession, claim: MemoryClaim, *, prior_claim: MemoryClaim | None = None,
) -> bool:
    """Version only direct, grounded declarations. Corrections must cite their predecessor."""
    from app.models.assistant_context import UserContext
    from app.models.captures import Capture
    from app.models.planning import PlanningProfile
    from app.services.assistant_context import declare_user_context
    from app.services.commitments import action_policy
    from app.services.context import capture_processable, target_visible
    from app.services.intake import _utcnow

    data = claim.data
    kind = _context_kind(data.get("observation_kind"))
    if (not kind or data.get("source_type") != "capture" or not data.get("capture_id")
            or not data.get("projection_allowed") or data.get("requires_review")
            or claim.modality != "asserted" or data.get("attribution") or claim.polarity != "positive"
            or claim.authority_class != "direct_user" or not data.get("grounding_exact")
            or claim_conclusion_confidence(claim) < 0.8 or not data.get("quote")):
        return False
    capture = await session.get(Capture, uuid.UUID(data["capture_id"]))
    from app.services.intake import capture_text_provenance

    if capture is not None and capture_text_provenance(capture)[0] != "user":
        # Agent/source text never auto-versions a standing declaration,
        # even if a legacy claim was labelled direct_user.
        return False
    if (not capture or capture.user_id != claim.owner_user_id or not capture_processable(capture)
            or capture.captured_at < _utcnow() - timedelta(days=90)
            or await action_policy(session, capture.user_id) != "automatic"
            or not await target_visible(session, user_id=capture.user_id, area_id=None,
                                        target_type="capture", target_id=capture.id)):
        return False
    quote = data["quote"]
    minutes = data.get("preferred_block_minutes") if kind == "preference" else None
    if minutes and str(minutes) not in re.findall(r"\d+", quote):
        minutes = None
    key = "study_block_minutes" if minutes else hashlib.sha256(quote.encode()).hexdigest()[:24]
    if prior_claim:
        prior = await session.get(UserContext, prior_claim.canonical_target_id)
        if (not prior or prior.owner_user_id != capture.user_id or prior.kind != kind
                or prior.area_id is not None or prior.visibility != "global" or not prior.is_current
                or prior_claim.invalidated_at or prior.observed_at >= capture.captured_at
                or str(prior.source_capture_id) != prior_claim.data.get("capture_id")
                or not await target_visible(session, user_id=capture.user_id, area_id=None,
                                            target_type="capture", target_id=prior.source_capture_id)):
            return False
        key = prior.key
    record = await declare_user_context(
        session, owner_user_id=capture.user_id, kind=kind, key=key, content=quote,
        source_capture_id=capture.id, observed_at=capture.captured_at,
    )
    await _link_claim_to_user_context(session, claim, record)
    if record.is_current and minutes:
        profile = await session.scalar(select(PlanningProfile).where(PlanningProfile.owner_user_id == capture.user_id))
        profile = profile or PlanningProfile(owner_user_id=capture.user_id, timezone=capture.timezone or "UTC")
        profile.data = {**profile.data, "block_preference_context_id": str(record.id),
                        "block_preference_baseline": profile.data.get(
                            "block_preference_baseline", profile.preferred_block_minutes)}
        profile.preferred_block_minutes = [minutes]
        profile.updated_at = _utcnow()
        session.add(profile)
    return True


async def reconcile_reading_actions(
    session: AsyncSession, *, reading: MemoryReading, capture: Any, approved: bool = False,
) -> dict[str, Any]:
    """Bridge the general reader to shared work; ordinary memory is unaffected."""
    from app.core.lifecycle_lock import lock_memory
    from app.services.commitments import reconcile_reading_commitment
    from app.services.context import capture_processable, lineage_permits

    await lock_memory(session, capture.user_id)
    await session.refresh(capture)
    if (not capture_processable(capture)
            or not await lineage_permits(session, capture.user_id, "capture", capture.id, None, processing=True)
            or reading.is_superseded
            or reading.source_type != "capture" or reading.capture_id != capture.id
            or reading.owner_user_id != capture.user_id):
        return {"status": "skipped", "commitment_ids": []}
    from app.services.commitments import action_policy

    if await action_policy(session, capture.user_id) == "off" and not approved:
        result = {"status": "disabled", "commitment_ids": [], "review_required": False}
        capture.classification = {**capture.classification, "actions": result}
        reading.coverage = {**reading.coverage, "actions": result}
        session.add(capture)
        session.add(reading)
        return result
    from app.services import capture_hooks

    # Let optional lenses recognize the source before copying its context to
    # shared work. Core never names or requires any particular Life Area.
    await capture_hooks.note_context(session, capture, capture.text_content or "")
    from app.services.intake import capture_text_provenance

    # Route provenance wins over any stored observation label: agent/
    # source captures cannot auto-track, whatever authority_class says.
    source_authored = capture_text_provenance(capture)[0] != "user"
    linked = []
    observations = [dict(item) for item in reading.observations]
    for index, observation in enumerate(observations):
        if (source_authored
                or observation.get("modality") not in {"asserted", "requested", "planned"}
                or observation.get("attribution") or observation.get("polarity") == "negative"
                or observation.get("authority_class") != "direct_user"
                or not observation.get("grounding_exact")
                or _conclusion_confidence(observation) < 0.8):
            continue
        if not observation.get("claim_id"):
            continue
        claim = await session.get(MemoryClaim, uuid.UUID(observation["claim_id"]))
        if claim is None or claim.invalidated_at or claim.reconciliation_status not in {"accepted", "corroborating"}:
            continue
        if observation.get("kind") in {"preference", "decision", "goal"}:
            if not claim.data.get("correction_applied"):
                await remember_declaration(session, claim)
            continue
        action = observation.get("action")
        if not action or action.get("intent") not in {"obligation", "completed"}:
            continue
        if (observation.get("kind") in {"event", "idea", "question", "plan"}
                and action.get("intent") != "completed"):
            continue
        record = await reconcile_reading_commitment(
            session, capture=capture, reading=reading, claim=claim, proposal=action,
            force_review=bool(observation.get("requires_review")), approved=approved,
        )
        if record:
            linked.append(str(record.id))
            observations[index]["commitment_id"] = str(record.id)
            if claim.data.get("independent_target"):
                continue
            from app.services import capture_hooks

            context = await capture_hooks.note_context(
                session, capture, f"{action.get('context') or ''} {action['title']} {observation.get('quote') or ''}",
            )
            await capture_hooks.attach_task(session, capture, record, context)
    # Safety net: a third-party obligation quoted in the user's own note
    # (teacher email pasted in, forwarded deadline) is reported/attributed,
    # so the direct-user auto-track gate above skips it. It must land in
    # the Inbox like any source obligation — never silently vanish.
    from app.models.context import MemoryPolicy
    from app.services.inbox import closure_candidate, review_source_obligation_claim

    policy = (await session.execute(select(MemoryPolicy).where(
        MemoryPolicy.user_id == capture.user_id,
        MemoryPolicy.target_type == "capture",
        MemoryPolicy.target_id == capture.id,
    ))).scalars().first()
    area_id = None
    if policy is not None and policy.visibility == "selected_areas" \
            and policy.allowed_area_ids:
        try:
            area_id = uuid.UUID(str(sorted(policy.allowed_area_ids)[0]))
        except ValueError:
            area_id = None
    for observation in observations:
        action = observation.get("action") or {}
        # Fuzzy-grounded / intent-misclassified claims also reach the
        # Inbox (flagged, bulk-blocked); review_source_obligation_claim
        # decides whether they are obligation-bearing at all.
        if (observation.get("kind") not in {
                    "commitment", "obligation", "open_loop", "event",
                    "statement"}
                or (observation.get("polarity") == "negative"
                    and observation.get("kind") != "statement")
                or observation.get("commitment_id")
                or not observation.get("claim_id")
                or not (source_authored
                        or observation.get("modality") == "reported"
                        or observation.get("attribution")
                        or observation.get("authority_class") != "direct_user")):
            continue
        if observation.get("kind") == "statement" and not (
                closure_candidate(observation.get("statement"))
                or closure_candidate(observation.get("quote"))):
            continue  # plain statements are memory, not Inbox work
        claim = await session.get(MemoryClaim, uuid.UUID(observation["claim_id"]))
        if claim is None or claim.invalidated_at \
                or claim.reconciliation_status in {"rejected", "superseded"}:
            continue
        if not claim.data.get("proposed_action"):
            claim.data = {**claim.data, "proposed_action": action}
            session.add(claim)
            await session.flush()
        await review_source_obligation_claim(
            session, owner=capture.user_id, claim=claim,
            capture_id=capture.id, area_id=area_id,
        )
    reading.observations = observations
    review_ids = set()
    for observation in observations:
        if observation.get("claim_id"):
            claim = await session.get(MemoryClaim, uuid.UUID(observation["claim_id"]))
            if claim and claim.data.get("action_review_id") and not approved:
                review_ids.add(claim.data["action_review_id"])
    unmatched = any((item.get("action") or {}).get("intent") == "completed"
                    and not item.get("commitment_id") for item in observations)
    result = {"status": "completed", "commitment_ids": sorted(set(linked)), "completion_unmatched": unmatched,
              "review_required": bool(review_ids), "review_ids": sorted(review_ids)}
    if linked and (approved or reading.coverage.get("actions", {}).get("status") != "completed"):
        from app.services.planning import regenerate_current_plan

        await regenerate_current_plan(session, capture.user_id)
    reading.coverage = {**reading.coverage, "actions": result}
    capture.classification = {**capture.classification, "actions": result}
    session.add(reading)
    session.add(capture)
    await session.flush()
    return result
