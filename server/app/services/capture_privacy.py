"""Owner-scoped capture erasure across originals, evidence, and derived projections."""

import json
import uuid
from pathlib import Path

from sqlalchemy import delete, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.accounting import AIUsage
from app.models.captures import Capture, CaptureArtifact, ProcessingJob, UploadSession, WorkflowOutbox
from app.models.claims import ClaimEvidence, EntityMention, EntityResolutionDecision, FactEvidence, MemoryClaim
from app.models.context import ContextLink, MemoryPolicy, ReviewDecision, ReviewItem
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import (
    Commitment,
    CommitmentProgress,
    ContentChunk,
    FileAttachment,
    MemoryProposal,
    Notification,
    PlanBlock,
)
from app.models.intelligence import DerivationAttempt, DerivationRun, DirtyScope, MemorySummary
from app.models.kernel import Measurement, Relation
from app.models.planning import WorkBreakdownItem, WorkSession
from app.models.retrieval import EmbeddingRecord, ProcessingFailure, SearchDocument
from app.models.school import (
    AcademicSourceLink,
    AcademicSubmission,
    AcademicSubmissionState,
    AcademicWork,
    ClassMeeting,
    LearningObjective,
    MasteryObservation,
)


async def erase_capture(
    session: AsyncSession,
    *,
    capture: Capture,
    owner_user_id: uuid.UUID,
) -> list[Path]:
    if capture.user_id != owner_user_id:
        raise ValueError("Capture not found")
    file_ids = list(
        (
            await session.execute(
                select(CaptureArtifact.file_id).where(CaptureArtifact.capture_id == capture.id)
            )
        ).scalars().all()
    )
    attachments = list(
        (
            await session.execute(
                select(FileAttachment).where(
                    FileAttachment.id.in_(file_ids),
                    FileAttachment.owner_user_id == owner_user_id,
                )
            )
        ).scalars().all()
    ) if file_ids else []
    chunk_ids = list(
        (
            await session.execute(select(ContentChunk.id).where(ContentChunk.file_id.in_(file_ids)))
        ).scalars().all()
    ) if file_ids else []
    documents = list(
        (
            await session.execute(
                select(EvidenceDocument).where(
                    EvidenceDocument.owner_user_id == owner_user_id,
                    or_(
                        EvidenceDocument.capture_id == capture.id,
                        EvidenceDocument.source_file_id.in_(file_ids) if file_ids else False,
                    ),
                )
            )
        ).scalars().all()
    )
    document_ids = [item.id for item in documents]
    span_ids = list(
        (
            await session.execute(select(EvidenceSpan.id).where(EvidenceSpan.document_id.in_(document_ids)))
        ).scalars().all()
    ) if document_ids else []
    meetings = list(
        (
            await session.execute(
                select(ClassMeeting).where(
                    ClassMeeting.owner_user_id == owner_user_id,
                    ClassMeeting.capture_id == capture.id,
                )
            )
        ).scalars().all()
    )
    meeting_ids = [item.id for item in meetings]
    summary_ids = list(
        (
            await session.execute(
                select(MemorySummary.id).where(
                    MemorySummary.owner_user_id == owner_user_id,
                    MemorySummary.scope_type == "class_meeting",
                    MemorySummary.scope_id.in_(meeting_ids),
                )
            )
        ).scalars().all()
    ) if meeting_ids else []

    commitment_ids = list(
        (
            await session.execute(
                select(Commitment.id).where(
                    Commitment.owner_user_id == owner_user_id,
                    or_(
                        Commitment.source_file_id.in_(file_ids) if file_ids else False,
                        Commitment.source_chunk_id.in_(chunk_ids) if chunk_ids else False,
                    ),
                )
            )
        ).scalars().all()
    )
    work_ids = list(
        (
            await session.execute(select(AcademicWork.id).where(AcademicWork.commitment_id.in_(commitment_ids)))
        ).scalars().all()
    ) if commitment_ids else []
    submission_conditions = []
    if work_ids:
        submission_conditions.append(AcademicSubmission.academic_work_id.in_(work_ids))
    if span_ids:
        submission_conditions.append(AcademicSubmission.evidence_span_id.in_(span_ids))
    submission_ids = list(
        (
            await session.execute(
                select(AcademicSubmission.id).where(or_(*submission_conditions))
            )
        ).scalars().all()
    ) if submission_conditions else []
    objective_ids = list(
        (
            await session.execute(
                select(LearningObjective.id).where(
                    LearningObjective.owner_user_id == owner_user_id,
                    LearningObjective.evidence_span_id.in_(span_ids),
                )
            )
        ).scalars().all()
    ) if span_ids else []

    mention_ids = list(
        (
            await session.execute(select(EntityMention.id).where(EntityMention.span_id.in_(span_ids)))
        ).scalars().all()
    ) if span_ids else []
    claim_ids = set(
        (
            await session.execute(select(ClaimEvidence.claim_id).where(ClaimEvidence.span_id.in_(span_ids)))
        ).scalars().all()
    ) if span_ids else set()
    if mention_ids:
        claim_ids.update(
            (
                await session.execute(
                    select(MemoryClaim.id).where(
                        or_(
                            MemoryClaim.subject_mention_id.in_(mention_ids),
                            MemoryClaim.object_mention_id.in_(mention_ids),
                        )
                    )
                )
            ).scalars().all()
        )
    claim_id_list = list(claim_ids)

    proposal_ids = list(
        (
            await session.execute(select(MemoryProposal.id).where(MemoryProposal.file_id.in_(file_ids)))
        ).scalars().all()
    ) if file_ids else []
    all_source_ids = {capture.id, *file_ids, *chunk_ids, *document_ids, *span_ids, *summary_ids, *proposal_ids}
    review_ids = list(
        (
            await session.execute(
                select(ReviewItem.id).where(
                    ReviewItem.user_id == owner_user_id,
                    or_(ReviewItem.capture_id == capture.id, ReviewItem.source_id.in_(list(all_source_ids))),
                )
            )
        ).scalars().all()
    )

    search_ids = list(
        (
            await session.execute(
                select(SearchDocument.id).where(
                    SearchDocument.owner_user_id == owner_user_id,
                    SearchDocument.source_id.in_(list(all_source_ids)),
                )
            )
        ).scalars().all()
    )
    job_ids = list(
        (
            await session.execute(select(ProcessingJob.id).where(ProcessingJob.capture_id == capture.id))
        ).scalars().all()
    )
    run_ids = list(
        (
            await session.execute(
                select(DerivationRun.id).where(
                    DerivationRun.owner_user_id == owner_user_id,
                    DerivationRun.target_id.in_(list(all_source_ids | {item.id for item in meetings})),
                )
            )
        ).scalars().all()
    )

    if review_ids:
        await session.execute(delete(ReviewDecision).where(ReviewDecision.review_item_id.in_(review_ids)))
    await session.execute(
        delete(EntityResolutionDecision).where(EntityResolutionDecision.review_item_id.in_(review_ids))
    ) if review_ids else None
    await session.execute(delete(ReviewItem).where(ReviewItem.id.in_(review_ids))) if review_ids else None
    if claim_id_list:
        await session.execute(delete(FactEvidence).where(FactEvidence.claim_id.in_(claim_id_list)))
        await session.execute(delete(ClaimEvidence).where(ClaimEvidence.claim_id.in_(claim_id_list)))
        await session.execute(delete(MemoryClaim).where(MemoryClaim.id.in_(claim_id_list)))
    if mention_ids:
        await session.execute(
            delete(EntityResolutionDecision).where(EntityResolutionDecision.mention_id.in_(mention_ids))
        )
        await session.execute(delete(EntityMention).where(EntityMention.id.in_(mention_ids)))

    if objective_ids:
        await session.execute(
            delete(MasteryObservation).where(MasteryObservation.learning_objective_id.in_(objective_ids))
        )
        await session.execute(delete(LearningObjective).where(LearningObjective.id.in_(objective_ids)))
    if span_ids:
        await session.execute(
            delete(CommitmentProgress).where(CommitmentProgress.evidence_span_id.in_(span_ids))
        )
    if submission_ids:
        await session.execute(
            delete(AcademicSubmissionState).where(AcademicSubmissionState.submission_id.in_(submission_ids))
        )
        await session.execute(delete(AcademicSubmission).where(AcademicSubmission.id.in_(submission_ids)))
    if work_ids:
        await session.execute(
            delete(AcademicSourceLink).where(
                AcademicSourceLink.owner_user_id == owner_user_id,
                AcademicSourceLink.object_type == "academic_work",
                AcademicSourceLink.object_id.in_(work_ids),
            )
        )
        await session.execute(delete(AcademicWork).where(AcademicWork.id.in_(work_ids)))
    if commitment_ids:
        await session.execute(delete(Notification).where(Notification.commitment_id.in_(commitment_ids)))
        await session.execute(delete(PlanBlock).where(PlanBlock.commitment_id.in_(commitment_ids)))
        await session.execute(delete(WorkSession).where(WorkSession.commitment_id.in_(commitment_ids)))
        await session.execute(delete(CommitmentProgress).where(CommitmentProgress.commitment_id.in_(commitment_ids)))
        await session.execute(delete(WorkBreakdownItem).where(WorkBreakdownItem.commitment_id.in_(commitment_ids)))
        await session.execute(delete(Commitment).where(Commitment.id.in_(commitment_ids)))

    if file_ids:
        await session.execute(delete(AIUsage).where(AIUsage.source_file_id.in_(file_ids)))
        await session.execute(delete(Relation).where(Relation.source_file_id.in_(file_ids)))
        await session.execute(delete(Measurement).where(Measurement.source_file_id.in_(file_ids)))
        await session.execute(delete(MemoryProposal).where(MemoryProposal.file_id.in_(file_ids)))
    if span_ids:
        await session.execute(delete(ClaimEvidence).where(ClaimEvidence.span_id.in_(span_ids)))
        await session.execute(delete(EvidenceSpan).where(EvidenceSpan.id.in_(span_ids)))
    if document_ids:
        await session.execute(delete(EvidenceDocument).where(EvidenceDocument.id.in_(document_ids)))
    if search_ids:
        await session.execute(delete(EmbeddingRecord).where(EmbeddingRecord.search_document_id.in_(search_ids)))
        await session.execute(delete(SearchDocument).where(SearchDocument.id.in_(search_ids)))
    if run_ids:
        await session.execute(delete(DerivationAttempt).where(DerivationAttempt.derivation_run_id.in_(run_ids)))
        await session.execute(delete(DerivationRun).where(DerivationRun.id.in_(run_ids)))
    if summary_ids:
        for meeting in meetings:
            meeting.summary_id = None
            session.add(meeting)
        await session.flush()
        await session.execute(delete(MemorySummary).where(MemorySummary.id.in_(summary_ids)))
    for meeting in meetings:
        meeting.capture_id = None
        meeting.status = "scheduled"
        meeting.data = {**meeting.data, "capture_deleted": True}
        session.add(meeting)

    target_ids = list(all_source_ids | set(commitment_ids) | set(work_ids))
    await session.execute(delete(ContextLink).where(ContextLink.target_id.in_(target_ids)))
    await session.execute(
        delete(MemoryPolicy).where(
            MemoryPolicy.user_id == owner_user_id,
            MemoryPolicy.target_id.in_(target_ids),
        )
    )
    if chunk_ids:
        await session.execute(delete(ContentChunk).where(ContentChunk.id.in_(chunk_ids)))
    await session.execute(delete(CaptureArtifact).where(CaptureArtifact.capture_id == capture.id))
    if file_ids:
        await session.execute(delete(FileAttachment).where(FileAttachment.id.in_(file_ids)))
    uploads = list(
        (
            await session.execute(select(UploadSession).where(UploadSession.capture_id == capture.id))
        ).scalars().all()
    )
    await session.execute(delete(UploadSession).where(UploadSession.capture_id == capture.id))
    if job_ids:
        outbox = list(
            (
                await session.execute(
                    select(WorkflowOutbox).where(WorkflowOutbox.topic == "processing_job")
                )
            ).scalars().all()
        )
        doomed_job_ids = {str(item) for item in job_ids}
        doomed_outbox_ids = [item.id for item in outbox if str(item.payload.get("job_id")) in doomed_job_ids]
        if doomed_outbox_ids:
            await session.execute(delete(WorkflowOutbox).where(WorkflowOutbox.id.in_(doomed_outbox_ids)))
        await session.execute(delete(ProcessingJob).where(ProcessingJob.id.in_(job_ids)))
    await session.execute(
        delete(ProcessingFailure).where(
            ProcessingFailure.source_id.in_(list(all_source_ids | set(job_ids)))
        )
    )
    scopes = list(
        (
            await session.execute(select(DirtyScope).where(DirtyScope.owner_user_id == owner_user_id))
        ).scalars().all()
    )
    needles = {str(item) for item in all_source_ids}
    scope_ids = [item.id for item in scopes if any(value in json.dumps(item.source_refs) for value in needles)]
    if scope_ids:
        await session.execute(delete(DirtyScope).where(DirtyScope.id.in_(scope_ids)))
    await session.delete(capture)
    await session.flush()
    return [Path(item.stored_path) for item in attachments] + [Path(item.temp_path) for item in uploads]
