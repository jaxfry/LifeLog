"""Release one complete capture bundle to the shared interpretation agent."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.captures import Capture, CaptureArtifact, ProcessingJob, UploadSession
from app.models.context import MemoryPolicy
from app.models.evidence import EvidenceDocument
from app.models.files import FileAttachment
from app.services.derivations import fingerprint
from app.services.incremental import queue_mature_scopes, record_evidence_change, request_reconsideration


async def queue_document_interpretation(
    session: AsyncSession, *, owner: uuid.UUID, document: EvidenceDocument,
    capture: Capture | None,
) -> None:
    if capture is None:
        await record_evidence_change(session, owner=owner, kind="evidence_document", identifier=document.id,
                                     occurred_at=document.created_at, document_group=str(document.id))
        return
    files = (await session.execute(select(FileAttachment).join(
        CaptureArtifact, CaptureArtifact.file_id == FileAttachment.id,
    ).where(CaptureArtifact.capture_id == capture.id).order_by(CaptureArtifact.sequence))).scalars().all()
    uploads = await session.scalar(select(UploadSession.id).where(
        UploadSession.capture_id == capture.id, UploadSession.status.in_(["pending", "uploading"]),
    ).limit(1))
    jobs = (await session.execute(select(ProcessingJob).where(
        ProcessingJob.capture_id == capture.id, ProcessingJob.stage == "content_extraction",
    ))).scalars().all()
    finished = {job.target_id for job in jobs if job.status == "completed" and any(
        file.id == job.target_id and file.processing_version == job.input_version for file in files
    )}
    capture.classification = {**capture.classification, "reading": {"status": "pending",
        "reason": "waiting_for_pages" if uploads or any(file.id not in finished for file in files) else "queued"}}
    session.add(capture)
    expected = capture.context_hints.get("expected_artifacts", 0)
    missing = isinstance(expected, int) and len(files) < expected
    if uploads or missing or any(file.id not in finished for file in files):
        return
    documents = (await session.execute(select(EvidenceDocument).where(
        EvidenceDocument.capture_id == capture.id, EvidenceDocument.owner_user_id == owner,
        EvidenceDocument.is_superseded == False, EvidenceDocument.source_file_id.in_([file.id for file in files]),
    ))).scalars().all()
    positions = {file.id: index for index, file in enumerate(files)}
    documents = sorted(documents, key=lambda row: positions[row.source_file_id])
    if documents:
        # New pages or a source revision reconsider the WHOLE document, including
        # unchanged pages. Replaying this normalized version does no extra work.
        policy = await session.scalar(select(MemoryPolicy).where(
            MemoryPolicy.user_id == owner, MemoryPolicy.target_type == "capture", MemoryPolicy.target_id == capture.id,
        ))
        area = (uuid.UUID(sorted(policy.allowed_area_ids)[0]) if policy and policy.visibility == "selected_areas"
                and policy.allowed_area_ids else None)
        sources = [("capture", capture.id)] if capture.text_content else []
        sources.extend(("evidence_document", source.id) for source in documents)
        scope = await request_reconsideration(session, owner=owner, area=area,
            sources=sources, mode="incremental",
            request_key=f"document-bundle:{capture.id}:{fingerprint([str(source.id) for source in documents])}")
        order = {str(identifier): index for index, (_, identifier) in enumerate(sources)}
        scope.source_refs = sorted(scope.source_refs, key=lambda ref: order[ref["id"]])
        # The automatic first pass can recover explicit deadlines without a second
        # provider request. An explicit retry always uses the normal interpreter.
        if (len(documents) == len(sources) == 1 and documents[0].structure.get("chunks")
                and all(c["locator"].get("parser") == "local_ocr" for c in documents[0].structure["chunks"])):
            scope.source_refs = [{**ref, "local_ocr": True} for ref in scope.source_refs]
        session.add(scope)
        capture.classification = {**capture.classification, "reading": {
            "status": "pending" if scope.status != "resolved" else "completed", "scope_id": str(scope.id)}}
        session.add(capture)
        await session.flush()
        await queue_mature_scopes(session)
