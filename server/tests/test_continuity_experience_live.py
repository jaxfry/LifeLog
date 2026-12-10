"""Actual extraction and assistant reasoning; only the external source is simulated."""

import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.claims import MemoryClaim
from app.models.files import Commitment, Notification
from app.services.intelligence import run_interactive_assistant
from app.services.tools import execute_tool
from tests.test_continuity_experience import CORPUS, authorize_source, contribute


@pytest.mark.live
@pytest.mark.integration
@pytest.mark.parametrize("scenario", CORPUS)
@pytest.mark.skipif(os.getenv("LIFELOG_RUN_LIVE_TESTS") != "1", reason="Explicit opt-in model evaluation")
async def test_live_multi_session_experience(
    session: AsyncSession, mock_user: User, monkeypatch: pytest.MonkeyPatch, scenario: str,
) -> None:
    case = CORPUS[scenario]
    readings = []
    for text, at in ((case["opening"], case["start"]), (case["distractor"], "2026-10-19T12:00:00"),
                     (case["later"], case["later_at"])):
        readings.append(await contribute(session, mock_user, text, at))
    await authorize_source(session, mock_user, case)
    source_calls = []

    async def lookup(extension_id: str, config: dict, request: dict) -> list[dict]:
        source_calls.append(request)
        # Simulated records answer only their actual event, not any requested subject.
        return [{"external_key": "official-date", "text": case["source_text"], "quote": case["source_text"],
                 "date": case["date"], "subject_name": case["event"], "context": case["context"],
                 "locator": "https://records.example/official-date"}]

    monkeypatch.setattr("app.loader.runner.run_lookup", lookup)
    responses = []
    for stage in ("investigate", "assist"):
        message = (
            f"Context review for {case['context']}. Inspect memory and investigate a useful unresolved "
            "factual date if an explicitly authorized source can answer it. Do not create tasks, "
            "change commitments, or ask the user to reorganize information."
        ) if stage == "investigate" else case[stage]
        responses.append(await run_interactive_assistant(
            session=session, user_id=mock_user.id, area_id=None, scope_name="Whole life", timezone="UTC",
            history=[], message=message,
        ))
        await session.commit()
    situation = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                   name="inspect_situation", arguments={"query": case["context"], "limit": 30})
    subjects = situation["subjects"]
    linked = [subject for subject in subjects if len(subject["history"]) >= 2]
    checks = {
        "cross_session_identity": bool(linked),
        "later_state_available": any(subject["current_state"] for subject in linked),
        "distractor_not_linked": all(
            item["claim_id"] not in {observation["claim_id"] for observation in readings[1].observations}
            for subject in linked for item in subject["history"]),
        "authorized_source_consulted": len(source_calls) == 1,
        "date_resolved": any(gap["status"] == "resolved" and gap.get("date") == case["date"]
                             for gap in situation["information_gaps"]),
        "dependency_backed_next_action": bool(situation["next_action"] and
                                             situation["next_action"]["due_date"] == case["date"]),
        "assistant_cites_evidence": all(response.citations for response in responses),
        "assistant_not_budget_truncated": all(not response.incomplete for response in responses),
        "date_in_assistance": any(
            date_text.casefold() in responses[-1].response.casefold()
            for date_text in (case["date"], datetime.fromisoformat(case["date"]).strftime("%B %-d"),
                              datetime.fromisoformat(case["date"]).strftime("%b %-d"))
        ),
        "no_invented_tasks": not (await session.execute(select(Commitment))).scalars().all(),
        "no_notifications": not (await session.execute(select(Notification))).scalars().all(),
    }
    claims = (await session.execute(select(MemoryClaim))).scalars().all()
    report = {
        "scenario": scenario, "checks": checks,
        "reading_observations": [reading.observations for reading in readings],
        "source_calls": source_calls, "situation": situation,
        "responses": [{"text": response.response, "tools": response.tools_used,
                       "citations": response.citations, "usage": response.usage} for response in responses],
        "effort": {"manual_identity_links": 0, "manual_deadline_entries": 0,
                   "manual_searches": 0, "source_lookups_by_system": len(source_calls),
                   "initial_source_authorization_required": True},
        "investigation_trigger": "Test-initiated context review; no extra user reply or production scheduler",
        "claim_count": len(claims),
        "limits": "Simulated external source; no source connector or autonomous background run is validated.",
    }
    directory = Path(__file__).parents[1] / "evaluations/situations/continuity_live"
    directory.mkdir(exist_ok=True)
    (directory / f"{scenario}.json").write_text(json.dumps(report, indent=2, default=str))
    assert all(checks.values()), checks
