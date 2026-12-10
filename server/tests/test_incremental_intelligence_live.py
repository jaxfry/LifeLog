"""Opt-in synthetic live probe; reports quality separately from structural checks."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.core.config import settings
from app.models.accounting import AIUsage
from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import MemoryClaim
from app.models.files import Commitment
from app.models.intelligence import DerivationRun
from app.services.incremental import record_evidence_change
from app.services.model_router import ModelRole, model_router
from tests.test_incremental_intelligence import event, process_pending

pytestmark = [pytest.mark.live, pytest.mark.integration,
              pytest.mark.skipif(os.environ.get("LIFELOG_RUN_LIVE_TESTS") != "1", reason="Live model probe is opt-in")]


async def test_live_incremental_multisource(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.environ.get("LIFELOG_LIVE_PROVIDER") == "hackclub":
        monkeypatch.setattr(settings, "OPENROUTER_API_KEY", None)
        monkeypatch.setattr(settings, "OPENCODE_ZEN_API_KEY", None)
        monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    if not model_router.deployments_for(ModelRole.EXTRACTION):
        pytest.skip("No extraction model configured")
    monkeypatch.setattr(settings, "INCREMENTAL_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(settings, "INTELLIGENCE_QUIET_SECONDS", 0)
    monkeypatch.setattr("app.services.retrieval.embedding_with_fallback",
                        AsyncMock(side_effect=RuntimeError("Probe isolates interpretation costs from embedding costs")))
    now = datetime.now(UTC).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    for index in range(10):
        await event(session, mock_user, now + timedelta(seconds=index * 10), "app_usage",
                    {"source": "activitywatch", "app": "Code", "title": "Atlas parser"}, duration=10)
    capture = Capture(user_id=mock_user.id, kind="note", status="ready", captured_at=now + timedelta(minutes=3),
        text_content=("My personal Atlas parser still needs work; the test is failing. "
                      "I need to finish the Atlas parser. Separately, I need to send an email to Sam. "
                      "My Atlas geography worksheet is a different school assignment, not this software project. "
                      "I saw an advertisement for a festival on Saturday; I have not decided whether to attend."))
    session.add(capture)
    await session.flush()
    await record_evidence_change(session, owner=mock_user.id, kind="capture", identifier=capture.id,
                                 occurred_at=capture.captured_at)
    await event(session, mock_user, now + timedelta(minutes=4), "accessibility",
                {"text": "Atlas parser: test_parser FAILED", "app": "Terminal"})
    await event(session, mock_user, now + timedelta(minutes=5), "photo_ocr",
                {"text": "Festival Saturday, 7 PM. Everyone welcome."})
    processing_error = None
    try:
        jobs = await process_pending(session)
    except Exception as exc:
        processing_error = type(exc).__name__
        jobs = []
        await session.commit()
    usages = (await session.execute(select(AIUsage))).scalars().all()
    claims = (await session.execute(select(MemoryClaim))).scalars().all()
    commitments = (await session.execute(select(Commitment))).scalars().all()
    runs = (await session.execute(select(DerivationRun))).scalars().all()
    report = {
        "simulated_model": False, "synthetic_sources": True,
        "processing_error": processing_error,
        "providers": sorted({row.provider for row in usages}), "models": sorted({row.model for row in usages}),
        "usage": [row.model_dump(mode="json") for row in usages],
        "requests": len(usages), "input_tokens": sum(row.input_tokens for row in usages),
        "output_tokens": sum(row.output_tokens for row in usages),
        "estimated_usd": sum(row.cost for row in usages),
        "estimated_cad": sum(row.cost for row in usages) * settings.AI_USD_TO_CAD,
        "usd_to_cad": settings.AI_USD_TO_CAD,
        "unknown_cost_requests": sum(not row.data.get("cost_known") for row in usages),
        "commitments": [row.model_dump(mode="json") for row in commitments],
        "claims": [row.model_dump(mode="json") for row in claims],
        "runs": [run.model_dump(mode="json") for run in runs],
        "quality_findings": {
            "parser_obligation_found": any("parser" in row.title.casefold() for row in commitments),
            "email_obligation_found": any("email" in row.title.casefold() for row in commitments),
            "invented_festival_obligation": any("festival" in row.title.casefold() for row in commitments),
        },
    }
    directory = Path(os.environ.get("LIFELOG_REPLAY_TRACE_DIR", "/tmp/lifelog-incremental-live"))
    directory.mkdir(parents=True, exist_ok=True)
    name = "live-hackclub.json" if os.environ.get("LIFELOG_LIVE_PROVIDER") == "hackclub" else "live.json"
    (directory / name).write_text(json.dumps(report, indent=2))
    assert processing_error is None
    assert all(job.status == "completed" for job in jobs)
    assert usages and claims
    assert not report["quality_findings"]["invented_festival_obligation"]
    assert report["quality_findings"]["parser_obligation_found"], "Live reader missed the explicit parser obligation"
    assert report["quality_findings"]["email_obligation_found"], "Live reader missed the unrelated email obligation"
