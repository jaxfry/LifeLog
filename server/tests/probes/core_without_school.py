"""Fresh-process acceptance probe: the School package cannot be imported."""

import asyncio
import importlib.abc
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta


class MissingSchool(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname: str, path: object = None, target: object = None) -> None:
        if fullname.startswith((
            "app.models.school", "app.services.school", "app.api.school", "app.services.academic_",
        )):
            raise ModuleNotFoundError(f"School unavailable: {fullname}")
        return None


sys.meta_path.insert(0, MissingSchool())

from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects.sqlite.base import SQLiteTypeCompiler
from sqlmodel import SQLModel, select

from app.core.database import async_session_factory, engine
from app.core.dependencies import CaptureActor, get_capture_actor, get_current_user
from app.main import app
from app.models.auth import User
from app.models.ingest import Event, RawLog
from app.services import planning_inputs
from app.services.planning_inputs import PlanningInputs
from app.services.tools import execute_tool, tool_catalog


async def main() -> None:
    SQLiteTypeCompiler.visit_JSONB = SQLiteTypeCompiler.visit_JSON
    SQLiteTypeCompiler.visit_VECTOR = SQLiteTypeCompiler.visit_JSON
    assert "academic_work" not in SQLModel.metadata.tables
    assert "class_meetings" not in SQLModel.metadata.tables
    async with engine.begin() as connection:
        await connection.run_sync(SQLModel.metadata.create_all)
    async with async_session_factory() as session:
        owner = User(username="core-only", hashed_password="fixture-only")
        session.add(owner)
        await session.commit()
        from app.services.attention import get_attention_settings, set_attention_settings

        settings = await get_attention_settings(session, owner.id)
        assert settings.level == "interrupt_for_consequences"
        await set_attention_settings(session, owner.id, level="digest", digest_hour=17)
        await session.commit()
        settings = await get_attention_settings(session, owner.id)
        assert settings.level == "digest"
    async def current_user() -> User:
        return owner

    app.dependency_overrides[get_current_user] = current_user
    app.dependency_overrides[get_capture_actor] = lambda: CaptureActor(user=owner)
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        response = await client.post("/api/v1/input", json={
            "text": "Remember to renew passport due tomorrow", "timezone": "UTC",
        })
        assert response.status_code == 201, response.text
        assert response.json()["capture"]["status"] == "ready", response.text
        from tests.reader_fixtures import obligation, read_batch

        async with async_session_factory() as session:
            await read_batch(session, obligation("Remember to renew passport due tomorrow", "Renew passport",
                                                 "tomorrow", remind=True))
        task_id = (await client.get("/api/v1/workload")).json()["items"][0]["id"]
        async def work_context(session, user_id, start, end, area) -> PlanningInputs:
            assert user_id == owner.id
            return PlanningInputs(
                busy=[(now, now + timedelta(hours=2))],
                estimates={uuid.UUID(task_id): 45},
                revisions={"work": "1"},
            )

        planning_inputs.contributors = (work_context,)
        work = await client.get("/api/v1/workload")
        assert work.status_code == 200 and work.json()["items"][0]["id"] == task_id
        plan = await client.post("/api/v1/plan/generate", json={
            "start_at": now.isoformat(), "end_at": (now + timedelta(days=1)).isoformat(),
            "block_minutes": 15,
        })
        assert plan.status_code == 200 and plan.json(), plan.text
        assert all(datetime.fromisoformat(block["start_at"]) >= now + timedelta(hours=2) for block in plan.json())
        scheduled_minutes = sum(
            int(
                (
                    datetime.fromisoformat(block["end_at"])
                    - datetime.fromisoformat(block["start_at"])
                ).total_seconds()
                // 60
            )
            for block in plan.json()
        )
        assert scheduled_minutes == 45, plan.text
        planning_inputs.contributors = ()
        notices_before = (await client.get("/api/v1/notifications")).json()
        assert len(notices_before) == 1, notices_before
        assert notices_before[0]["commitment_id"] == task_id
        started = await client.post("/api/v1/focus/start", json={"commitment_id": task_id, "planned_minutes": 5})
        assert started.status_code == 201, started.text
        finished = await client.post(f"/api/v1/focus/{started.json()['id']}/finish", json={
            "status": "completed", "complete_commitment": True,
        })
        assert finished.status_code == 200, finished.text
        assert (await client.get("/api/v1/notifications")).json() == []
        assert (await client.get("/api/v1/school/today")).status_code == 404
        async with async_session_factory() as session:
            raw = RawLog(owner_user_id=owner.id, device_id="fixture", extension_id="fixture",
                         payload={}, payload_hash="core-only-fixture")
            session.add(raw)
            await session.flush()
            session.add(Event(owner_user_id=owner.id, source_log_id=raw.id, event_type="app_usage",
                              start_time=now, end_time=now + timedelta(hours=1), data={"app": "Editor"}))
            await session.commit()
            result = await execute_tool(session, user_id=owner.id, area_id=None, name="search_memories",
                                        arguments={"query": "passport"})
            assert "error" not in result and "passport" in json.dumps(result).lower()
        history = await client.get("/api/v1/history", params={
            "start_at": now.isoformat(), "end_at": (now + timedelta(days=2)).isoformat(),
        })
        assert history.status_code == 200 and len(history.json()["items"]) == 2, history.text
        total = await client.get("/api/v1/history/time", params={
            "start_at": now.isoformat(), "end_at": (now + timedelta(days=1)).isoformat(),
        })
        assert total.status_code == 200 and total.json()["total_seconds"] == 3600, total.text
        assert "school_today" not in tool_catalog()
        # The general reader/action bridge must also work with School absent,
        # not just the old deterministic quick-input path.
        from app.models.captures import Capture, ProcessingJob
        from app.services import note_reading
        from app.services.artifact_workflow import run_artifact_workflow_job

        async def grounded_reader(**kwargs):
            return json.dumps({"observations": [{
                "kind": "open_loop", "statement": "Research sources for a personal project.",
                "quote": "I need to find credible sources for my personal archive project.", "confidence": 0.99,
                "action": {"title": "Personal archive project", "intent": "obligation", "steps": [{
                    "phase": "prepare", "title": "Find credible sources", "quote": "find credible sources",
                }]},
            }]})

        note_reading.extraction_configured = lambda: True
        note_reading.call_llm = grounded_reader
        async with async_session_factory() as session:
            captured = Capture(
                user_id=owner.id, kind="note", status="ready", captured_at=now,
                timezone="UTC", text_content="I need to find credible sources for my personal archive project.",
            )
            session.add(captured)
            await session.commit()
            reading = await note_reading.read_note(session, captured)
            job = (await session.execute(select(ProcessingJob).where(
                ProcessingJob.target_id == reading.id, ProcessingJob.stage == "action_reconciliation",
            ))).scalars().one()
            await run_artifact_workflow_job(session, job)
            await session.commit()
            work = await execute_tool(session, user_id=owner.id, area_id=None, name="current_workload", arguments={})
            assert len(work["items"]) == 1, work
            assert "archive" in work["next_action"]["title"].lower()
            assert work["next_action"]["step"]["grounded"]
    await engine.dispose()
    print("PASS: School absent; capture, interpretation, commitments, planning, reminders, history, retrieval, Work")


asyncio.run(main())
