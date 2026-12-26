import uuid
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest
from sqlmodel import select

from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.context import ReviewItem
from app.models.files import Commitment, ContentChunk, FileAttachment, MemoryProposal, Notification
from app.models.kernel import Entity, Relation
from app.services.artifacts import (
    ExtractedCommitment,
    ExtractedEntity,
    ExtractedMemory,
    ExtractedRelation,
    extract_content,
    process_artifact,
    retrieve_artifact_context,
    review_memory_proposal,
)


@pytest.fixture(autouse=True)
def legacy_extractor_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the explicit compatibility mode; default document runs have separate coverage."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", False)


async def _make_text_attachment(session, tmp_path, monkeypatch, text: str) -> FileAttachment:
    from app.services import artifacts

    monkeypatch.setattr(artifacts, "UPLOAD_DIR", tmp_path)
    path = tmp_path / "notes.txt"
    path.write_text(text)
    attachment = FileAttachment(
        filename="notes.txt",
        stored_path="notes.txt",
        mime_type="text/plain",
        size_bytes=len(text),
        content_hash=uuid.uuid4().hex,
    )
    session.add(attachment)
    await session.commit()
    return attachment


@pytest.mark.integration
@pytest.mark.parametrize("grounded_phrase", [True, False])
async def test_artifact_deadline_requires_quoted_phrase_and_original_capture_clock(
    session, mock_user, tmp_path, monkeypatch, grounded_phrase: bool,
) -> None:
    text = "Submit the lab report due tomorrow." if grounded_phrase else "Submit the lab report."
    attachment = await _make_text_attachment(session, tmp_path, monkeypatch, text)
    session.add(mock_user)
    attachment.owner_user_id = mock_user.id
    session.add(attachment)
    capture = Capture(user_id=mock_user.id, kind="photo", captured_at=datetime(2026, 9, 3, 15, 30),
                      timezone="America/Vancouver")
    session.add(capture)
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=attachment.id))
    await session.commit()
    monkeypatch.setattr("app.services.artifacts._utcnow", lambda: datetime(2026, 9, 5))
    memory = ExtractedMemory(commitments=[ExtractedCommitment(
        title="Submit the lab report", due_at="2050-01-01T00:00:00", original_due_phrase="tomorrow",
        evidence_quote=text, confidence=0.99, owner_obligation=True,
    )])
    with patch("app.services.artifacts.extract_memory", AsyncMock(return_value=memory)):
        await process_artifact(session, attachment.id)
    proposal = (await session.execute(select(MemoryProposal).where(
        MemoryProposal.kind == "commitment",
    ))).scalars().one()
    if grounded_phrase:
        assert proposal.payload["due_at"] == "2026-09-05T06:59:00"
        record = (await session.execute(select(Commitment))).scalars().one()
        assert record.status == "planned"
        assert record.due_at == datetime(2026, 9, 5, 6, 59)
    else:
        assert proposal.payload["due_at"] is None
        assert proposal.status == "pending"
        assert not (await session.execute(select(Commitment))).scalars().all()
        # Correction is one decision, with immutable source evidence retained.
        await review_memory_proposal(session, proposal.id, "accept", overrides={
            "due_at": "2026-09-06T17:00:00Z", "title": "Submit lab report",
            "evidence_quote": "forged source", "owner_user_id": str(uuid.uuid4()),
        })
        record = (await session.execute(select(Commitment))).scalars().one()
        assert record.status == "planned" and record.owner_user_id == mock_user.id
        assert record.due_at == datetime(2026, 9, 6, 17)
        assert record.data["evidence_quote"] == text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_artifact_pipeline_promotes_grounded_memory(session, tmp_path, monkeypatch):
    text = "Project Atlas belongs to Biology. Submit the lab report by 2026-09-10T17:00:00."
    attachment = await _make_text_attachment(session, tmp_path, monkeypatch, text)
    memory = ExtractedMemory(
        entities=[
            ExtractedEntity(
                ref="project",
                entity_type="project",
                name="Project Atlas",
                confidence=0.98,
                evidence_quote="Project Atlas",
            ),
            ExtractedEntity(
                ref="course",
                entity_type="course",
                name="Biology",
                confidence=0.98,
                evidence_quote="Biology",
            ),
        ],
        relations=[
            ExtractedRelation(
                subject_ref="project",
                predicate="belongs_to",
                object_ref="course",
                confidence=0.96,
                evidence_quote="Project Atlas belongs to Biology",
            )
        ],
        commitments=[
            ExtractedCommitment(
                title="Submit the lab report",
                due_at="2026-09-10T17:00:00",
                confidence=0.97, owner_obligation=True,
                evidence_quote="Submit the lab report by 2026-09-10T17:00:00",
            )
        ],
    )

    with patch("app.services.artifacts.extract_memory", AsyncMock(return_value=memory)):
        await process_artifact(session, attachment.id)
        await session.commit()

    await session.refresh(attachment)
    assert attachment.processing_status == "ready"
    assert attachment.is_processed is True

    chunks = (await session.execute(select(ContentChunk))).scalars().all()
    proposals = (await session.execute(select(MemoryProposal))).scalars().all()
    entities = (await session.execute(select(Entity))).scalars().all()
    relations = (await session.execute(select(Relation))).scalars().all()
    commitments = (await session.execute(select(Commitment))).scalars().all()
    notifications = (await session.execute(select(Notification))).scalars().all()

    assert len(chunks) == 1
    assert len(proposals) == 4
    assert all(proposal.status == "accepted" for proposal in proposals)
    assert {entity.name for entity in entities} == {"Project Atlas", "Biology"}
    assert relations[0].source_file_id == attachment.id
    assert relations[0].source_chunk_id == chunks[0].id
    assert commitments[0].due_at == datetime(2026, 9, 10, 17, 0)
    assert notifications[0].commitment_id == commitments[0].id


@pytest.mark.asyncio
@pytest.mark.integration
async def test_low_confidence_memory_requires_review(session, tmp_path, monkeypatch):
    attachment = await _make_text_attachment(session, tmp_path, monkeypatch, "The possible codename is Zephyr.")
    memory = ExtractedMemory(
        entities=[
            ExtractedEntity(
                ref="name",
                entity_type="project",
                name="Zephyr",
                confidence=0.6,
                evidence_quote="Zephyr",
            )
        ]
    )
    with patch("app.services.artifacts.extract_memory", AsyncMock(return_value=memory)):
        await process_artifact(session, attachment.id)

    proposal = (await session.execute(select(MemoryProposal))).scalars().one()
    assert proposal.status == "pending"
    assert (await session.execute(select(Entity))).scalars().all() == []

    await review_memory_proposal(session, proposal.id, "accept")
    await session.commit()
    assert (await session.execute(select(Entity))).scalars().one().name == "Zephyr"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_content_remains_searchable_when_semantic_ai_is_unavailable(session, tmp_path, monkeypatch):
    attachment = await _make_text_attachment(session, tmp_path, monkeypatch, "Mitochondria produce cellular energy.")
    with patch("app.services.artifacts.extract_memory", AsyncMock(side_effect=RuntimeError("offline"))):
        await process_artifact(session, attachment.id)
        await session.commit()

    await session.refresh(attachment)
    assert attachment.processing_status == "ready"
    assert "semantic extraction unavailable" in attachment.processing_error
    context, citations = await retrieve_artifact_context(session, "cellular energy")
    assert "Mitochondria" in context
    assert citations[0]["filename"] == "notes.txt"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_audio_uses_core_transcription_provider(session, tmp_path):
    audio_path = tmp_path / "lecture.mp3"
    audio_path.write_bytes(b"test audio")
    with patch(
        "app.services.artifacts.transcribe_media",
        AsyncMock(
            return_value=[("Lecture transcript", "transcript", {"start_seconds": 0.0, "parser": "provider_transcript"})]
        ),
    ):
        blocks = await extract_content(session, audio_path, "audio/mpeg", "lecture.mp3")
    assert blocks == [("Lecture transcript", "transcript", {"start_seconds": 0.0, "parser": "provider_transcript"})]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_scanned_pdf_pages_use_core_ocr_provider(session, tmp_path):
    import pymupdf

    pdf_path = tmp_path / "scan.pdf"
    document = pymupdf.open()
    document.new_page()
    document.save(pdf_path)
    document.close()

    with patch("app.services.artifacts._ocr_image", AsyncMock(return_value="Scanned assignment")):
        blocks = await extract_content(session, pdf_path, "application/pdf", "scan.pdf")
    assert blocks == [
        (
            "Scanned assignment",
            "ocr",
            {
                "page": 1,
                "parser": "vision_ocr",
                "quality_state": "unreviewed",
                "requires_review": False,
            },
        )
    ]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_unreadable_image_is_reviewed_without_semantic_enrichment(
    session,
    mock_user,
    tmp_path,
    monkeypatch,
):
    from app.services import artifacts

    monkeypatch.setattr(artifacts, "UPLOAD_DIR", tmp_path)
    image_path = tmp_path / "whiteboard.jpg"
    image_path.write_bytes(b"placeholder")
    attachment = FileAttachment(
        owner_user_id=mock_user.id,
        filename="whiteboard.jpg",
        stored_path="whiteboard.jpg",
        mime_type="image/jpeg",
        size_bytes=image_path.stat().st_size,
        content_hash=uuid.uuid4().hex,
    )
    session.add(attachment)
    await session.commit()

    with (
        patch("app.services.artifacts._process_image", return_value="encoded"),
        patch("app.services.artifacts._ocr_image", AsyncMock(return_value="")),
        patch("app.services.artifacts.extract_memory", AsyncMock()) as extract_memory_mock,
    ):
        await process_artifact(session, attachment.id)
        await session.commit()

    await session.refresh(attachment)
    assert attachment.processing_status == "ready"
    assert attachment.ai_metadata["extraction_quality"] == "unusable"
    assert "Original preserved" in attachment.processing_error
    extract_memory_mock.assert_not_awaited()
    chunk = (await session.execute(select(ContentChunk))).scalars().one()
    assert chunk.content_type == "ocr_status"
    review = (await session.execute(select(ReviewItem))).scalars().one()
    assert review.kind == "processing_quality"
    assert review.payload["quality_state"] == "unusable"
    jobs = (await session.execute(select(ProcessingJob))).scalars().all()
    assert {job.stage: job.status for job in jobs} == {
        "content_extraction": "completed",
        "classification": "completed",
        "memory_enrichment": "skipped",
    }


@pytest.mark.asyncio
@pytest.mark.integration
async def test_capture_status_ignores_superseded_job_versions(
    session, mock_user
) -> None:
    from app.models.captures import ProcessingJob
    from app.services.jobs import refresh_capture_status

    capture = Capture(
        user_id=mock_user.id,
        kind="photo",
        status="processing",
        captured_at=datetime(2026, 10, 25, 18, 0),
    )
    session.add(capture)
    await session.flush()
    file_id = uuid.uuid4()
    session.add(
        ProcessingJob(
            target_type="file_attachment",
            target_id=file_id,
            stage="content_extraction",
            processor="core.artifact",
            status="failed",
            input_version=1,
            capture_id=capture.id,
        )
    )
    session.add(
        ProcessingJob(
            target_type="file_attachment",
            target_id=file_id,
            stage="content_extraction",
            processor="core.artifact",
            status="completed",
            input_version=2,
            capture_id=capture.id,
        )
    )
    await session.flush()

    refreshed = await refresh_capture_status(session, capture.id)

    assert refreshed is not None
    assert refreshed.status == "ready"


@pytest.mark.unit
def test_document_instructions_are_not_promoted_to_commitments() -> None:
    from app.services.artifacts import _sanitize_memory

    memory = ExtractedMemory(
        commitments=[
            ExtractedCommitment(
                title="Label three tubes",
                confidence=0.98,
                evidence_quote="Label 3 tubes.",
            ),
            ExtractedCommitment(
                title="Wash and clean up",
                confidence=0.98,
                evidence_quote="Wash and clean up!",
            ),
            ExtractedCommitment(
                title="Email the TA about lab safety",
                confidence=0.97,
                evidence_quote="I need to email the TA about lab safety.",
            ),
            ExtractedCommitment(
                title="Submit the lab report",
                due_at="2026-10-30T17:00:00",
                confidence=0.97,
                evidence_quote="Submit the lab report by 2026-10-30T17:00:00",
            ),
        ]
    )

    sanitized = _sanitize_memory(memory)

    assert [item.title for item in sanitized.commitments] == [
        "Email the TA about lab safety",
        "Submit the lab report",
    ]
