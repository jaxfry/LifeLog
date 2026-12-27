"""Tests for the unified FastAPI backend, SQLAlchemy 2.0 schema parity, ingestion, and scheduler."""

import asyncio
from datetime import date, datetime, timezone
from pathlib import Path
import re
from unittest.mock import AsyncMock, MagicMock
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pgvector.sqlalchemy import Vector
import pytest

from central_server.api_service.api_v1.endpoints.ingest import (
    compute_event_payload_hash,
    store_raw_events_async,
)
from central_server.api_service.core.processing import BatchProcessingManager
from central_server.api_service.main import _configure_frontend_spa
from central_server.api_service import schemas
from central_server.db.models import (
    Base,
    DigitalActivityData,
    Event,
    EventKind,
    EventState,
    LocationData,
    Meta,
    PhotoData,
    Project,
    ProjectAlias,
    ProjectSuggestion,
    SuggestionStatus,
    TimelineEntry,
    TimelineSourceEvent,
    User,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_SQL_PATH = REPO_ROOT / "postgres" / "init" / "02_schema.sql"


def test_orm_tables_match_postgres_schema_sql():
    """Verify every table in postgres/init/02_schema.sql is modeled in the unified Base.metadata."""
    sql_text = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
    sql_tables = set(re.findall(r"CREATE TABLE\s+([a-z_]+)\s*\(", sql_text))
    orm_tables = set(Base.metadata.tables.keys())
    assert sql_tables == orm_tables


def test_orm_pgvector_and_generated_columns_match_schema():
    """Verify Vector(128)/Vector(512), generated local_day columns, enums, and metadata mapping."""
    # Vector(128) for projects and project_suggestions
    proj_emb = Project.__table__.c.embedding.type
    sugg_emb = ProjectSuggestion.__table__.c.embedding.type
    photo_emb = PhotoData.__table__.c.embedding.type
    assert isinstance(proj_emb, Vector) and proj_emb.dim == 128
    assert isinstance(sugg_emb, Vector) and sugg_emb.dim == 128
    assert isinstance(photo_emb, Vector) and photo_emb.dim == 512

    # Generated local_day columns must be marked Computed(persisted=True)
    assert Event.__table__.c.local_day.computed is not None
    assert Event.__table__.c.local_day.computed.persisted is True
    assert TimelineEntry.__table__.c.local_day.computed is not None
    assert TimelineEntry.__table__.c.local_day.computed.persisted is True

    # PhotoData maps attribute photo_metadata -> SQL column "metadata"
    assert "metadata" in PhotoData.__table__.c
    assert "photo_metadata" not in PhotoData.__table__.c

    # Enum names and values match 02_schema.sql
    event_type_col = Event.__table__.c.event_type.type
    assert event_type_col.name == "eventkind"
    assert set(event_type_col.enums) == {
        "digital_activity",
        "health_metric",
        "location_visit",
        "media_note",
        "photo",
    }

    status_col = ProjectSuggestion.__table__.c.status.type
    assert status_col.name == "suggestion_status"
    assert set(status_col.enums) == {"pending", "accepted", "rejected"}
    assert SuggestionStatus.pending is SuggestionStatus.PENDING


def test_store_raw_events_deduplicates_within_batch_and_db():
    """Verify direct ingestion deduplicates events within a payload and against existing DB hashes."""
    ts = datetime(2026, 5, 1, 15, 0, 0, tzinfo=timezone.utc)
    ev1 = schemas.LogEvent(
        timestamp=ts,
        type="desktop_activity.window",
        data={"app": "VSCode", "title": "main.py", "duration_seconds": 60},
    )
    ev1_dup = schemas.LogEvent(
        timestamp=ts,
        type="desktop_activity.window",
        data={"app": "VSCode", "title": "main.py", "duration_seconds": 60},
    )
    ev2 = schemas.LogEvent(
        timestamp=ts,
        type="browser_activity.web",
        data={"app": "Chrome", "title": "Docs", "url": "https://example.com", "duration_seconds": 30},
    )

    payload = schemas.LogPayload(
        source_id="test-laptop",
        sent_at_timestamp_utc=ts,
        events=[ev1, ev1_dup, ev2],
    )

    # Pretend ev2 is already stored in PostgreSQL
    existing_hash = compute_event_payload_hash(ev2)
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [existing_hash]

    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_result
    mock_db.add = MagicMock()

    stored = asyncio.run(store_raw_events_async(mock_db, payload))

    assert len(stored) == 1
    assert stored[0].source == "test-laptop"
    assert stored[0].event_type == EventKind.DIGITAL_ACTIVITY
    assert stored[0].digital_activity is not None
    assert stored[0].digital_activity.app == "VSCode"
    assert stored[0].digital_activity.hostname == "test-laptop"
    mock_db.flush.assert_awaited_once()


def test_batch_processing_manager_overlap_protection_and_scheduler():
    """Verify concurrent triggers for the same local_day are rejected while active."""
    async def _run():
        started_event = asyncio.Event()
        release_event = asyncio.Event()
        call_count = 0

        async def slow_runner(target_day: date, process_at_utc=None):
            nonlocal call_count
            call_count += 1
            started_event.set()
            await release_event.wait()

        manager = BatchProcessingManager(batch_runner=slow_runner)
        manager.start_scheduler()
        assert manager.is_scheduler_running is True

        target = date(2026, 5, 1)
        status1, day1, _ = manager.trigger_background_processing(target)
        assert status1 == "started"
        assert day1 == target

        await started_event.wait()

        # Second trigger for the same day must be prevented
        status2, day2, _ = manager.trigger_background_processing(target)
        assert status2 == "already_running"
        assert day2 == target

        release_event.set()
        await asyncio.gather(*list(manager._active_tasks))
        assert call_count == 1
        assert target not in manager.running_days

        manager.shutdown_scheduler()
        assert manager.is_scheduler_running is False

    asyncio.run(_run())


def test_spa_fallback_serving_and_api_404(tmp_path: Path):
    """Verify React SPA fallback serves index.html for client routes and 404 for unknown /api paths."""
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html><body>LifeLog SPA</body></html>", encoding="utf-8")
    (tmp_path / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")
    (tmp_path / "vite.svg").write_text("<svg></svg>", encoding="utf-8")

    test_app = FastAPI()
    _configure_frontend_spa(test_app, tmp_path)
    client = TestClient(test_app)

    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "LifeLog SPA" in root_resp.text

    spa_route_resp = client.get("/timeline/2026-05-01")
    assert spa_route_resp.status_code == 200
    assert "LifeLog SPA" in spa_route_resp.text

    static_resp = client.get("/vite.svg")
    assert static_resp.status_code == 200
    assert "<svg>" in static_resp.text

    api_404_resp = client.get("/api/v1/nonexistent")
    assert api_404_resp.status_code == 404


def test_no_rabbitmq_or_docker_socket_in_compose():
    """Verify docker-compose.yml defines only 2 services without RabbitMQ or Docker socket mounts."""
    compose_text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "lifelog_postgres" in compose_text
    assert "lifelog_app" in compose_text
    assert "rabbitmq" not in compose_text.lower()
    assert "ofelia" not in compose_text.lower()
    assert "docker.sock" not in compose_text
    assert "8000:8000" in compose_text
    assert "5432:5432" not in "\n".join(
        line for line in compose_text.splitlines() if not line.lstrip().startswith("#")
    )
