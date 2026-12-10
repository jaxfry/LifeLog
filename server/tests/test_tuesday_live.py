"""Opt-in live quality checks with synthetic sources and an isolated test database."""

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.captures import Capture, CaptureArtifact, ProcessingJob
from app.models.claims import MemoryClaim
from app.models.evidence import EvidenceDocument
from app.models.files import Commitment, FileAttachment
from app.models.ingest import Event, RawLog
from app.models.intelligence import DerivationRun, MemoryReading
from app.models.processing import TimelineEntry
from app.services.artifact_workflow import run_artifact_workflow_job
from app.services.situational_memory import inspect_situation
from app.workers.process import process_log
from tests.test_incremental_intelligence import incremental_settings, process_pending  # noqa: F401
from tests.test_tuesday_fixes import VOICE

pytestmark = [
    pytest.mark.integration,
    pytest.mark.live,
    pytest.mark.skipif(os.getenv("LIFELOG_RUN_LIVE_TESTS") != "1", reason="Opt-in paid synthetic replay"),
]


@pytest.mark.parametrize("scenario", ["voice", "activity", "audio"])
@pytest.mark.parametrize("trial", [1, 2, 3])
async def test_tuesday_live_persistence(
    session: Any, mock_user: Any, monkeypatch: Any, scenario: Any, trial: Any
) -> None:
    session.add(mock_user)
    await session.flush()
    if scenario in {"voice", "audio"}:
        if scenario == "audio":
            monkeypatch.setattr(
                "app.services.artifact_workflow.UPLOAD_DIR",
                Path(__file__).resolve().parents[1] / "evaluations/tuesday_fixes",
            )
        else:
            monkeypatch.setattr(
                "app.services.artifact_workflow.extract_content",
                AsyncMock(return_value=[(VOICE, "transcript", {"parser": "provider_transcript"})]),
            )
        capture = Capture(
            user_id=mock_user.id,
            kind="audio",
            intent="voice_note",
            captured_at=datetime(2026, 10, 21, 0, 45),
            timezone="America/Vancouver",
        )
        file = FileAttachment(
            owner_user_id=mock_user.id,
            filename="synthetic-voice.m4a",
            stored_path="voice.m4a" if scenario == "audio" else "synthetic.m4a",
            mime_type="audio/mp4",
            content_hash="synthetic-tuesday",
        )
        session.add_all([capture, file])
        await session.flush()
        session.add(CaptureArtifact(capture_id=capture.id, file_id=file.id))
        stages = [
            ProcessingJob(
                capture_id=capture.id,
                target_type="file_attachment",
                target_id=file.id,
                stage=stage,
                processor="core.artifact",
            )
            for stage in ("content_extraction", "classification", "memory_enrichment")
        ]
        session.add_all(stages)
        await session.flush()
        await run_artifact_workflow_job(session, stages[0])
        await run_artifact_workflow_job(session, stages[1])
        for job in (
            await session.execute(select(ProcessingJob).where(ProcessingJob.stage == "span_enrichment"))
        ).scalars():
            await run_artifact_workflow_job(session, job)
    else:
        apps = [
            ("Code", "tracker.py — Personal satellite experiments"),
            ("Google Chrome", "Python TypeError troubleshooting"),
            ("Terminal", "zsh"),
            ("Google Chrome", "YouTube"),
        ]
        events = [
            {
                "id": i,
                "bucket_id": "aw-watcher-window_test",
                "bucket_type": "window",
                "timestamp": f"2026-10-20T22:{30 + i // 3:02}:{i % 3 * 20:02}Z",
                "duration": 20,
                "data": {"app": apps[i % 4][0], "title": apps[i % 4][1]},
            }
            for i in range(12)
        ]
        log = RawLog(
            owner_user_id=mock_user.id,
            device_id="synthetic-mac",
            extension_id="com.lifelog.aw",
            payload={"events": events},
            payload_hash="tuesday",
            processing_status="pending",
        )
        session.add(log)
        await session.flush()
        await process_log(session, log.id)
    error = None
    try:
        jobs = await process_pending(session)
    except Exception as exc:
        error = type(exc).__name__
        jobs = []
        await session.commit()
    report = {
        "synthetic_sources": True,
        "live_model": True,
        "scenario": scenario,
        "trial": trial,
        "transcription": "live synthetic audio" if scenario == "audio" else "injected transcript, not measured",
        "embeddings": "disabled",
        "error": error,
        "quiet_seconds": 0,
    }
    for name, model in [
        ("events", Event),
        ("documents", EvidenceDocument),
        ("readings", MemoryReading),
        ("claims", MemoryClaim),
        ("timeline", TimelineEntry),
        ("commitments", Commitment),
        ("usage", AIUsage),
        ("runs", DerivationRun),
        ("jobs", ProcessingJob),
    ]:
        report[name] = [row.model_dump(mode="json") for row in (await session.execute(select(model))).scalars()]
    report["situations"] = [
        await inspect_situation(session, user_id=mock_user.id, area_id=None, query=query, allow_semantic=False)
        for query in ["physics worksheet", "Chemistry lab report", "satellite tracking"]
    ]
    usages = report["usage"]
    report["totals"] = {
        "requests": len(usages),
        "input_tokens": sum(x["input_tokens"] for x in usages),
        "output_tokens": sum(x["output_tokens"] for x in usages),
        "estimated_usd": sum(x["cost"] for x in usages),
        "estimated_cad": sum(x["cost"] for x in usages) * settings.AI_USD_TO_CAD,
        "unknown_cost_requests": sum(not x["data"].get("cost_known", False) for x in usages),
    }
    directory = Path(os.getenv("LIFELOG_REPLAY_TRACE_DIR", "/tmp/lifelog-tuesday-fixed"))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{scenario}-{trial}.json").write_text(json.dumps(report, indent=2, default=str))
    assert error is None
    assert jobs and all(job.status == "completed" for job in jobs)
    assert report["totals"]["unknown_cost_requests"] == 0
    assert len(usages) <= settings.INTELLIGENCE_MAX_REQUESTS
    if scenario in {"voice", "audio"}:
        titles = [x["title"].casefold() for x in report["commitments"]]
        assert len(titles) == 3
        assert report["timeline"] == []
        assert any("physics" in x for x in titles) and any("chemistry" in x for x in titles)
        assert any("sid" in x and "email" in x for x in titles)
        assert not any("satellite" in x for x in titles)
        observations = [x for reading in report["readings"] for x in reading["observations"]]
        assert any(
            x["kind"] in {"idea", "interest", "intention"} and "satellite" in x["statement"].lower()
            for x in observations
        )
        assert any("chemistry" in str(x.get("information_gap") or {}).lower() for x in observations)
        chemistry = next(x for x in report["commitments"] if "chemistry" in x["title"].lower())
        assert chemistry["due_at"] is None
        assert not chemistry["data"].get("due_date") and not chemistry["data"].get("due_date")
        assert all(x["status"] != "completed" for x in report["commitments"])
    else:
        assert len(report["events"]) == 12
        assert report["timeline"]
        assert not report["commitments"]
        assert not any(
            "resolved" in x["activity"].lower() or "tests passed" in x["activity"].lower() for x in report["timeline"]
        )
