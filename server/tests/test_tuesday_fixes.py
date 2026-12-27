"""Regression replays for the ordinary-Tuesday failures; model responses are scripted here."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlmodel import select

from app.models.accounting import AIUsage
from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.claims import MemoryClaim
from app.models.files import Commitment, FileAttachment
from app.models.intelligence import DerivationRun
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.incremental import Interpretation
from app.services.processing_coverage import day_report
from tests.test_incremental_intelligence import event, incremental_settings, process_pending  # noqa: F401

pytestmark = pytest.mark.integration
VOICE = (
    "I'm pretty sure I finished most of that physics worksheet today, but I still need to do the last few "
    "questions before the test Thursday. Oh, and I need to finish my Chemistry lab report, but I don't "
    "remember if the teacher said Friday or Monday. Also, I've been thinking about making some kind of "
    "satellite tracking system. That might be fun, although I don't really know if I'll actually do it. "
    "And I should email Sid about what we're doing at Coding Club this week."
)


def install_model(monkeypatch: Any, response: Any, *, tokens: Any = 500, repair: bool | str = False) -> None:
    calls = 0

    async def model(messages: Any, info: Any) -> Any:
        nonlocal calls
        calls += 1
        payload = json.loads(
            next(
                p.content
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, UserPromptPart)
            )
        )
        if repair in {"authority", "question", "coverage"} and calls == 1:
            proposed = response(payload)
            if repair == "authority":
                proposed["proposals"][0]["observation"]["modality"] = "reported"
            elif repair == "coverage":
                proposed["proposals"] = proposed["proposals"][:1]
            else:
                proposed["proposals"].append(
                    {
                        "span_id": payload["evidence"][0]["span_id"],
                        "observation": {
                            "kind": "information_gap",
                            "statement": "When is Chemistry due?",
                            "quote": "I don't remember if the teacher said Friday or Monday",
                        },
                    }
                )
            return ModelResponse(
                parts=[ToolCallPart(info.output_tools[0].name, proposed)],
                usage=RequestUsage(input_tokens=tokens, output_tokens=100),
            )
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    (
                        {
                            "summary": "Malformed",
                            "proposals": [
                                {
                                    "span_id": payload["evidence"][0]["span_id"],
                                    "observation": {
                                        "kind": "commitment",
                                        "statement": "Finish work",
                                        "quote": "Finish work",
                                    },
                                }
                            ],
                        }
                        if repair and calls == 1
                        else response(payload)
                    ),
                )
            ],
            usage=RequestUsage(input_tokens=tokens, output_tokens=100),
        )

    monkeypatch.setattr(
        "app.services.intelligence._configured_model", lambda *args: (FunctionModel(model), "test", "scripted")
    )


def voice_output(payload: Any) -> Any:
    span = payload["evidence"][0]["span_id"]
    observations = []
    for title, quote in [
        ("Finish the physics worksheet", "I still need to do the last few questions before the test Thursday"),
        ("Finish the Chemistry lab report", "I need to finish my Chemistry lab report"),
        ("Email Sid about Coding Club", "I should email Sid about what we're doing at Coding Club this week"),
    ]:
        observations.append(
            {
                "kind": "commitment",
                "statement": title,
                "quote": quote,
                "confidence": 0.99,
                "action": {"title": title, "intent": "obligation"},
            }
        )
    # Previously, one malformed OPTIONAL deadline erased the entire obligation.
    observations[0]["action"]["due_expression"] = "Thursday"
    observations[1]["requires_review"] = True
    observations[1]["information_gap"] = {
        "question": "Is Chemistry due Friday or Monday?",
        "answer_kind": "date",
        "resolution_mode": "unknown",
        "quote": "I don't remember if the teacher said Friday or Monday",
    }
    observations.extend(
        [
            {
                "kind": "idea",
                "statement": "Considering a satellite tracking system; not committed.",
                "quote": "I've been thinking about making some kind of satellite tracking system",
                "confidence": 0.99,
                "modality": "possible",
                "subject": {
                    "name": "satellite tracking system",
                    "type": "concept",
                    "quote": "satellite tracking system",
                    "context": "tentative idea",
                },
            },
            {
                "kind": "information_gap",
                "statement": "Chemistry deadline unknown.",
                "quote": "I don't remember if the teacher said Friday or Monday",
                "confidence": 0.99,
                "information_gap": {
                    "question": "When is the Chemistry report due?",
                    "quote": "I don't remember if the teacher said Friday or Monday",
                    "resolution_mode": "authorized_records",
                    "answer_kind": "date",
                },
            },
        ]
    )
    return {
        "summary": "Tuesday",
        "proposals": [{"span_id": span, "observation": x} for x in observations],
        "activities": [
            {"anchor_span_id": span, "evidence_span_ids": [span], "title": "Working on Chemistry", "confidence": 0.8}
        ],
    }


@pytest.mark.parametrize("repair", [False, True, "authority", "question"])
@pytest.mark.parametrize("intent,expected_tasks", [("voice_note", 3), ("class_capture", 0)])
async def test_native_voice_persists_obligations_ideas_and_questions(
    session: Any, mock_user: Any, monkeypatch: Any, intent: Any, expected_tasks: Any, repair: bool | str
) -> None:
    install_model(monkeypatch, voice_output, repair=repair)
    monkeypatch.setattr(
        "app.services.artifact_workflow.extract_content",
        AsyncMock(return_value=[(VOICE, "transcript", {"parser": "provider_transcript"})]),
    )
    session.add(mock_user)
    capture = Capture(
        user_id=mock_user.id,
        kind="audio",
        intent=intent,
        captured_at=datetime.now(UTC).replace(tzinfo=None),
        timezone="America/Vancouver",
    )
    file = FileAttachment(
        owner_user_id=mock_user.id,
        filename="voice.m4a",
        stored_path="synthetic.m4a",
        mime_type="audio/mp4",
        content_hash="voice-tuesday",
    )
    session.add_all([capture, file])
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=file.id))
    job = ProcessingJob(
        capture_id=capture.id,
        target_type="file_attachment",
        target_id=file.id,
        stage="content_extraction",
        processor="core.artifact",
    )
    session.add_all(
        [
            job,
            *[
                ProcessingJob(
                    capture_id=capture.id,
                    target_type="file_attachment",
                    target_id=file.id,
                    stage=stage,
                    processor="core.artifact",
                )
                for stage in ("classification", "memory_enrichment")
            ],
        ]
    )
    await session.flush()
    await run_artifact_workflow_job(session, job)
    await process_pending(session)
    tasks = (await session.execute(select(Commitment))).scalars().all()
    from app.models.processing import TimelineEntry

    assert not (await session.execute(select(TimelineEntry))).scalars().all()
    assert len(tasks) == expected_tasks
    usage = (await session.execute(select(AIUsage))).scalars().all()
    assert len(usage) == (2 if repair and not (repair == "authority" and intent == "class_capture") else 1)
    assert all("satellite" not in task.title.lower() for task in tasks)
    assert all(task.due_at is None for task in tasks)
    claims = (await session.execute(select(MemoryClaim))).scalars().all()
    assert any(c.data.get("observation_kind") == "idea" for c in claims)
    assert any(c.data.get("information_gap") for c in claims)
    from app.services.situational_memory import inspect_situation

    situation = await inspect_situation(
        session, user_id=mock_user.id, area_id=None, query="satellite tracking system", allow_semantic=False
    )
    assert situation["observations"]


async def test_over_limit_response_is_accounted_and_failure_is_visible(
    session: Any, mock_user: Any, monkeypatch: Any
) -> None:
    install_model(monkeypatch, lambda p: {"summary": "Bounded", "proposals": []}, tokens=200000)
    now = datetime.now(UTC).replace(tzinfo=None)
    await event(session, mock_user, now, "app_usage", {"app": "Code", "title": "parser.py"})
    jobs = await process_pending(session)
    assert jobs[0].status == "failed"
    usage = (await session.execute(select(AIUsage))).scalars().one()
    assert usage.input_tokens == 200000
    run = (await session.execute(select(DerivationRun))).scalars().one()
    assert len(run.output_refs["provider_responses"]) == 1
    report = await day_report(session, mock_user.id, now - timedelta(hours=1), now + timedelta(hours=1))
    assert report["usage"]["requests"] == 1
    assert report["coverage"] == {"failed": 1}


async def test_pending_and_unprocessed_evidence_count_without_jobs(session: Any, mock_user: Any) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    await event(session, mock_user, now, "app_usage", {"app": "Code"})
    session.add(Capture(user_id=mock_user.id, kind="audio", intent="voice_note", captured_at=now))
    await session.flush()
    report = await day_report(session, mock_user.id, now - timedelta(hours=1), now + timedelta(hours=1))
    assert report["coverage"] == {"pending": 1, "unprocessed": 1}


async def test_embedding_requests_and_failures_are_owner_accounted(
    session: Any, mock_user: Any, monkeypatch: Any
) -> None:
    from app.services import ai

    session.add(mock_user)
    await session.flush()
    deployments = [
        SimpleNamespace(
            provider="test", model="test", api_key="test", api_base="https://invalid", embedding_dimensions=2
        )
    ] * 2
    monkeypatch.setattr(ai.model_router, "require", lambda role: deployments)
    request = AsyncMock(
        side_effect=[
            RuntimeError("provider unavailable"),
            SimpleNamespace(
                data=[SimpleNamespace(index=0, embedding=[0.1, 0.2])],
                usage=SimpleNamespace(prompt_tokens=17, cost=0.001),
            ),
        ]
    )
    monkeypatch.setattr(ai, "AsyncOpenAI", lambda **kw: SimpleNamespace(embeddings=SimpleNamespace(create=request)))
    result = await ai.embeddings_with_fallback(
        ["private synthetic text"], db_session=session, owner_user_id=mock_user.id
    )
    assert result == [[0.1, 0.2]]
    usage = (await session.execute(select(AIUsage))).scalars().all()
    assert len(usage) == 2 and all(x.owner_user_id == mock_user.id for x in usage)
    assert sum(x.input_tokens for x in usage) == 17
    assert sum(x.cost for x in usage) == 0.001
    assert usage[0].data["cost_known"] is False


def test_commitment_contract_requires_action_before_persistence() -> None:
    import uuid

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Interpretation.model_validate(
            {
                "summary": "invalid",
                "proposals": [
                    {
                        "span_id": str(uuid.uuid4()),
                        "observation": {
                            "kind": "commitment",
                            "statement": "Email Sid",
                            "quote": "Email Sid",
                            "confidence": 0.9,
                        },
                    }
                ],
            }
        )


def test_distributed_activitywatch_copies_preserve_short_samples() -> None:
    import importlib.util

    root = Path(__file__).resolve().parents[2]
    server = root / "server/extensions/com.lifelog.aw"
    client = root / "lifelog_client/extensions/com.lifelog.aw"
    for filename in ["collector.py", "processor.py", "manifest.json"]:
        assert (server / filename).read_bytes() == (client / filename).read_bytes()
    spec = importlib.util.spec_from_file_location("aw_fix", server / "processor.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = module.normalize(
        {
            "events": [
                {
                    "id": 1,
                    "duration": 1,
                    "bucket_type": "window",
                    "bucket_id": "mac",
                    "timestamp": "2026-10-20T22:20:00Z",
                    "data": {"app": "Terminal", "title": "FAILED"},
                }
            ]
        }
    )
    assert len(rows) == 1 and rows[0]["data"]["source_event_id"] == 1


async def test_real_image_bytes_become_citable_ocr_and_qualified_visual_memory(
    session: Any, mock_user: Any, monkeypatch: Any, tmp_path: Any
) -> None:
    from PIL import Image

    from app.models.evidence import EvidenceDocument
    from app.services.model_router import ModelRole

    image = tmp_path / "poster.png"
    Image.new("RGB", (32, 32), "white").save(image)
    original = image.read_bytes()
    vision = AsyncMock(
        return_value=json.dumps(
            {"transcript": "Electronics demonstration Saturday", "description": "A small circuit board is visible."}
        )
    )
    monkeypatch.setattr("app.services.artifacts.call_llm", vision)
    monkeypatch.setattr("app.services.artifact_workflow.UPLOAD_DIR", tmp_path)

    def output(payload: Any) -> Any:
        return {
            "summary": "Visual evidence",
            "proposals": [
                {
                    "span_id": item["span_id"],
                    "observation": {
                        "kind": "statement",
                        "statement": item["text"],
                        "quote": item["text"],
                        "confidence": 0.99,
                    },
                }
                for item in payload["evidence"]
            ],
        }

    install_model(monkeypatch, output)
    session.add(mock_user)
    capture = Capture(
        user_id=mock_user.id, kind="photo", intent="user_import", captured_at=datetime.now(UTC).replace(tzinfo=None)
    )
    file = FileAttachment(
        owner_user_id=mock_user.id,
        filename="poster.png",
        stored_path="poster.png",
        mime_type="image/png",
        content_hash="synthetic-image",
    )
    session.add_all([capture, file])
    await session.flush()
    session.add(CaptureArtifact(capture_id=capture.id, file_id=file.id))
    jobs = [
        ProcessingJob(
            capture_id=capture.id,
            target_type="file_attachment",
            target_id=file.id,
            stage=stage,
            processor="core.artifact",
        )
        for stage in ("content_extraction", "classification", "memory_enrichment")
    ]
    session.add_all(jobs)
    await session.flush()
    await run_artifact_workflow_job(session, jobs[0])
    await process_pending(session)
    assert vision.call_args.kwargs["role"] == ModelRole.VISION
    assert vision.call_args.kwargs["user_prompt"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert image.read_bytes() == original
    document = (await session.execute(select(EvidenceDocument))).scalars().one()
    assert "Electronics demonstration Saturday" in document.full_text
    claims = (await session.execute(select(MemoryClaim))).scalars().all()
    visual = next(c for c in claims if "circuit board" in c.data.get("statement", ""))
    assert visual.modality == "inferred"
    assert not (await session.execute(select(Commitment))).scalars().all()


async def test_retrieval_excludes_supplied_evidence_before_limit(session: Any, mock_user: Any) -> None:
    from app.services.retrieval import retrieve, upsert_search_document

    now = datetime.now(UTC).replace(tzinfo=None)
    records = [await event(session, mock_user, now, "app_usage", {"title": "Parser error"}) for _ in range(3)]
    for row in records:
        await upsert_search_document(
            session,
            source_type="event",
            source_id=row.id,
            content="Parser error",
            metadata={"owner_user_id": str(mock_user.id)},
            generate_embedding=False,
        )
    hits = await retrieve(
        session, "Parser", user_id=mock_user.id, limit=1, exclude_source_ids={row.id for row in records[:2]}
    )
    assert [hit.source_id for hit in hits] == [records[2].id]


async def test_daily_coverage_respects_owner_and_private_capture(session: Any, mock_user: Any) -> None:
    from app.models.auth import User

    other = User(username="coverage-other", hashed_password="unused")
    session.add_all([mock_user, other])
    await session.flush()
    now = datetime.now(UTC).replace(tzinfo=None)
    session.add_all(
        [
            Capture(user_id=mock_user.id, kind="photo", captured_at=now, privacy={"excluded": True}),
            Capture(user_id=other.id, kind="photo", captured_at=now),
        ]
    )
    await session.flush()
    report = await day_report(session, mock_user.id, now - timedelta(hours=1), now + timedelta(hours=1))
    assert report["evidence_units"] == 0
    assert report["coverage"] == {}


async def test_openrouter_native_audio_uses_supported_transcription_endpoint(
    session: Any, mock_user: Any, monkeypatch: Any, tmp_path: Any
) -> None:
    from app.services import ai

    session.add(mock_user)
    await session.flush()
    # EH: remote audio needs every sensitive category consented.
    from app.services.amendments import (
        SENSITIVE_CATEGORIES,
        set_sensitive_consent,
    )
    await set_sensitive_consent(
        session, mock_user.id, {c: True for c in SENSITIVE_CATEGORIES})
    await session.flush()
    audio = tmp_path / "native.m4a"
    audio.write_bytes(b"synthetic-audio")
    monkeypatch.setattr(
        ai,
        "_provider_candidates",
        lambda role: [
            {
                "provider_name": "openrouter",
                "model": "openrouter/whisper-1",
                "api_key": "test",
                "api_base": "https://openrouter.ai/api/v1",
            }
        ],
    )
    request = AsyncMock(
        return_value=SimpleNamespace(
            text=VOICE, usage={"seconds": 27, "cost": 0.0027, "input_tokens": None, "output_tokens": None}
        )
    )
    monkeypatch.setattr(
        ai,
        "AsyncOpenAI",
        lambda **kw: SimpleNamespace(audio=SimpleNamespace(transcriptions=SimpleNamespace(create=request))),
    )
    forbidden = AsyncMock(side_effect=AssertionError("Unsupported LiteLLM route used"))
    monkeypatch.setattr(ai.litellm, "atranscription", forbidden)
    transcript = await ai.transcribe_audio(str(audio), db_session=session, owner_user_id=mock_user.id)
    assert transcript == VOICE
    assert request.call_args.kwargs["model"] == "openai/whisper-1"
    forbidden.assert_not_called()
    usage = (await session.execute(select(AIUsage))).scalars().one()
    assert usage.cost == 0.0027
    assert usage.data["duration_seconds"] == 27
    assert usage.data["cost_known"] is True
    assert usage.data["token_usage_available"] is False


async def test_withheld_obligation_is_incomplete_not_silently_successful(
    session: Any, mock_user: Any, monkeypatch: Any
) -> None:
    original = voice_output

    def uncertain(payload: Any) -> Any:
        output = original(payload)
        output["proposals"][0]["observation"]["modality"] = "possible"
        return output

    monkeypatch.setattr("tests.test_tuesday_fixes.voice_output", uncertain)
    await test_native_voice_persists_obligations_ideas_and_questions(
        session, mock_user, monkeypatch, "voice_note", 2, False
    )
    jobs = (
        (await session.execute(select(ProcessingJob).where(ProcessingJob.stage == "incremental_interpretation")))
        .scalars()
        .all()
    )
    assert jobs[0].output_refs["coverage"] == "incomplete"
    run = (
        (await session.execute(select(DerivationRun).where(DerivationRun.purpose == "incremental_interpretation")))
        .scalars()
        .one()
    )
    assert any(x["reason"] == "obligation_not_materialized" for x in run.output_refs["rejections"])


async def test_explicit_voice_cues_omitted_from_proposals_trigger_bounded_repair(
    session: Any, mock_user: Any, monkeypatch: Any
) -> None:
    await test_native_voice_persists_obligations_ideas_and_questions(
        session, mock_user, monkeypatch, "voice_note", 3, "coverage"
    )


async def test_capture_extraction_failure_is_failed_coverage_without_interpretation_job(
    session: Any, mock_user: Any
) -> None:
    session.add(mock_user)
    now = datetime.now(UTC).replace(tzinfo=None)
    session.add(Capture(user_id=mock_user.id, kind="audio", intent="voice_note", captured_at=now, status="failed"))
    await session.flush()
    report = await day_report(session, mock_user.id, now - timedelta(hours=1), now + timedelta(hours=1))
    assert report["coverage"] == {"failed": 1}
