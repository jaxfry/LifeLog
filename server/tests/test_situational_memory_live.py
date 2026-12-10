"""Opt-in model evaluation of the user's ramble, in the isolated test database."""

import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from app.models.auth import User
from app.models.captures import Capture
from app.models.claims import EntityMention
from app.models.files import Commitment
from app.services.note_reading import read_note
from app.services.tools import execute_tool


@pytest.mark.live
@pytest.mark.integration
@pytest.mark.skipif(os.getenv("LIFELOG_RUN_LIVE_TESTS") != "1", reason="Opt-in live model evaluation")
async def test_homework_ramble_with_live_reader(session: AsyncSession, mock_user: User) -> None:
    root = Path(__file__).parents[1] / "evaluations/situations"
    original = (root / "homework_ramble.txt").read_text()
    capture = Capture(user_id=mock_user.id, kind="note", status="ready", text_content=original,
                      captured_at=datetime(2026, 10, 24, 18), timezone="America/Vancouver")
    session.add(capture)
    await session.commit()
    reading = await read_note(session, capture)
    await session.commit()
    result = await execute_tool(session, user_id=mock_user.id, area_id=None,
                                name="inspect_situation", arguments={"query": "physics", "limit": 30})
    mentions = (await session.execute(select(EntityMention))).scalars().all()
    gaps = [item["information_gap"] for item in reading.observations if item.get("information_gap")]
    checks = {
        "all_observations_grounded": bool(reading.observations) and all(
            original[item["char_start"]:item["char_end"]] == item["quote"]
            for item in reading.observations
        ),
        "subjects_persisted": len(mentions) >= 5,
        "no_name_based_identity": all(mention.resolved_entity_id is None for mention in mentions),
        "external_information_gap": any(item["resolution_mode"] == "authorized_records" for item in gaps),
        "personal_decision_gap": any(item["resolution_mode"] == "user_decision" for item in gaps),
        "creative_medium_gap": any(
            item["resolution_mode"] == "user_decision"
            and any(term in item["question"].casefold() for term in ("medium", "art", "representation"))
            for item in gaps
        ),
        "anticipated_event_gap": any(item["resolution_mode"] == "await_event" for item in gaps),
        "physics_evidence_recalled": bool(result.get("observations")),
        "reader_did_not_create_tasks": not (await session.execute(select(Commitment))).scalars().all(),
        "classroom_lab_not_activated": not any(
            "physics lab" in item["statement"].casefold()
            and (item.get("action") or {}).get("intent") == "obligation"
            for item in reading.observations
        ),
        "anticipated_packet_not_activated": not any(
            "review packet" in item["statement"].casefold()
            and (item.get("action") or {}).get("intent") == "obligation"
            for item in reading.observations
        ),
        "distinct_worksheet_subjects": (
            any("equations" in mention.surface_text.casefold() for mention in mentions)
            and any("kinematics" in mention.surface_text.casefold() for mention in mentions)
        ),
    }
    directory = root / "live"
    directory.mkdir(exist_ok=True)
    (directory / "last_run.json").write_text(json.dumps({
        "checks": checks, "reader_version": reading.reader_version, "model": reading.model,
        "observations": reading.observations, "physics_situation": result,
        "scope": "One live reading; no action job, external research, or cross-time identity evaluation.",
    }, indent=2, default=str))
    assert all(checks.values()), checks
