import json
import re
import uuid
from datetime import UTC, date, datetime, time

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.claims import FactEvidence, MemoryClaim
from app.models.context import ReviewItem
from app.services.dirty_scopes import mark_dirty_scope
from app.services.evidence_authority import (
    AUTHORITATIVE_RECORD,
    DIRECT_USER,
    claim_authority_class,
    claim_conclusion_confidence,
    claim_evidence_authority,
    claim_interpretation_confidence,
)
from app.services.textnorm import canonical_key


async def reconcile_claim(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    claim_id: uuid.UUID,
    allow_state_change: bool = True,
    allow_review: bool = True,
) -> MemoryClaim | None:
    """Conservatively reconcile one grounded claim against accepted memory."""
    claim = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.id == claim_id,
                MemoryClaim.owner_user_id == owner_user_id,
            )
        )
    ).scalar_one_or_none()
    if claim is None:
        return None
    if claim.reconciliation_status not in ("pending", "review"):
        return claim
    conclusion = claim_conclusion_confidence(claim)

    correction_id = claim.data.get("corrects_claim_id") or claim.data.get(
        "contradicts_claim_id"
    )
    if correction_id:
        handled = await _reconcile_correction(
            session,
            claim,
            str(correction_id),
            allow_state_change=allow_state_change,
            allow_review=allow_review,
        )
        if handled:
            await mark_dirty_scope(
                session,
                owner_user_id=owner_user_id,
                reason="claim_corrected",
                occurred_from=claim.valid_from,
                occurred_until=claim.valid_until,
                source_refs=[{"type": "memory_claim", "id": str(claim.id)}],
                materiality=conclusion,
            )
            await session.flush()
            from app.services.claims import index_claim

            await index_claim(session, claim)
            return claim

    candidate_peers = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.owner_user_id == owner_user_id,
                MemoryClaim.id != claim.id,
                MemoryClaim.predicate == claim.predicate,
                MemoryClaim.reconciliation_status.in_(("accepted", "corroborating")),
                MemoryClaim.invalidated_at.is_(None),
            )
        )
    ).scalars().all()
    # Action proposals are not competing atomic factual values: one note can
    # add steps or report progress on the same obligation. The shared action
    # reconciler validates their identity, deadlines and state changes.
    observed_states = claim.data.get("states") or []
    point_observation = observed_states and all(
        state.get("temporal_scope") == "at_observation" for state in observed_states
    )
    # Walls (AY): corroboration/conflict never crosses a subject
    # partition, and quarantined (unknown) claims corroborate nothing
    # while a wall exists — otherwise a proxy claim could confirm/
    # conflict a self claim and leak its existence through the verdict.
    # Wall-free (single-subject account, the common case) unknown is
    # just untagged legacy and reconciles as before AY.
    from app.services.subjects import walls_active

    unknown_ok = claim.subject_kind != "unknown" or not await walls_active(
        session, owner_user_id)
    peers = [] if claim.data.get("action") or point_observation else [
        peer for peer in candidate_peers
        if _same_claim_subject(peer, claim)
        and (peer.subject_id, peer.subject_kind)
        == (claim.subject_id, claim.subject_kind)
        and unknown_ok
    ]
    overlapping = [peer for peer in peers if _overlaps(peer, claim)]
    same = [peer for peer in overlapping if _same_object_or_value(peer, claim)]
    if same and conclusion >= 0.8:
        canonical = next(
            (
                peer
                for peer in same
                if peer.canonical_target_type is not None and peer.canonical_target_id is not None
            ),
            None,
        )
        claim.reconciliation_status = "corroborating"
        if canonical is not None:
            claim.canonical_target_type = canonical.canonical_target_type
            claim.canonical_target_id = canonical.canonical_target_id
            await _attach_fact_evidence(session, claim)
        session.add(claim)
    elif overlapping and conclusion >= 0.8:
        claim.reconciliation_status = "conflicting"
        session.add(claim)
        if allow_review:
            await _review_conflict(
                session,
                claim,
                overlapping,
                "Two grounded claims overlap in time but disagree.",
            )
    elif conclusion >= 0.8:
        # Reconciliation accepts the claim layer, but canonical projection is a
        # separate deterministic action. No entity/relation is invented here.
        claim.reconciliation_status = "accepted"
        session.add(claim)
    else:
        # Keep the interpretation, but do not promote it into accepted memory.
        # Ordinary low-confidence observations stay searchable and quiet.
        claim.reconciliation_status = "review"
        claim.data = {
            **claim.data,
            "review_reason": "conclusion_confidence_below_auto_accept",
            "auto_accept_threshold": 0.8,
        }
        session.add(claim)
        if allow_review and _needs_review(claim) and not (
            claim.data.get("observation_kind") in {"correction", "contradiction"}
            and correction_id is None
        ):
            # Corrections without a prior target already surface through the
            # reading-level review item; do not duplicate the interruption.
            await _review_confirmation(
                session,
                claim,
                "LifeLog read this as something you need to do, but its confidence "
                "is below the automatic threshold. Confirm it or dismiss it.",
            )

    await mark_dirty_scope(
        session,
        owner_user_id=owner_user_id,
        reason="claim_reconciled",
        occurred_from=claim.valid_from,
        occurred_until=claim.valid_until,
        entity_ids=[
            value
            for value in (claim.subject_entity_id, claim.object_entity_id)
            if value is not None
        ],
        source_refs=[{"type": "memory_claim", "id": str(claim.id)}],
        materiality=conclusion,
    )
    # Impl J: a reconciled structure-bearing claim (works_at/attends/...)
    # feeds the inference claims signal group on the next trigger pass.
    from app.services.inference import PREDICATE_KINDS

    if claim.predicate in PREDICATE_KINDS:
        from app.services.inference_wiring import request_inference

        await request_inference(
            session, owner_user_id=owner_user_id, reason="inference:claims")
    await session.flush()
    from app.services.claims import index_claim

    await index_claim(session, claim)
    return claim


async def _reconcile_correction(
    session: AsyncSession,
    claim: MemoryClaim,
    correction_id: str,
    *,
    allow_state_change: bool = True,
    allow_review: bool = True,
) -> bool:
    """Apply a grounded later observation to its prior claim without erasing it."""
    try:
        prior_id = uuid.UUID(correction_id)
    except (TypeError, ValueError):
        return False
    prior = await session.get(MemoryClaim, prior_id)
    if prior is None or prior.owner_user_id != claim.owner_user_id:
        return False
    relation = "corrects" if claim.data.get("corrects_claim_id") else "contradicts"
    interpretation = claim_interpretation_confidence(claim)
    authority = claim_evidence_authority(claim)
    conclusion = claim_conclusion_confidence(claim)
    # A correction is a factual state change, not merely a well-read sentence.
    # It must clear the factual-confidence bar, not only the interpretation bar.
    auto_apply = conclusion >= 0.75 and interpretation >= 0.7 and authority >= 0.7
    if not allow_state_change:
        # Conversation evidence can inform the claim layer, but this milestone
        # never mutates obligations or edits earlier knowledge silently.
        claim.reconciliation_status = "conflicting"
        claim.data = {
            **claim.data,
            "correction_applied": False,
            "state_change_suppressed": True,
        }
        session.add(claim)
        if allow_review:
            await _review_conflict(
                session,
                claim,
                [prior],
                "A later observation would change earlier memory, but this source "
                "is not allowed to change it automatically.",
            )
        return True
    if (
        auto_apply
        and prior.canonical_target_type is None
        and claim.kind in {"commitment", "classification"}
    ):
        from app.services.reading_memory import _find_commitment

        commitment = await _find_commitment(
            session,
            claim.owner_user_id,
            {
                "statement": claim.data.get("statement"),
                "value": claim.value or {},
            },
            None,
        )
        if commitment is not None:
            prior.canonical_target_type = "commitment"
            prior.canonical_target_id = commitment.id
            session.add(prior)
    if prior.canonical_target_type == "commitment" and prior.canonical_target_id:
        from app.models.files import Commitment

        commitment = await session.get(Commitment, prior.canonical_target_id)
        stored_at = _parse_datetime((commitment.data or {}).get("deadline_observed_at")) if commitment else None
        observed_at = _parse_datetime(claim.data.get("observed_at"))
        if stored_at is not None and observed_at is not None and observed_at < stored_at:
            # A late-arriving older observation must not overwrite a newer one,
            # even when its own factual confidence is limited.
            claim.reconciliation_status = "superseded"
            claim.invalidated_at = _now()
            claim.data = {
                **claim.data,
                "correction_applied": False,
                "superseded_reason": "older_than_applied_deadline_observation",
                "applied_deadline_observed_at": stored_at.isoformat(),
            }
            session.add(claim)
            await _mark_claim_search_superseded(session, claim.id)
            return True
        if (
            auto_apply
            and commitment is not None
            and (commitment.data or {}).get("source_verified")
            and claim_authority_class(claim) != AUTHORITATIVE_RECORD
        ):
            # A verified source record and a user-reported claim disagree.
            # Preserve both and ask; never silently discard either authority.
            claim.reconciliation_status = "conflicting"
            claim.data = {
                **claim.data,
                "correction_applied": False,
                "authority_conflict": True,
                "authority_conflict_reason": (
                    "A user-reported change disagrees with a verified source record."
                ),
                "source_verified_due_at": (
                    commitment.due_at.isoformat() if commitment.due_at else None
                ),
            }
            session.add(claim)
            if allow_review:
                await _review_conflict(
                    session,
                    claim,
                    [prior],
                    "A reported change disagrees with a verified source record. "
                    "Both are preserved until you choose.",
                )
            return True
    if relation == "contradicts" and claim.data.get("observation_kind") != "correction":
        # A contradiction is preserved for review; do not silently pick a winner.
        claim.reconciliation_status = "conflicting"
        session.add(claim)
        if allow_review:
            await _review_conflict(
                session,
                claim,
                [prior],
                "A later note contradicts earlier memory; both interpretations are preserved.",
            )
        return True
    if auto_apply and prior.canonical_target_type == "user_context":
        from app.services.reading_memory import remember_declaration

        # A cited, later declaration can create a new version. Never attach the
        # replacement as corroboration for the earlier version.
        if (relation == "corrects" and prior.canonical_target_id
                and await remember_declaration(session, claim, prior_claim=prior)):
            prior.reconciliation_status = "superseded"
            prior.invalidated_at = _now()
            session.add(prior)
            await _mark_claim_search_superseded(session, prior.id)
            await _annotate_prior_reading(session, prior, claim, relation)
            claim.reconciliation_status = "accepted"
            claim.data = {**claim.data, "correction_applied": True}
            session.add(claim)
            return True
        claim.reconciliation_status = "conflicting"
        session.add(claim)
        if allow_review:
            await _review_conflict(
                session,
                claim,
                [prior],
                "A later note may change an explicit preference, goal, or decision.",
            )
        return True
    if not auto_apply:
        claim.reconciliation_status = "conflicting"
        session.add(claim)
        if allow_review:
            await _review_conflict(
                session,
                claim,
                [prior],
                "A later note appears to correct earlier memory, but confidence is limited.",
            )
        return True

    if (
        claim.polarity == "negative"
        and prior.canonical_target_type == "commitment"
        and prior.canonical_target_id is not None
    ):
        from app.models.files import Commitment
        from app.services.date_phrases import resolve_obligation_deadline_detailed

        commitment = await session.get(Commitment, prior.canonical_target_id)
        value = claim.value or {}
        replacement_due = _parse_datetime(value.get("due_at"))
        time_expression = value.get("time_expression") or claim.data.get("time_expression")
        replacement_date = None
        if replacement_due is None and time_expression:
            replacement = resolve_obligation_deadline_detailed(
                str(time_expression),
                observed_at=_parse_datetime(claim.data.get("observed_at")) or _now(),
                timezone_name=str(claim.data.get("timezone") or "UTC"),
            )
            replacement_due, replacement_date = replacement.due_at, replacement.due_date
        if (
            commitment is not None
            and (commitment.due_at is not None or commitment.data.get("due_date"))
            and ((replacement_due is None and replacement_date is None) or (
                replacement_due == commitment.due_at and replacement_date == commitment.data.get("due_date")
            ))
        ):
            # "It is not due tomorrow" withdraws the old deadline but does not
            # establish a new one. Do not write the denied date back as a
            # correction; preserve the disagreement for review.
            claim.reconciliation_status = "conflicting"
            claim.data = {
                **claim.data,
                "correction_applied": False,
                "correction_rejected_reason": "negative_correction_without_replacement",
            }
            session.add(claim)
            if allow_review:
                await _review_conflict(
                    session,
                    claim,
                    [prior],
                    "A correction denies the earlier deadline but does not provide a "
                    "replacement. Both are preserved until you choose.",
                )
            return True

    prior.reconciliation_status = "superseded"
    prior.invalidated_at = _now()
    session.add(prior)
    await _mark_claim_search_superseded(session, prior.id)
    await _annotate_prior_reading(session, prior, claim, relation)
    claim.reconciliation_status = "accepted"
    claim.data = {
        **claim.data,
        "correction_applied": True,
        "relation": relation,
        "prior_claim_id": str(prior.id),
    }
    session.add(claim)
    if prior.canonical_target_type is not None and prior.canonical_target_id is not None:
        claim.canonical_target_type = prior.canonical_target_type
        claim.canonical_target_id = prior.canonical_target_id
        await _attach_fact_evidence(session, claim)
        if prior.canonical_target_type == "commitment":
            await _apply_commitment_correction(session, claim, prior)
        else:
            await _invalidate_projection_if_unsupported(session, prior)
    return True


async def _annotate_prior_reading(
    session: AsyncSession,
    prior: MemoryClaim,
    claim: MemoryClaim,
    relation: str,
) -> None:
    """Keep the reading-level interpretation visibly corrected, not rewritten."""
    reading_id = prior.data.get("reading_id")
    observation_index = prior.data.get("observation_index")
    if not reading_id or not isinstance(observation_index, int):
        return
    try:
        prior_reading_id = uuid.UUID(str(reading_id))
    except (TypeError, ValueError):
        return
    from app.models.intelligence import MemoryReading
    from app.services.note_reading import _search_content
    from app.services.retrieval import upsert_search_document

    prior_reading = await session.get(MemoryReading, prior_reading_id)
    if prior_reading is None or prior_reading.owner_user_id != prior.owner_user_id:
        return
    observations = [dict(item) for item in prior_reading.observations]
    if not 0 <= observation_index < len(observations):
        return
    observations[observation_index] = {
        **observations[observation_index],
        "status": "corrected" if relation == "corrects" else "contradicted",
        "corrected_by_reading_id": claim.data.get("reading_id"),
        "corrected_by_claim_id": str(claim.id),
        "corrected_by_quote": claim.data.get("quote"),
        "corrected_at": _now().isoformat(),
    }
    prior_reading.observations = observations
    prior_reading.updated_at = _now()
    session.add(prior_reading)
    await session.flush()
    document = await upsert_search_document(
        session,
        source_type="memory_reading",
        source_id=prior_reading.id,
        title="Note reading",
        content=_search_content(prior_reading)[:12000],
        occurred_at=prior_reading.created_at,
        metadata={
            "owner_user_id": str(prior_reading.owner_user_id),
            "capture_id": (
                str(prior_reading.capture_id) if prior_reading.capture_id else None
            ),
            "reading_id": str(prior_reading.id),
            "observation_count": len(prior_reading.observations),
            "reader_version": prior_reading.reader_version,
        },
    )
    if document.is_superseded != prior_reading.is_superseded:
        document.is_superseded = prior_reading.is_superseded
        session.add(document)
        await session.flush()
    # Keep the old projection addressable but visibly historical.
    await _mark_claim_search_superseded(session, prior.id)


async def _apply_commitment_correction(
    session: AsyncSession,
    claim: MemoryClaim,
    prior: MemoryClaim,
) -> None:
    """Update the canonical obligation while retaining reported provenance."""
    from app.models.files import Commitment
    from app.services.commitments import ensure_due_reminder, record_schedule_change
    from app.services.date_phrases import resolve_obligation_deadline_detailed

    if claim.canonical_target_id is None:
        return
    commitment = await session.get(Commitment, claim.canonical_target_id)
    if commitment is None:
        return
    value = claim.value or {}
    previous_due_at = commitment.due_at
    previous_not_before = commitment.not_before
    observed_at = _parse_datetime(claim.data.get("observed_at")) or _now()
    due_at = _parse_datetime(value.get("due_at"))
    due_date = None
    previous_due_date = commitment.data.get("due_date")
    time_expression = value.get("time_expression") or claim.data.get("time_expression")
    resolution = None
    if due_at is None and time_expression:
        resolution = resolve_obligation_deadline_detailed(
            str(time_expression),
            observed_at=observed_at,
            timezone_name=str(claim.data.get("timezone") or "UTC"),
        )
        due_at, due_date, precision = resolution.due_at, resolution.due_date, resolution.precision
        claim.data = {
            **claim.data,
            "resolved_due_at": due_at.isoformat() if due_at else None, "resolved_due_date": due_date,
            "date_precision": precision, **resolution.as_data(),
        }
    attribution = claim.data.get("attribution")
    authority_class = claim_authority_class(claim)
    conclusion = claim_conclusion_confidence(claim)
    user_confirmed = authority_class == DIRECT_USER and not attribution
    common = {
        "source": "note_reading_correction",
        "reported_by": attribution,
        "user_confirmed": user_confirmed,
        "authority_class": authority_class,
        "interpretation_confidence": claim_interpretation_confidence(claim),
        "evidence_authority": claim_evidence_authority(claim),
        "conclusion_confidence": conclusion,
        "correction_claim_id": str(claim.id),
        "correction_reading_id": claim.data.get("reading_id"),
        "correction_quote": claim.data.get("quote"),
        "deadline_observed_at": observed_at.isoformat(),
    }
    if due_at is not None or due_date is not None:
        commitment.due_at = due_at
        commitment.data = {**commitment.data, "due_date": due_date,
                           "date_precision": "date" if due_date else "exact",
                           **(resolution.as_data() if resolution else {}),
                           "date_needs_review": bool(resolution and resolution.needs_review),
                           "original_due_phrase": time_expression,
                           "deadline_timezone": str(claim.data.get("timezone") or "UTC")}
        if due_at is not None and commitment.not_before is not None and due_at < commitment.not_before:
            commitment.not_before = due_at
        commitment.confidence = min(
            float(commitment.confidence or 1.0),
            conclusion,
        )
        await record_schedule_change(
            session,
            commitment,
            previous_due_at,
            previous_not_before,
            origin="source",
            observed_at=observed_at, previous_due_date=previous_due_date,
        )
        commitment.data = {
            **commitment.data,
            **common,
            "due_at_unresolved": False,
        }
        session.add(commitment)
        await ensure_due_reminder(
            session,
            commitment,
            payload={
                "memory_claim_id": str(claim.id),
                "reported_by": attribution,
                "user_confirmed": user_confirmed,
            },
        )
    else:
        commitment.data = {
            **commitment.data,
            **common,
            "deadline_phrase": time_expression,
            "due_at_unresolved": True,
        }
        session.add(commitment)
    claim.value = {
        **(claim.value or {}),
        "title": commitment.title,
        "due_at": commitment.due_at.isoformat() if commitment.due_at else None,
        "due_date": commitment.data.get("due_date"),
    }
    claim.data = {**claim.data, "commitment_id": str(commitment.id)}
    session.add(claim)
    await session.flush()


def _overlaps(left: MemoryClaim, right: MemoryClaim) -> bool:
    # Fixed bounds in the same naive-UTC representation as claim validity.
    lower = datetime(1, 1, 1)
    upper = datetime(9999, 12, 31, 23, 59, 59, 999999)
    left_start = left.valid_from or lower
    left_end = left.valid_until or upper
    right_start = right.valid_from or lower
    right_end = right.valid_until or upper
    return left_start <= right_end and right_start <= left_end


def _same_object_or_value(left: MemoryClaim, right: MemoryClaim) -> bool:
    if left.object_entity_id is not None or right.object_entity_id is not None:
        return left.object_entity_id == right.object_entity_id
    return json.dumps(left.value, sort_keys=True, default=str) == json.dumps(
        right.value,
        sort_keys=True,
        default=str,
    ) and left.polarity == right.polarity


def _same_claim_subject(left: MemoryClaim, right: MemoryClaim) -> bool:
    """Avoid treating unrelated subjectless claims as contradictions."""
    if left.kind != right.kind:
        return False
    if left.subject_entity_id is not None or right.subject_entity_id is not None:
        return left.subject_entity_id == right.subject_entity_id
    if left.subject_mention_id is not None or right.subject_mention_id is not None:
        return left.subject_mention_id == right.subject_mention_id
    if left.kind == "commitment":
        left_title = " ".join(str((left.value or {}).get("title") or "").casefold().split())
        right_title = " ".join(str((right.value or {}).get("title") or "").casefold().split())
        return bool(left_title and left_title == right_title)
    return False


async def _attach_fact_evidence(session: AsyncSession, claim: MemoryClaim) -> None:
    if (claim.canonical_target_type is None or claim.canonical_target_id is None
            or claim.data.get("independent_target")):
        return
    exists = (
        await session.execute(
            select(FactEvidence.id).where(
                FactEvidence.target_type == claim.canonical_target_type,
                FactEvidence.target_id == claim.canonical_target_id,
                FactEvidence.claim_id == claim.id,
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        session.add(
            FactEvidence(
                target_type=claim.canonical_target_type,
                target_id=claim.canonical_target_id,
                claim_id=claim.id,
                role="corroboration",
            )
        )


def _needs_review(claim: MemoryClaim) -> bool:
    """Only consequential or explicitly flagged ambiguity should interrupt."""
    data = claim.data or {}
    return bool(
        data.get("requires_review")
        or str(data.get("consequence") or "none") in {"medium", "high"}
        or claim.kind in {"commitment", "measurement"}
    )


def _claim_title(claim: MemoryClaim) -> str:
    value = claim.value or {}
    return str(
        value.get("title")
        or value.get("commitment_title")
        or claim.data.get("statement")
        or claim.predicate
    ).strip()


_CLOSURE_WORDS = re.compile(
    r"\bcancell?ed\b|\bcancellation\b|\bcalled off\b|\bno longer due\b"
    r"|\bdo not (?:hand|turn) in\b|\bdon'?t (?:hand|turn) in\b"
    r"|\bnot required\b|\bwithdrawn\b|\bcompleted\b|\bfinished\b",
    re.I,
)


def _source_lane_owns_obligation(claim: MemoryClaim) -> bool:
    """FF: deterministic evidence that the source-obligation lane, not
    a claim_confirmation card, owns this assertion.

    c32: 35/158 denominator rows were claim_confirmation cards the
    source lane then superseded (``superseded_by_source_card``) --
    minted here first, dismissed there, counted forever. The shape
    below mirrors ``review_source_obligation_claim``'s own gates
    (observation kind + obligation/track intent, non-direct-user):
    past those gates that lane always returns its card or the owning
    duplicate card, so a second confirmation ask adds no decision.
    Closure/cancellation language is excluded -- that lane may
    legitimately return no card there, and this card stays the door.
    Direct-user claims are excluded: their lane is
    reconcile_reading_actions, and S1/user-only asks are never gated.
    """
    if claim.kind != "commitment":
        return False
    data = claim.data or {}
    if data.get("authority_class") == "direct_user" or \
            data.get("user_communicated"):
        return False
    action = data.get("proposed_action") or {}
    if not isinstance(action, dict) or not str(action.get("title") or "").strip():
        return False
    if action.get("intent") != "obligation" or \
            action.get("operation", "track") != "track":
        return False
    kind = data.get("observation_kind")
    if kind not in {"commitment", "obligation", "open_loop"} and not (
            kind == "event" and action.get("due_expression")):
        return False
    title = str(action.get("title") or "")
    quote = str(data.get("quote") or data.get("statement") or "")
    outside_title = re.sub(re.escape(title), "", quote, flags=re.I) \
        if title else quote
    return not _CLOSURE_WORDS.search(outside_title)


async def _proposal_gate_abstention(
        session: AsyncSession, claim: MemoryClaim) -> str | None:
    """FF quality gate for claim_confirmation minting.

    Returns an abstention reason, or None to card. Fail-closed means
    demote-to-no-card with the claim left in ``review`` (searchable,
    unratified -- silence ratifies nothing), never auto-accept.
    """
    if _source_lane_owns_obligation(claim):
        return "source_lane_owns_obligation"
    # One subject, one ask: an identical pending confirmation already
    # asks this exact question (c32 consent-form card minted twice).
    title = _claim_title(claim).casefold()
    if title:
        rows = list((await session.execute(select(ReviewItem).where(
            ReviewItem.user_id == claim.owner_user_id,
            ReviewItem.kind == "claim_confirmation",
            ReviewItem.status == "pending",
            ReviewItem.source_id != claim.id,
        ))).scalars())
        for row in rows:
            other = str(row.title or "")
            other = other.removeprefix("Confirm this task: ")
            other = other.removeprefix("Confirm this memory: ")
            other = other.removeprefix("Confirm this measurement: ")
            if other.strip().casefold() == title:
                return "duplicate_confirmation_pending"
    return None


async def _charge_claim_ask(session: AsyncSession, item: ReviewItem, claim: MemoryClaim) -> None:
    """Ledger-charge a commitment/conflict ask at creation (megaloop O).

    A commitment claim's deadline rides in its value; stamp it on the
    payload so the BW S1-escalation gate / AT ladder can see it.
    """
    value = claim.value or {}
    due = value.get("due_at") or value.get("due_date")
    if due and not (item.payload or {}).get("due_at"):
        item.payload = {**(item.payload or {}), "due_at": str(due)}
        session.add(item)
        await session.flush()
    from app.services.amendments import charge_review_item_ask

    await charge_review_item_ask(session, item)


async def _review_confirmation(
    session: AsyncSession,
    claim: MemoryClaim,
    summary: str | None = None,
) -> ReviewItem | None:
    """Ask the user to confirm a low-confidence memory without inventing a conflict.

    FF gate first: a duplicate assertion owned by another surface
    abstains (recorded on the claim + gate log) instead of minting a
    card the owning lane then supersedes. The claim itself is never
    accepted by this gate.
    """
    abstention = await _proposal_gate_abstention(session, claim)
    if abstention is not None:
        claim.data = {
            **(claim.data or {}),
            "proposal_gate": {
                "verdict": "abstain",
                "reason": abstention,
                "surface": "claim_confirmation",
                "at": datetime.now(UTC).replace(tzinfo=None).isoformat(),
            },
        }
        session.add(claim)
        await session.flush()
        from app.services.gate_log import log_gate_outcome

        log_gate_outcome(
            "proposal_surface", "abstained",
            blockers=[abstention], item_kind="claim_confirmation",
            via="reconciliation", subject_type="memory_claim",
            subject_id=str(claim.id))
        return None
    title_value = _claim_title(claim)[:160]
    if claim.kind == "commitment":
        title = f"Confirm this task: {title_value}"
        default_summary = (
            "LifeLog read this as something you need to do. Confirm it to add it "
            "to your plan, or dismiss it."
        )
    elif claim.kind == "measurement":
        title = f"Confirm this measurement: {title_value}"
        default_summary = "Confirm this value before LifeLog treats it as durable memory."
    else:
        title = f"Confirm this memory: {title_value}"
        default_summary = "Confirm this interpretation before LifeLog relies on it."
    choices = [
        {"id": "accept", "label": "Yes, this is right"},
        {"id": "reject", "label": "No, dismiss"},
    ]
    item = (
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == claim.owner_user_id,
                ReviewItem.source_type == "memory_claim",
                ReviewItem.source_id == claim.id,
            )
        )
    ).scalar_one_or_none()
    consequential = claim.kind in {"commitment", "measurement"}
    if item is None:
        item = ReviewItem(
            user_id=claim.owner_user_id,
            kind="claim_confirmation",
            source_type="memory_claim",
            source_id=claim.id,
            title=title,
            summary=summary or default_summary,
            payload={
                "claim_id": str(claim.id),
                "conflicting_claim_ids": [],
            },
            choices=choices,
            consequential=consequential,
            confidence=claim_conclusion_confidence(claim),
            priority="high" if claim.kind == "commitment" else "normal",
        )
        session.add(item)
        await session.flush()
        await _charge_claim_ask(session, item, claim)
        return item
    if item.status == "pending":
        item.kind = "claim_confirmation"
        item.title = title
        item.summary = summary or default_summary
        item.payload = {
            **item.payload,
            "claim_id": str(claim.id),
            "conflicting_claim_ids": [],
        }
        item.choices = choices
        item.consequential = consequential
        item.confidence = claim_conclusion_confidence(claim)
        item.priority = "high" if claim.kind == "commitment" else "normal"
        session.add(item)
        await session.flush()
        await _charge_claim_ask(session, item, claim)
    return item


async def _review_conflict(
    session: AsyncSession,
    claim: MemoryClaim,
    peers: list[MemoryClaim],
    summary: str,
) -> ReviewItem:
    # A review without any competing claim is a confirmation, not a conflict.
    # Presenting conflict copy and "keep the existing" choices invented a
    # disagreement the user never had.
    if not peers:
        return await _review_confirmation(session, claim, summary)
    choices = [
        {"id": "accept_new", "label": "Use the new information"},
        {"id": "keep_existing", "label": "Keep the existing information"},
        {"id": "keep_both", "label": "Both are true"},
    ]
    item = (
        await session.execute(
            select(ReviewItem).where(
                ReviewItem.user_id == claim.owner_user_id,
                ReviewItem.source_type == "memory_claim",
                ReviewItem.source_id == claim.id,
            )
        )
    ).scalar_one_or_none()
    if item is None:
        item = ReviewItem(
            user_id=claim.owner_user_id,
            kind="claim_conflict",
            source_type="memory_claim",
            source_id=claim.id,
            title=f"Review conflicting {claim.predicate} memory",
            summary=summary,
            payload={
                "claim_id": str(claim.id),
                "conflicting_claim_ids": [str(peer.id) for peer in peers],
            },
            choices=choices,
            consequential=claim.kind in ("commitment", "measurement"),
            confidence=claim_conclusion_confidence(claim),
            priority="high" if claim.kind == "commitment" else "normal",
        )
        session.add(item)
        await session.flush()
    elif item.status == "pending":
        item.kind = "claim_conflict"
        item.title = f"Review conflicting {claim.predicate} memory"
        item.summary = summary
        item.choices = choices
        item.payload = {
            **item.payload,
            "conflicting_claim_ids": [str(peer.id) for peer in peers],
        }
        session.add(item)
        await session.flush()
    await _charge_claim_ask(session, item, claim)
    if (item.payload or {}).get("ask_deferred"):
        return item  # quarantined: no digest surfacing either
    from app.services.attention import surface_claim_conflict

    await surface_claim_conflict(session, claim, review_item_id=item.id)
    return item


async def decide_claim_conflict(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    claim_id: uuid.UUID,
    decision: str,
    conflicting_claim_ids: list[uuid.UUID],
) -> MemoryClaim:
    """Apply a user conflict decision and project only explicitly accepted memory."""
    claim = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.id == claim_id,
                MemoryClaim.owner_user_id == owner_user_id,
            )
        )
    ).scalar_one_or_none()
    if claim is None:
        raise ValueError("Memory claim no longer exists")
    peers = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.owner_user_id == owner_user_id,
                MemoryClaim.id.in_(conflicting_claim_ids),
            )
        )
    ).scalars().all()
    if decision == "keep_existing":
        claim.reconciliation_status = "rejected"
        claim.invalidated_at = _now()
    elif decision in ("accept_new", "keep_both"):
        if decision == "accept_new":
            relation = str(claim.data.get("relation") or "contradicts")
            for peer in peers:
                peer.reconciliation_status = "superseded"
                peer.invalidated_at = _now()
                session.add(peer)
                await _mark_claim_search_superseded(session, peer.id)
                if (
                    peer.canonical_target_type == "commitment"
                    and peer.canonical_target_id is not None
                    and relation in {"corrects", "contradicts"}
                ):
                    claim.canonical_target_type = peer.canonical_target_type
                    claim.canonical_target_id = peer.canonical_target_id
                    await _attach_fact_evidence(session, claim)
                    await _apply_commitment_correction(session, claim, peer)
                    claim.data = {**claim.data, "correction_applied": True}
                else:
                    await _invalidate_projection_if_unsupported(session, peer)
                await _annotate_prior_reading(session, peer, claim, relation)
        claim.reconciliation_status = "accepted"
        claim.invalidated_at = None
        session.add(claim)
        await _project_accepted_claim(
            session, claim,
            explicit_ratification=explicit_ratification)
    else:
        raise ValueError("Claim conflicts require accept_new, keep_existing, or keep_both")
    session.add(claim)
    await session.flush()
    from app.services.claims import index_claim

    await index_claim(session, claim)
    return claim


async def decide_claim_confirmation(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    claim_id: uuid.UUID,
    decision: str,
    explicit_ratification: bool = False,
) -> MemoryClaim:
    """Apply a confirm/dismiss decision to a single low-confidence claim."""
    claim = (
        await session.execute(
            select(MemoryClaim).where(
                MemoryClaim.id == claim_id,
                MemoryClaim.owner_user_id == owner_user_id,
            )
        )
    ).scalar_one_or_none()
    if claim is None:
        raise ValueError("Memory claim no longer exists")
    if decision in ("accept", "accept_new", "confirm"):
        claim.reconciliation_status = "accepted"
        claim.invalidated_at = None
        session.add(claim)
        await _project_accepted_claim(session, claim)
    elif decision in ("reject", "keep_existing"):
        claim.reconciliation_status = "rejected"
        claim.invalidated_at = _now()
    else:
        raise ValueError("Claim confirmations require accept or reject")
    session.add(claim)
    await session.flush()
    from app.services.claims import index_claim

    await index_claim(session, claim)
    return claim


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _mark_claim_search_superseded(
    session: AsyncSession,
    claim_id: uuid.UUID,
) -> None:
    from app.models.retrieval import SearchDocument

    await session.execute(
        SearchDocument.__table__.update()
        .where(
            SearchDocument.source_type == "memory_claim",
            SearchDocument.source_id == claim_id,
        )
        .values(is_superseded=True)
    )


async def _project_accepted_claim(
    session: AsyncSession,
    claim: MemoryClaim,
    *,
    explicit_ratification: bool = False,
) -> None:
    from app.models.files import Commitment
    from app.services.claims import link_claim_projection
    from app.services.commitments import (
        ensure_due_reminder,
        promote_accepted_commitment,
    )

    if claim.canonical_target_type is not None and claim.canonical_target_id is not None:
        # DA: accepting the claim ratifies its canonical commitment;
        # a suggested twin promotes to planned + reminder instead of
        # staying provisional. Held rows never promote here (BX).
        if claim.canonical_target_type == "commitment" \
                and claim.kind == "commitment":
            # EX: a closure-shaped claim linked to its twin must
            # not promote it -- the closure card decides state.
            from app.services.inbox import closure_candidate

            if closure_candidate(
                    str((claim.value or {}).get("title") or "")) is not None:
                return
            existing = await session.get(
                Commitment, claim.canonical_target_id)
            if existing is not None \
                    and existing.owner_user_id == claim.owner_user_id:
                if explicit_ratification:
                    existing.data = {**(existing.data or {}),
                                     "breaker_ratified": True}
                    session.add(existing)
                    await session.flush()
                await promote_accepted_commitment(
                    session, existing, via=f"claim:{claim.id}")
        return
    from app.services.kernel import create_relation
    from app.services.measurements import create_measurement

    if (
        claim.kind == "relation"
        and claim.subject_entity_id is not None
        and claim.object_entity_id is not None
    ):
        relation = await create_relation(
            session,
            subject_id=claim.subject_entity_id,
            subject_type="entity",
            predicate=claim.predicate,
            object_id=claim.object_entity_id,
            object_type="entity",
            occurred_from=claim.valid_from,
            occurred_until=claim.valid_until,
            confidence=claim_conclusion_confidence(claim),
            extractor="claim_reconciliation:user",
            extraction_version=claim.extraction_version,
            data={"memory_claim_id": str(claim.id), "user_confirmed": True},
            owner_user_id=claim.owner_user_id,
        )
        await link_claim_projection(
            session,
            claim,
            target_type="relation",
            target_id=relation.id,
        )
    elif claim.kind == "commitment":
        value = claim.value or {}
        title = str(value.get("title") or "").strip()
        if not title:
            return
        from app.services.date_phrases import resolve_obligation_deadline_detailed

        time_expression = value.get("time_expression")
        due_at = _parse_datetime(value.get("due_at") or value.get("resolved_time"))
        due_date = value.get("resolved_date")
        precision = value.get("time_precision") or "unknown"
        resolution = None
        if due_at is None and not due_date and time_expression:
            observed = (
                _parse_datetime(claim.data.get("observed_at"))
                or claim.valid_from
                or _now()
            )
            resolution = resolve_obligation_deadline_detailed(
                str(time_expression),
                observed_at=observed,
                timezone_name=str(claim.data.get("timezone") or "UTC"),
                evidence_quote=str(claim.data.get("quote") or ""),
            )
            due_at, due_date, precision = resolution.due_at, resolution.due_date, resolution.precision
        # EQ (c30): a reminder-shaped claim title ("Reminder: X is
        # due YYYY-MM-DD") carries the obligation identity inside
        # wrapper framing. Unwrapped, identity matching sees the
        # dated clean twin (numbered siblings still differ) and a
        # fresh mint lands clean + dated; wrapped and dateless it
        # matched nothing and minted a duplicate commitment.
        wrapper = re.fullmatch(
            r"reminder:\s+(.+?)\s+is due\s+(\d{4}-\d{2}-\d{2})\.?",
            title, re.I)
        if wrapper:
            title = wrapper.group(1).strip()
            if due_at is None and not due_date:
                due_date = wrapper.group(2)
                precision = "date"
        # EX (c32 p2): a closure-shaped claim title ("cancelled
        # and no longer required: X.") is the same wrapper gap EQ
        # closed for reminders, one framing over. The claim
        # asserts X is closed, not that X is new work: unwrap to
        # X for identity so accept converges on the single
        # tracked copy instead of minting a planned twin named
        # after the cancellation sentence. State still belongs
        # to the deliberate closure card -- accept here neither
        # cancels nor promotes the twin, and with no twin it
        # mints nothing (cancelled untracked work is not a task).
        from app.services.inbox import closure_candidate

        closure = closure_candidate(title)
        if closure is not None:
            title = closure[1]
        if due_at is None and due_date:
            try:
                due_at = datetime.combine(date.fromisoformat(str(due_date)), time(23, 59))
            except ValueError:
                due_at, due_date = None, None
        # A confirmed task must converge on the existing obligation instead of
        # creating a second copy of work the user already tracks.
        # Identity key (CZ1): title core + due + subject partition --
        # canonical-title alone both duplicated paraphrases and merged
        # same-title distinct work at different dues.
        from app.services.commitments import (
            commitment_capture_ids,
            commitment_held,
            commitment_local_due_date,
            obligation_identity_match,
        )

        canonical = canonical_key(title)
        claim_due = str(due_date) if due_date else (
            due_at.date().isoformat() if due_at else None)
        claim_capture = str((claim.data or {}).get("capture_id") or "")
        existing = (
            await session.execute(
                select(Commitment).where(
                    Commitment.owner_user_id == claim.owner_user_id,
                    Commitment.status.notin_(("cancelled", "completed")),
                )
            )
        ).scalars().all()
        match = next(
            (
                candidate
                for candidate in existing
                if not (
                    candidate.subject_id is not None
                    and candidate.subject_id != claim.subject_id
                    and (claim.subject_id is not None
                         or claim.subject_kind == "self"))
                and (
                    obligation_identity_match(
                        candidate.title,
                        commitment_local_due_date(candidate),
                        title, claim_due,
                        shared_source=bool(claim_capture) and claim_capture
                        in commitment_capture_ids(candidate))
                    or (canonical_key(candidate.title) == canonical
                        and (claim_due is None
                             or commitment_local_due_date(candidate)
                             in (None, claim_due))))
            ),
            None,
        )
        if match is not None:
            if explicit_ratification and closure is None:
                match.data = {**(match.data or {}),
                              "breaker_ratified": True}
                session.add(match)
                await session.flush()
            if closure is None and not commitment_held(match):
                # DA: acceptance promotes the suggested twin to
                # planned + reminder; previously only a missing
                # due_at was filled and status stayed suggested, so
                # brief/push kept treating accepted work as
                # unconfirmed. Held twins never promote (BX).
                if due_at is not None and match.due_at is None:
                    match.due_at = due_at
                    match.data = {
                        **(match.data or {}),
                        "due_date": due_date,
                        "date_precision": precision,
                        **(resolution.as_data() if resolution else {}),
                        "date_needs_review": bool(
                            resolution and resolution.needs_review),
                        "original_due_phrase": time_expression,
                    }
                match.updated_at = _now()
                session.add(match)
                await session.flush()
                await promote_accepted_commitment(
                    session, match, via=f"claim:{claim.id}")
            await link_claim_projection(
                session,
                claim,
                target_type="commitment",
                target_id=match.id,
            )
            return
        if closure is not None:
            return  # EX: no twin to converge on; never mint closed work
        commitment = Commitment(
            owner_user_id=claim.owner_user_id,
            title=title,
            description=value.get("description"),
            due_at=due_at,
            not_before=_parse_datetime(value.get("not_before")),
            confidence=claim_conclusion_confidence(claim),
            data={
                "memory_claim_id": str(claim.id),
                "user_confirmed": True,
                # GE: a claim-card mint is not owner-typed entry;
                # without the explicit ratification stamp a breaker
                # title stays held on every surface.
                "source": "claim_confirmation",
                **({"breaker_ratified": True}
                   if explicit_ratification else {}),
                "due_date": due_date,
                "date_precision": precision,
                **(resolution.as_data() if resolution else {}),
                "date_needs_review": bool(
                    resolution and resolution.needs_review and time_expression
                ),
                "original_due_phrase": time_expression,
            },
        )
        session.add(commitment)
        await session.flush()
        await link_claim_projection(
            session,
            claim,
            target_type="commitment",
            target_id=commitment.id,
        )
        commitment.status = "planned"
        await ensure_due_reminder(session, commitment,
                                  payload={"memory_claim_id": str(claim.id), "user_confirmed": True})
    elif claim.kind == "measurement" and claim.subject_entity_id is not None:
        value = claim.value or {}
        measurement = await create_measurement(
            session,
            entity_id=claim.subject_entity_id,
            metric=claim.predicate,
            value=float(value["value"]) if value.get("value") is not None else None,
            value_text=value.get("value_text"),
            unit=value.get("unit"),
            occurred_at=claim.valid_from,
            confidence=claim_conclusion_confidence(claim),
            extractor="claim_reconciliation:user",
            extraction_version=claim.extraction_version,
        )
        await link_claim_projection(
            session,
            claim,
            target_type="measurement",
            target_id=measurement.id,
        )


async def _invalidate_projection_if_unsupported(
    session: AsyncSession,
    claim: MemoryClaim,
) -> None:
    if (claim.canonical_target_type is None or claim.canonical_target_id is None
            or claim.data.get("independent_target")):
        return
    active_support = (
        await session.execute(
            select(FactEvidence.id)
            .join(MemoryClaim, MemoryClaim.id == FactEvidence.claim_id)
            .where(
                FactEvidence.target_type == claim.canonical_target_type,
                FactEvidence.target_id == claim.canonical_target_id,
                MemoryClaim.id != claim.id,
                MemoryClaim.reconciliation_status.in_(("accepted", "corroborating")),
                MemoryClaim.invalidated_at.is_(None),
            )
            .limit(1)
        )
    ).scalars().first()
    if active_support is not None:
        return
    if claim.canonical_target_type == "relation":
        from app.models.kernel import Relation

        target = await session.get(Relation, claim.canonical_target_id)
        if target is not None:
            target.is_superseded = True
            target.invalidated_at = _now()
            session.add(target)
    elif claim.canonical_target_type == "measurement":
        from app.models.kernel import Measurement

        target = await session.get(Measurement, claim.canonical_target_id)
        if target is not None:
            target.is_superseded = True
            session.add(target)
    elif claim.canonical_target_type == "commitment":
        from sqlmodel import update

        from app.models.files import Commitment, Notification, PlanBlock

        target = await session.get(Commitment, claim.canonical_target_id)
        # User-confirmed work is independent of its supporting claim:
        # withdrawing the source must not cancel accepted commitments.
        if target is not None and not (
            (target.data or {}).get("independent_work")
            or (target.data or {}).get("user_confirmed")
            or (target.data or {}).get("confirmed_via")
        ):
            target.status = "cancelled"
            target.updated_at = _now()
            session.add(target)
            await session.execute(
                update(Notification)
                .where(Notification.commitment_id == target.id, Notification.status == "pending")
                .values(status="cancelled")
            )
            await session.execute(
                update(PlanBlock)
                .where(
                    PlanBlock.commitment_id == target.id,
                    PlanBlock.status.in_(("suggested", "accepted")),
                )
                .values(status="cancelled", updated_at=_now())
            )


def _parse_datetime(value: object | None) -> datetime | None:
    if value in (None, ""):
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed
