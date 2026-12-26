"""Conversation user turns as evidence, with explicit privacy and deletion.

Only user-authored messages are eligible. Assistant output is continuity, never
evidence. Contributed conversations use the same reading, claim and
reconciliation pipeline as notes, but never create tasks, reminders or review
items. Private conversations and retracted turns are excluded from extraction
and from general conversation recall.
"""

import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.assistant_context import Conversation, ConversationTurn
from app.models.captures import ProcessingJob, WorkflowOutbox
from app.models.claims import ClaimEvidence, EntityMention, EntityResolutionDecision, FactEvidence, MemoryClaim
from app.models.context import ContextLink, MemoryPolicy, ReviewDecision, ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.intelligence import DerivationAttempt, DerivationRun, MemoryReading
from app.models.retrieval import EmbeddingRecord, SearchDocument
from app.services.context import copy_context, copy_policy, link_target
from app.services.derivations import complete_derivation, fingerprint, start_derivation
from app.services.jobs import start_job
from app.services.model_router import ModelRole, model_router
from app.services.note_reading import (
    NOTE_READER,
    NOTE_READER_VERSION,
    _chunk_text_with_offsets,
    _known_context,
    _read_observations,
    _search_content,
    _system_prompt,
    extraction_configured,
)
from app.services.reading_memory import persist_reading_claims, supersede_reading_claims
from app.services.retrieval import upsert_search_document
from app.services.workflows import queue_processing_job

CONVERSATION_INPUT_VERSION = 3
CONVERSATION_PROMPT_VERSION = "3"
CONVERSATION_MEMORY_MODES = {"contribute", "private"}


class ConversationReadingUnavailable(RuntimeError):
    """This turn is not eligible to become memory."""


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _conversation_system_prompt() -> str:
    return (
        "You are reading one user-authored message from a conversation with LifeLog. "
        "Only the user's message is source data. Assistant messages are never evidence. "
        "Questions, hypotheticals, examples, quotations, role-play, and things the user is "
        "testing are not automatically facts about the user; preserve their modality. "
        "Preserve explicit obligations, their action proposals, states and deadline dependencies "
        "as observations. These proposals must never activate tasks, deadlines or reminders; "
        "Core disables those projections for conversations. Do not invent obligations. "
        "LifeLog is listening to what the user communicated, not taskifying the conversation. "
        + _system_prompt()
    )


def memory_eligible(conversation: Conversation, turn: ConversationTurn) -> bool:
    return bool(
        conversation.memory_mode == "contribute"
        and turn.conversation_id == conversation.id
        and turn.role == "user"
        and turn.status == "completed"
        and turn.retracted_at is None
        and (turn.content or "").strip()
    )


async def ensure_conversation_turn_evidence(
    session: AsyncSession,
    conversation: Conversation,
    turn: ConversationTurn,
) -> tuple[EvidenceDocument, EvidenceSpan]:
    """Create immutable text evidence for one eligible user message."""
    from app.services.memory_dependencies import depend
    text = turn.content
    digest = _hash_text(text)
    key = f"conversation-turn:{turn.id}:{digest}"
    document = (
        await session.execute(
            select(EvidenceDocument).where(
                EvidenceDocument.owner_user_id == conversation.owner_user_id,
                EvidenceDocument.derivation_key == key,
            )
        )
    ).scalars().first()
    if document is None:
        document = EvidenceDocument(
            owner_user_id=conversation.owner_user_id,
            kind="transcript",
            full_text=text,
            source_content_hash=digest,
            parser="conversation_turn",
            parser_version="1",
            derivation_key=key,
            structure={
                "conversation_id": str(conversation.id),
                "turn_id": str(turn.id),
                "role": "user",
                "observed_at": turn.created_at.isoformat(),
                "memory_mode": conversation.memory_mode,
            },
        )
        session.add(document)
        await session.flush()
    span = (
        await session.execute(
            select(EvidenceSpan).where(
                EvidenceSpan.document_id == document.id,
                EvidenceSpan.sequence == 0,
            )
        )
    ).scalars().first()
    if span is None:
        span = EvidenceSpan(
            document_id=document.id,
            sequence=0,
            text=text,
            char_start=0,
            char_end=len(text),
            content_hash=digest,
        )
        session.add(span)
        await session.flush()
    if conversation.area_id is not None:
        await link_target(
            session,
            conversation.area_id,
            "evidence_document",
            document.id,
            source="conversation",
        )
        await link_target(
            session,
            conversation.area_id,
            "evidence_span",
            span.id,
            source="conversation",
        )
        await copy_context(
            session,
            from_type="evidence_document",
            from_id=document.id,
            to_type="evidence_span",
            to_id=span.id,
        )
    await depend(session, conversation.owner_user_id, "conversation_turn", turn.id, "evidence_document", document.id)
    await depend(session, conversation.owner_user_id, "evidence_document", document.id, "evidence_span", span.id)
    return document, span


async def ensure_conversation_reading_job(
    session: AsyncSession,
    conversation: Conversation,
    turn: ConversationTurn,
) -> ProcessingJob | None:
    """Queue one optional, durable reading for an eligible user turn."""
    if not memory_eligible(conversation, turn):
        return None
    existing = (
        await session.execute(
            select(ProcessingJob).where(
                ProcessingJob.target_type == "conversation_turn",
                ProcessingJob.target_id == turn.id,
                ProcessingJob.stage == "conversation_reading",
                ProcessingJob.input_version == CONVERSATION_INPUT_VERSION,
            )
        )
    ).scalars().first()
    if existing is not None and existing.status in {
        "pending",
        "running",
        "completed",
        "skipped",
    }:
        if existing.status == "running":
            # A lease-less/expired running job is not work in progress; it
            # is stranded. Reclaim it here instead of returning it forever
            # (the worker sweep also reclaims, this makes re-ensure heal).
            from app.services.workflows import recover_interrupted_jobs

            await recover_interrupted_jobs(session, user_id=conversation.owner_user_id)
            await session.refresh(existing)
        return existing
    job = await start_job(
        session,
        target_type="conversation_turn",
        target_id=turn.id,
        stage="conversation_reading",
        processor=NOTE_READER,
        processor_version=NOTE_READER_VERSION,
        input_version=CONVERSATION_INPUT_VERSION,
    )
    await queue_processing_job(session, job)
    return job


async def read_conversation_turn(
    session: AsyncSession,
    conversation: Conversation,
    turn: ConversationTurn,
) -> MemoryReading:
    """Read one user message into the shared claim layer without projections."""
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, conversation.owner_user_id)
    if not memory_eligible(conversation, turn):
        raise ConversationReadingUnavailable("Conversation turn is not eligible for memory")
    conversation = (
        await session.execute(
            select(Conversation)
            .where(Conversation.id == conversation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().one()
    turn = (
        await session.execute(
            select(ConversationTurn)
            .where(ConversationTurn.id == turn.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().one()
    if not memory_eligible(conversation, turn):
        raise ConversationReadingUnavailable("Conversation turn is not eligible for memory")
    if not extraction_configured():
        raise ConversationReadingUnavailable("No extraction model is configured")
    deployments = model_router.deployments_for(ModelRole.EXTRACTION)
    deployment = deployments[0] if deployments else None

    document, span = await ensure_conversation_turn_evidence(session, conversation, turn)
    chunks = _chunk_text_with_offsets(turn.content)
    current_area_ids = {conversation.area_id} if conversation.area_id is not None else set()
    known_context, known_refs = await _known_context(
        session,
        owner_user_id=conversation.owner_user_id,
        current_area_ids=current_area_ids,
        source_types=("capture", "conversation_turn"),
        exclude_source_type="conversation_turn",
        exclude_source_id=turn.id,
        query=turn.content,
    )
    run, attempt, should_run = await start_derivation(
        session,
        owner_user_id=conversation.owner_user_id,
        purpose="conversation_reading",
        target_type="conversation_turn",
        target_id=turn.id,
        inputs={
            "conversation_id": str(conversation.id),
            "turn_id": str(turn.id),
            "text_hash": span.content_hash,
            "reader_version": NOTE_READER_VERSION,
            "chunks": len(chunks),
            "context_hash": fingerprint(known_context),
        },
        processor=NOTE_READER,
        processor_version=NOTE_READER_VERSION,
        prompt_version=CONVERSATION_PROMPT_VERSION,
        model_role=ModelRole.EXTRACTION.value,
        provider=deployment.provider if deployment else None,
        model=deployment.model if deployment else None,
        policy_snapshot={
            "authorship": "user",
            "source": "conversation",
            "memory_mode": "contribute",
            "auto_accept": False,
            "allow_projection": False,
            "allow_review": False,
        },
    )
    if not should_run:
        reading_id = (run.output_refs or {}).get("reading_id")
        if reading_id:
            existing = await session.get(MemoryReading, uuid.UUID(str(reading_id)))
            if existing is not None:
                return existing
        existing = (
            await session.execute(
                select(MemoryReading).where(
                    MemoryReading.owner_user_id == conversation.owner_user_id,
                    MemoryReading.derivation_key == run.derivation_key,
                )
            )
        ).scalars().first()
        if existing is not None:
            return existing
        raise RuntimeError("A completed conversation reading has no stored reading")

    observations, summary, dropped, coverage = await _read_observations(
        session,
        owner_user_id=conversation.owner_user_id,
        text=turn.content,
        captured_at=turn.created_at,
        timezone_name=conversation.timezone or "UTC",
        known_context=known_context,
        known_refs=known_refs,
        source_label=f"conversation_turn:{turn.id}",
        system_prompt=_conversation_system_prompt(),
    )
    coverage.update(
        {
            "source": "conversation",
            "conversation_id": str(conversation.id),
            "turn_id": str(turn.id),
            "memory_mode": conversation.memory_mode,
            "note": "The user's original message remains the authoritative record.",
        }
    )
    reading = MemoryReading(
        owner_user_id=conversation.owner_user_id,
        source_type="conversation_turn",
        source_id=turn.id,
        capture_id=None,
        evidence_document_id=document.id,
        evidence_span_id=span.id,
        reader=NOTE_READER,
        reader_version=NOTE_READER_VERSION,
        prompt_version=CONVERSATION_PROMPT_VERSION,
        model=deployment.model if deployment else None,
        status="completed",
        summary=summary,
        observations=observations,
        coverage=coverage,
        derivation_key=run.derivation_key,
    )
    session.add(reading)
    await session.flush()
    from app.services.subjects import tag_reading

    await tag_reading(session, reading)

    from app.services.memory_dependencies import depend

    for prior_id in {item["reading_id"] for item in known_context}:
        await depend(session, conversation.owner_user_id, "memory_reading", uuid.UUID(prior_id),
                     "memory_reading", reading.id)

    previous = (
        await session.execute(
            select(MemoryReading).where(
                MemoryReading.owner_user_id == conversation.owner_user_id,
                MemoryReading.source_type == "conversation_turn",
                MemoryReading.source_id == turn.id,
                MemoryReading.id != reading.id,
                MemoryReading.is_superseded == False,
            )
        )
    ).scalars().all()
    for old in previous:
        old.is_superseded = True
        old.superseded_by = reading.id
        old.status = "superseded"
        old.updated_at = _now()
        session.add(old)
        await session.execute(
            SearchDocument.__table__.update()
            .where(
                SearchDocument.source_type == "memory_reading",
                SearchDocument.source_id == old.id,
            )
            .values(is_superseded=True)
        )
        await supersede_reading_claims(session, old)

    await copy_context(
        session,
        from_type="evidence_span",
        from_id=span.id,
        to_type="memory_reading",
        to_id=reading.id,
    )
    await copy_policy(
        session,
        user_id=conversation.owner_user_id,
        from_type="evidence_span",
        from_id=span.id,
        to_type="memory_reading",
        to_id=reading.id,
    )
    await upsert_search_document(
        session,
        source_type="memory_reading",
        source_id=reading.id,
        title="Conversation reading",
        content=_search_content(reading)[:12000],
        occurred_at=turn.created_at,
        metadata={
            "owner_user_id": str(conversation.owner_user_id),
            "conversation_id": str(conversation.id),
            "turn_id": str(turn.id),
            "reading_id": str(reading.id),
            "observation_count": len(observations),
            "reader_version": NOTE_READER_VERSION,
            "memory_mode": conversation.memory_mode,
        },
    )
    await persist_reading_claims(
        session,
        reading=reading,
        source_span=span,
        observed_at=turn.created_at,
        timezone_name=conversation.timezone or "UTC",
        allow_projection=False,
        allow_review=False,
    )
    turn.result = {
        **(turn.result or {}),
        "memory_status": "completed",
        "memory_reading_id": str(reading.id),
        "memory_claimed_at": _now().isoformat(),
    }
    session.add(turn)
    await complete_derivation(
        session,
        run,
        attempt,
        output_refs={
            "reading_id": str(reading.id),
            "observations": len(observations),
            "dropped_ungrounded": dropped,
        },
    )
    await session.flush()
    return reading


async def mark_conversation_reading_unavailable(
    session: AsyncSession,
    turn: ConversationTurn,
    reason: str,
) -> None:
    turn.result = {
        **(turn.result or {}),
        "memory_status": "unavailable",
        "memory_reason": reason[:500],
    }
    session.add(turn)
    await session.flush()


async def set_conversation_memory_mode(
    session: AsyncSession,
    conversation: Conversation,
    mode: str,
) -> Conversation:
    """Apply a privacy mode to future and already-derived conversation memory."""
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, conversation.owner_user_id)
    if mode not in CONVERSATION_MEMORY_MODES:
        raise ValueError("Conversation memory mode must be contribute or private")
    conversation = (
        await session.execute(
            select(Conversation)
            .where(Conversation.id == conversation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalars().one()
    if conversation.memory_mode == mode:
        return conversation
    conversation.memory_mode = mode
    conversation.memory_mode_changed_at = _now()
    conversation.updated_at = _now()
    session.add(conversation)
    await session.flush()
    if mode == "private":
        await invalidate_conversation_memory(session, conversation, turn_status="private")
    else:
        turns = (
            await session.execute(
                select(ConversationTurn).where(
                    ConversationTurn.conversation_id == conversation.id,
                    ConversationTurn.role == "user",
                    ConversationTurn.status == "completed",
                    ConversationTurn.retracted_at.is_(None),
                )
            )
        ).scalars().all()
        for turn in turns:
            await ensure_conversation_reading_job(session, conversation, turn)
    return conversation


async def retract_conversation_turn(
    session: AsyncSession,
    conversation: Conversation,
    turn: ConversationTurn,
) -> None:
    """Withdraw one turn's derived memory without rewriting the original turn."""
    from app.core.lifecycle_lock import lock_memory

    await lock_memory(session, conversation.owner_user_id)
    if turn.conversation_id != conversation.id:
        raise ValueError("Turn does not belong to this conversation")
    if turn.retracted_at is not None:
        return
    turn.retracted_at = _now()
    turn.result = {
        **(turn.result or {}),
        "memory_status": "retracted",
        "memory_retracted_at": turn.retracted_at.isoformat(),
    }
    session.add(turn)
    await invalidate_conversation_memory(
        session,
        conversation,
        turn_ids=[turn.id],
        turn_status="retracted",
    )
    await session.flush()


async def delete_conversation_memory(
    session: AsyncSession,
    conversation: Conversation,
) -> dict[str, int]:
    """Erase all memory derived from a conversation before its rows are removed."""
    return await invalidate_conversation_memory(session, conversation)


async def invalidate_conversation_memory(
    session: AsyncSession,
    conversation: Conversation,
    *,
    turn_ids: list[uuid.UUID] | None = None,
    turn_status: str = "invalidated",
) -> dict[str, int]:
    """Delete conversation-derived claims and projections, preserving other evidence."""
    if turn_ids is None:
        turn_ids = list(
            (
                await session.execute(
                    select(ConversationTurn.id).where(
                        ConversationTurn.conversation_id == conversation.id
                    )
                )
            ).scalars().all()
        )
    if not turn_ids:
        return {"readings": 0, "claims": 0, "evidence_documents": 0, "jobs": 0}
    from app.services.memory_dependencies import invalidate

    await invalidate(
        session, conversation.owner_user_id, {("conversation_turn", identifier) for identifier in turn_ids},
    )

    readings = list(
        (
            await session.execute(
                select(MemoryReading).where(
                    MemoryReading.owner_user_id == conversation.owner_user_id,
                    MemoryReading.source_type == "conversation_turn",
                    MemoryReading.source_id.in_(turn_ids),
                )
            )
        ).scalars().all()
    )
    documents = list(
        (
            await session.execute(
                select(EvidenceDocument).where(
                    EvidenceDocument.owner_user_id == conversation.owner_user_id,
                    EvidenceDocument.parser == "conversation_turn",
                    EvidenceDocument.structure["turn_id"].as_string().in_(
                        [str(turn_id) for turn_id in turn_ids]
                    ),
                )
            )
        ).scalars().all()
    )
    document_ids = {document.id for document in documents}
    span_ids = set(
        (
            await session.execute(
                select(EvidenceSpan.id).where(EvidenceSpan.document_id.in_(document_ids))
            )
        ).scalars().all()
    ) if document_ids else set()
    span_ids.update(
        reading.evidence_span_id
        for reading in readings
        if reading.evidence_span_id is not None
    )
    reading_ids = [reading.id for reading in readings]
    mention_ids = set((await session.execute(select(EntityMention.id).where(
        EntityMention.owner_user_id == conversation.owner_user_id,
        EntityMention.span_id.in_(span_ids),
    ))).scalars().all()) if span_ids else set()
    claim_ids = set(
        (
            await session.execute(
                select(MemoryClaim.id).where(
                    MemoryClaim.owner_user_id == conversation.owner_user_id,
                    MemoryClaim.data["reading_id"].as_string().in_(
                        [str(reading_id) for reading_id in reading_ids]
                    ),
                )
            )
        ).scalars().all()
    ) if reading_ids else set()
    claim_ids.update(
        (
            await session.execute(
                select(MemoryClaim.id).where(
                    MemoryClaim.owner_user_id == conversation.owner_user_id,
                    MemoryClaim.data["source_type"].as_string() == "conversation_turn",
                    MemoryClaim.data["source_id"].as_string().in_(
                        [str(turn_id) for turn_id in turn_ids]
                    ),
                )
            )
        ).scalars().all()
    )
    if span_ids:
        claim_ids.update(
            (
                await session.execute(
                    select(ClaimEvidence.claim_id).where(
                        ClaimEvidence.span_id.in_(span_ids)
                    )
                )
            ).scalars().all()
        )
    claims = list(
        (
            await session.execute(
                select(MemoryClaim).where(MemoryClaim.id.in_(claim_ids))
            )
        ).scalars().all()
    ) if claim_ids else []
    claim_ids = {claim.id for claim in claims}
    from app.services.attention import remove_attention_sources

    await remove_attention_sources(session, conversation.owner_user_id, claim_ids)

    from app.services.reconciliation import _invalidate_projection_if_unsupported

    for claim in claims:
        if claim.canonical_target_type is not None and claim.canonical_target_id is not None:
            await _invalidate_projection_if_unsupported(session, claim)
        await session.execute(delete(FactEvidence).where(FactEvidence.claim_id == claim.id))
        await session.execute(delete(ClaimEvidence).where(ClaimEvidence.claim_id == claim.id))

    review_ids = list(
        (
            await session.execute(
                select(ReviewItem.id).where(
                    ReviewItem.user_id == conversation.owner_user_id,
                    ReviewItem.source_id.in_(list(claim_ids | set(reading_ids))),
                )
            )
        ).scalars().all()
    ) if claim_ids or reading_ids else []
    if review_ids:
        await session.execute(
            delete(ReviewDecision).where(ReviewDecision.review_item_id.in_(review_ids))
        )
        await session.execute(delete(ReviewItem).where(ReviewItem.id.in_(review_ids)))

    search_ids = list(
        (
            await session.execute(
                select(SearchDocument.id).where(
                    SearchDocument.owner_user_id == conversation.owner_user_id,
                    or_(
                        SearchDocument.source_id.in_(list(claim_ids)),
                        SearchDocument.source_id.in_(list(reading_ids)),
                        SearchDocument.source_id.in_(list(document_ids)),
                    ),
                )
            )
        ).scalars().all()
    ) if claim_ids or reading_ids or document_ids else []
    if search_ids:
        await session.execute(
            delete(EmbeddingRecord).where(
                EmbeddingRecord.search_document_id.in_(search_ids)
            )
        )
        await session.execute(delete(SearchDocument).where(SearchDocument.id.in_(search_ids)))

    if claim_ids:
        await session.execute(delete(MemoryClaim).where(MemoryClaim.id.in_(claim_ids)))
    if mention_ids:
        await session.execute(delete(EntityResolutionDecision).where(
            EntityResolutionDecision.mention_id.in_(mention_ids)
        ))
        await session.execute(delete(EntityMention).where(EntityMention.id.in_(mention_ids)))
    if reading_ids:
        await session.execute(delete(MemoryReading).where(MemoryReading.id.in_(reading_ids)))
    if span_ids:
        await session.execute(delete(ClaimEvidence).where(ClaimEvidence.span_id.in_(span_ids)))
        await session.execute(delete(EvidenceSpan).where(EvidenceSpan.id.in_(span_ids)))
    if document_ids:
        await session.execute(
            delete(EvidenceDocument).where(EvidenceDocument.id.in_(document_ids))
        )

    target_ids = list(span_ids | document_ids | claim_ids | set(reading_ids) | mention_ids)
    if target_ids:
        await session.execute(
            delete(ContextLink).where(ContextLink.target_id.in_(target_ids))
        )
        await session.execute(
            delete(MemoryPolicy).where(
                MemoryPolicy.user_id == conversation.owner_user_id,
                MemoryPolicy.target_id.in_(target_ids),
            )
        )

    jobs = list(
        (
            await session.execute(
                select(ProcessingJob).where(
                    ProcessingJob.target_type == "conversation_turn",
                    ProcessingJob.target_id.in_(turn_ids),
                )
            )
        ).scalars().all()
    )
    if jobs:
        job_ids = {job.id for job in jobs}
        outbox = list(
            (
                await session.execute(
                    select(WorkflowOutbox).where(WorkflowOutbox.topic == "processing_job")
                )
            ).scalars().all()
        )
        doomed_outbox = [
            event.id
            for event in outbox
            if str((event.payload or {}).get("job_id")) in {str(job_id) for job_id in job_ids}
        ]
        if doomed_outbox:
            await session.execute(
                delete(WorkflowOutbox).where(WorkflowOutbox.id.in_(doomed_outbox))
            )
        await session.execute(delete(ProcessingJob).where(ProcessingJob.id.in_(job_ids)))

    runs = list(
        (
            await session.execute(
                select(DerivationRun).where(
                    DerivationRun.owner_user_id == conversation.owner_user_id,
                    DerivationRun.target_type == "conversation_turn",
                    DerivationRun.target_id.in_(turn_ids),
                )
            )
        ).scalars().all()
    )
    if runs:
        run_ids = [run.id for run in runs]
        await session.execute(
            delete(DerivationAttempt).where(
                DerivationAttempt.derivation_run_id.in_(run_ids)
            )
        )
        await session.execute(delete(DerivationRun).where(DerivationRun.id.in_(run_ids)))

    turns = list(
        (
            await session.execute(
                select(ConversationTurn).where(ConversationTurn.id.in_(turn_ids))
            )
        ).scalars().all()
    )
    for turn in turns:
        result = dict(turn.result or {})
        result.pop("memory_reading_id", None)
        if result.get("memory_status") not in {"retracted"}:
            result["memory_status"] = turn_status
        turn.result = result
        session.add(turn)

    await session.flush()
    return {
        "readings": len(readings),
        "claims": len(claims),
        "evidence_documents": len(document_ids),
        "jobs": len(jobs),
    }
