import json
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.auth import User
from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.claims import MemoryClaim
from app.models.evidence import EvidenceDocument, EvidenceSpan
from app.models.files import Commitment, FileAttachment
from app.models.intelligence import DerivationRun, DirtyScope
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.artifacts import DocumentTranscripts, _parse_model_json, extract_content
from app.services.document_budget import DocumentCapacityError, document_budget
from app.services.incremental import queue_mature_scopes, run_incremental_job
from app.services.memory_dependencies import invalidate

pytestmark = pytest.mark.integration


async def make_pages(session: AsyncSession, owner: User, count: int = 5) -> tuple[Capture, list[ProcessingJob]]:
    session.add(owner)
    capture = Capture(user_id=owner.id, kind="file", captured_at=datetime(2026, 10, 26))
    session.add(capture)
    await session.flush()
    jobs = []
    for index in range(count):
        file = FileAttachment(owner_user_id=owner.id, filename=f"page-{index + 1}.txt",
            mime_type="text/plain", stored_path=f"synthetic-{index}", content_hash=uuid.uuid4().hex)
        session.add(file)
        await session.flush()
        session.add(CaptureArtifact(capture_id=capture.id, file_id=file.id, sequence=index))
        for stage in ("content_extraction", "classification", "memory_enrichment"):
            job = ProcessingJob(capture_id=capture.id, target_type="file_attachment", target_id=file.id,
                                stage=stage, processor="test")
            session.add(job)
            if stage == "content_extraction":
                jobs.append(job)
    await session.flush()
    return capture, jobs


async def test_document_agent_sees_all_pages_and_can_ground_cross_page_deadline(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(settings, "INTELLIGENCE_QUIET_SECONDS", 0)
    monkeypatch.setattr(settings, "AI_DAILY_BUDGET_USD", None)
    _capture, jobs = await make_pages(session, mock_user)
    texts = ["Complete the Cedar report. This is the document title.",
             *[(f"Appendix {index}. " + "Recorded measurements and supporting detail. " * 160).rstrip()
               for index in range(3)],
             "Correction for the Cedar report: the deadline is Friday, November 6, 2026, not Monday."]
    extractor = AsyncMock(side_effect=[[(text, "document_text", {"page": index + 1})]
                                      for index, text in enumerate(texts)])
    monkeypatch.setattr("app.services.artifact_workflow.extract_content", extractor)
    for job in jobs[:-1]:
        await run_artifact_workflow_job(session, job)
        assert not (await session.execute(select(DirtyScope))).scalars().all()
    await run_artifact_workflow_job(session, jobs[-1])
    scope = (await session.execute(select(DirtyScope))).scalars().one()
    assert len(scope.source_refs) == 5
    assert ":document:" in scope.reason
    calls = []

    async def model(messages: list, info: AgentInfo) -> ModelResponse:
        prompt = next(part.content for message in messages if isinstance(message, ModelRequest)
                      for part in message.parts if isinstance(part, UserPromptPart))
        payload = json.loads(prompt)
        calls.append(payload)
        for number, text in enumerate(texts, start=1):
            covered = set()
            for item in payload["evidence"]:
                if item["page_number"] == number:
                    offset = item["locator"]["character_offset"]
                    assert item["text"] == text[offset:offset + len(item["text"])]
                    covered.update(range(offset, offset + len(item["text"])))
            assert covered == set(range(len(text)))
        order = [item["page_number"] for item in payload["evidence"]]
        assert order == sorted(order)
        whole = payload["document_context"]["span_id"]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
            "summary": "A source obligation has a deadline corrected on the final page.",
            "proposals": [{"span_id": whole, "observation": {
                "kind": "commitment", "statement": "The Cedar report is due November 6, 2026.",
                "quote": "Complete the Cedar report.", "confidence": 0.98,
                "action": {"title": "Complete the Cedar report", "intent": "obligation",
                           "due_expression": "Friday, November 6, 2026",
                           "deadline_quote": texts[-1]},
            }}],
        })])

    monkeypatch.setattr("app.services.intelligence._configured_model",
                        lambda *args: (FunctionModel(model), "test", "scripted-document"))
    await queue_mature_scopes(session)
    job = (await session.execute(select(ProcessingJob).where(
        ProcessingJob.stage == "incremental_interpretation"))).scalars().one()
    await run_incremental_job(session, job)
    assert len(calls) == 1
    assert job.status == "completed", job.error_message
    claim = (await session.execute(select(MemoryClaim).where(MemoryClaim.kind == "commitment"))).scalars().one()
    assert claim.data["proposed_action"]["due_expression"] == "Friday, November 6, 2026"
    assert not claim.data.get("action_grounding_rejected")
    assert not (await session.execute(select(Commitment))).scalars().all()  # Source instructions require review.
    run = (await session.execute(select(DerivationRun).where(
        DerivationRun.purpose == "incremental_interpretation"))).scalars().one()
    assert run.budget_snapshot["max_tokens"] > settings.INTELLIGENCE_MAX_TOKENS
    assert run.budget_snapshot["max_output_tokens"] > 8192
    assert run.budget_snapshot["pages"] == 5
    composite = (await session.execute(select(EvidenceDocument).where(
        EvidenceDocument.parser == "core.document_context"))).scalars().one()
    assert texts[-1] in composite.full_text
    original = uuid.UUID(scope.source_refs[0]["id"])
    await invalidate(session, mock_user.id, {("evidence_document", original)})
    await session.refresh(composite)
    assert composite.full_text == "" and composite.is_superseded
    spans = (await session.execute(select(EvidenceSpan).where(EvidenceSpan.document_id == composite.id))).scalars()
    assert all(not span.text for span in spans)
    from app.services.document_context import whole_document_span

    source_spans = [await session.get(EvidenceSpan, uuid.UUID(item["span_id"])) for item in calls[0]["evidence"]]
    restored = await whole_document_span(session, owner=mock_user.id, spans=source_spans)
    assert restored.document_id != composite.id and texts[-1] in restored.text


async def test_scanned_pdf_uses_one_ordered_vision_request(
    session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pymupdf

    path = tmp_path / "three-pages.pdf"
    with pymupdf.open() as pdf:
        for _index in range(3):
            pdf.new_page()
        pdf.save(path)
    call = AsyncMock(return_value=json.dumps({"pages": [
        {"page": 1, "transcript": "Cedar report"}, {"page": 2, "transcript": "Continued instructions"},
        {"page": 3, "transcript": "Deadline corrected to Friday"},
    ]}))
    monkeypatch.setattr("app.services.artifacts.call_llm", call)
    blocks = await extract_content(session, path, "application/pdf", "three-pages.pdf")
    call.assert_awaited_once()
    args = call.call_args.args
    assert len([part for part in args[2] if part["type"] == "image_url"]) == 3
    assert [block[2]["page"] for block in blocks] == [1, 2, 3]
    assert blocks[-1][0] == "Deadline corrected to Friday"
    assert call.call_args.kwargs["max_tokens"] >= 8192


async def test_missing_ocr_page_is_rejected(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.artifacts import ocr_document_pages

    monkeypatch.setattr("app.services.artifacts.call_llm", AsyncMock(return_value=json.dumps({
        "pages": [{"page": 1, "transcript": "Only the first page"}],
    })))
    with pytest.raises(RuntimeError, match="omitted"):
        await ocr_document_pages(session, [(1, "fake", "image/jpeg"), (2, "fake", "image/jpeg")], "document")
    with pytest.raises(RuntimeError, match="invalid"):
        _parse_model_json('{"pages":[{"page":1,"transcript":"cut off', DocumentTranscripts)


def test_document_budget_scales_and_refuses_to_silently_split(monkeypatch: pytest.MonkeyPatch) -> None:
    small = document_budget("Short document", pages=1)
    large = document_budget("Detailed evidence. " * 2500, pages=12)
    assert large.max_output_tokens > small.max_output_tokens
    assert large.max_total_tokens > small.max_total_tokens
    assert large.timeout_seconds > small.timeout_seconds
    monkeypatch.setattr(settings, "DOCUMENT_CONTEXT_TOKENS", 16384)
    with pytest.raises(DocumentCapacityError, match="context"):
        document_budget("Detailed evidence. " * 2500, pages=12)


async def test_multiple_uploaded_images_share_one_vision_call(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.artifacts import PageTranscript

    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    capture, jobs = await make_pages(session, mock_user, 3)
    files = (await session.execute(select(FileAttachment))).scalars().all()
    for file in files:
        file.mime_type = "image/png"
        session.add(file)
    await session.flush()
    monkeypatch.setattr("app.core.ai_files._process_image", lambda path: "synthetic-base64")
    vision = AsyncMock(return_value={index: PageTranscript(page=index, transcript=f"Page {index} exact text")
                                   for index in (1, 2, 3)})
    monkeypatch.setattr("app.services.artifacts.ocr_document_pages", vision)
    for job in reversed(jobs):
        await run_artifact_workflow_job(session, job)
    vision.assert_awaited_once()
    assert [image[0] for image in vision.call_args.args[1]] == [1, 2, 3]
    assert all(job.status == "completed" for job in jobs)
    scope = (await session.execute(select(DirtyScope))).scalars().one()
    assert len(scope.source_refs) == 3
    assert capture.classification["reading"]["status"] == "pending"


async def test_over_capacity_document_preserves_inputs_without_page_agent_fanout(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(settings, "DOCUMENT_CONTEXT_TOKENS", 16384)
    monkeypatch.setattr(settings, "AI_DAILY_BUDGET_USD", None)
    _capture, jobs = await make_pages(session, mock_user, 2)
    monkeypatch.setattr("app.services.artifact_workflow.extract_content", AsyncMock(
        return_value=[("Dense document evidence. " * 2000, "document_text", {"page": 1})]))
    model = AsyncMock(side_effect=AssertionError("No model should be requested for an oversized document"))
    monkeypatch.setattr("app.services.intelligence._configured_model", model)
    for job in jobs:
        await run_artifact_workflow_job(session, job)
    await queue_mature_scopes(session)
    job = (await session.execute(select(ProcessingJob).where(
        ProcessingJob.stage == "incremental_interpretation"))).scalars().one()
    await run_incremental_job(session, job)
    assert job.status == "failed" and job.error_type == "DocumentCapacityError"
    assert len(job.output_refs["pending_sources"]) == 2
    model.assert_not_called()
    assert not (await session.execute(select(MemoryClaim))).scalars().all()
    assert len((await session.execute(select(DirtyScope))).scalars().all()) == 1


async def test_declared_document_waits_for_missing_uploads_without_spending_attempts(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture, jobs = await make_pages(session, mock_user, 1)
    capture.context_hints = {"expected_artifacts": 2}
    session.add(capture)
    await session.flush()
    extractor = AsyncMock(side_effect=AssertionError("The final page has not arrived"))
    monkeypatch.setattr("app.services.artifact_workflow.extract_content", extractor)
    await run_artifact_workflow_job(session, jobs[0])
    assert jobs[0].status == "pending" and jobs[0].attempts == 0
    assert jobs[0].output_refs["reason"] == "waiting_for_pages"
    assert not (await session.execute(select(DirtyScope))).scalars().all()
    extractor.assert_not_awaited()


async def test_manual_file_processing_uses_shared_document_workflow(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.captures import WorkflowOutbox
    from app.services.artifacts import process_artifact

    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    session.add(mock_user)
    file = FileAttachment(owner_user_id=mock_user.id, filename="report.pdf", stored_path="report.pdf",
                          mime_type="application/pdf", content_hash=uuid.uuid4().hex)
    session.add(file)
    await session.flush()
    legacy = AsyncMock(side_effect=AssertionError("Do not run an independent per-chunk memory model"))
    monkeypatch.setattr("app.services.artifacts.extract_memory", legacy)
    result = await process_artifact(session, file.id)
    assert result.processing_status == "pending"
    jobs = (await session.execute(select(ProcessingJob))).scalars().all()
    assert {job.stage for job in jobs} == {"content_extraction", "classification", "memory_enrichment"}
    assert (await session.execute(select(WorkflowOutbox))).scalars().one().status == "pending"
    legacy.assert_not_awaited()


async def test_long_note_is_one_complete_input_instead_of_independent_fragments(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.incremental import InterpretationDeps, _bundle, record_evidence_change

    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    session.add(mock_user)
    text = "Earlier context. " * 1800 + "I need to finish the remaining Cedar report questions."
    capture = Capture(user_id=mock_user.id, kind="note", text_content=text, captured_at=datetime(2026, 10, 26))
    session.add(capture)
    await session.flush()
    scope = await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=capture.id,
                                         occurred_at=capture.captured_at)
    assert ":document:" in scope.reason
    bundle, deferred = await _bundle(session, scope, InterpretationDeps(session, mock_user.id, None))
    assert len(bundle) == 1 and bundle[0]["text"] == text
    assert not deferred
