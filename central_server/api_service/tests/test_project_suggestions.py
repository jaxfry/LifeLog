# central_server/api_service/tests/test_project_suggestions.py
import uuid
from datetime import date, datetime, timezone

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pgvector.sqlalchemy import Vector
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import CITEXT, JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from central_server.api_service.api_v1.endpoints.projects import router as projects_router
from central_server.api_service.auth import require_auth
from central_server.api_service.core.database import get_db
from central_server.api_service.core.models import (
    Project,
    ProjectSuggestion,
    SuggestionStatus,
    TimelineEntry,
)


@compiles(CITEXT, "sqlite")
def _compile_citext_sqlite(type_, compiler, **kw):
    return "TEXT"


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(type_, compiler, **kw):
    return "JSON"


@pytest_asyncio.fixture
async def api_test_env():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Project.__table__.create)
        await conn.run_sync(ProjectSuggestion.__table__.create)
        await conn.run_sync(TimelineEntry.__table__.create)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    app = FastAPI()
    app.include_router(projects_router, prefix="/api/v1/projects")

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[require_auth] = lambda: "test-user"

    yield app, session_factory

    await engine.dispose()


@pytest.mark.asyncio
async def test_accept_suggestion_creates_project_and_links_valid_entries(api_test_env):
    app, session_factory = api_test_env

    entry_1_id = uuid.uuid4()
    entry_2_id = uuid.uuid4()
    deleted_entry_id = uuid.uuid4()
    unlinked_entry_id = uuid.uuid4()
    suggestion_id = uuid.uuid4()

    async with session_factory() as session:
        session.add_all(
            [
                TimelineEntry(
                    id=entry_1_id,
                    start_time=datetime(2026, 1, 15, 9, 0, tzinfo=timezone.utc),
                    end_time=datetime(2026, 1, 15, 9, 30, tzinfo=timezone.utc),
                    title="Implement vector search",
                    summary="Added cosine distance filter",
                    project_id=None,
                    local_day=date(2026, 1, 15),
                ),
                TimelineEntry(
                    id=entry_2_id,
                    start_time=datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc),
                    end_time=datetime(2026, 1, 15, 10, 45, tzinfo=timezone.utc),
                    title="Write resolver tests",
                    summary="Added pytest coverage",
                    project_id=None,
                    local_day=date(2026, 1, 15),
                ),
                TimelineEntry(
                    id=unlinked_entry_id,
                    start_time=datetime(2026, 1, 15, 11, 0, tzinfo=timezone.utc),
                    end_time=datetime(2026, 1, 15, 11, 15, tzinfo=timezone.utc),
                    title="Check email",
                    summary="Routine inbox triage",
                    project_id=None,
                    local_day=date(2026, 1, 15),
                ),
                ProjectSuggestion(
                    id=suggestion_id,
                    suggested_name="LifeLog Backend",
                    embedding=None,
                    confidence_score=0.65,
                    status=SuggestionStatus.pending,
                    rationale={
                        "timeline_entry_ids": [
                            str(entry_1_id),
                            str(entry_2_id),
                            str(deleted_entry_id),  # stale/deleted entry UUID
                            "not-a-valid-uuid",     # malformed entry UUID
                        ]
                    },
                ),
            ]
        )
        await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/api/v1/projects/suggestions/{suggestion_id}/accept")

    assert resp.status_code == 201
    payload = resp.json()
    assert payload["name"] == "LifeLog Backend"
    assert payload["manual_creation"] is True
    created_project_id = uuid.UUID(payload["id"])

    async with session_factory() as session:
        suggestion = (
            await session.execute(select(ProjectSuggestion).where(ProjectSuggestion.id == suggestion_id))
        ).scalar_one()
        assert suggestion.status == SuggestionStatus.accepted

        entries = {
            e.id: e
            for e in (await session.execute(select(TimelineEntry))).scalars().all()
        }
        assert entries[entry_1_id].project_id == created_project_id
        assert entries[entry_2_id].project_id == created_project_id
        assert entries[unlinked_entry_id].project_id is None


@pytest.mark.asyncio
async def test_accept_suggestion_reuses_existing_project_without_500(api_test_env):
    app, session_factory = api_test_env

    existing_project_id = uuid.uuid4()
    entry_id = uuid.uuid4()
    suggestion_id = uuid.uuid4()

    async with session_factory() as session:
        session.add_all(
            [
                Project(
                    id=existing_project_id,
                    name="LifeLog Backend",
                    embedding=None,
                    manual_creation=True,
                ),
                TimelineEntry(
                    id=entry_id,
                    start_time=datetime(2026, 1, 16, 14, 0, tzinfo=timezone.utc),
                    end_time=datetime(2026, 1, 16, 14, 30, tzinfo=timezone.utc),
                    title="Fix suggestion endpoint",
                    summary="Handled existing project reuse",
                    project_id=None,
                    local_day=date(2026, 1, 16),
                ),
                ProjectSuggestion(
                    id=suggestion_id,
                    suggested_name="lifelog backend",  # case-insensitive match
                    embedding=None,
                    confidence_score=0.55,
                    status=SuggestionStatus.pending,
                    rationale={"timeline_entry_ids": [str(entry_id)]},
                ),
            ]
        )
        await session.commit()

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/api/v1/projects/suggestions/{suggestion_id}/accept")

    assert resp.status_code == 201
    payload = resp.json()
    assert uuid.UUID(payload["id"]) == existing_project_id

    async with session_factory() as session:
        projects = (await session.execute(select(Project))).scalars().all()
        assert len(projects) == 1

        entry = (
            await session.execute(select(TimelineEntry).where(TimelineEntry.id == entry_id))
        ).scalar_one()
        assert entry.project_id == existing_project_id

        suggestion = (
            await session.execute(select(ProjectSuggestion).where(ProjectSuggestion.id == suggestion_id))
        ).scalar_one()
        assert suggestion.status == SuggestionStatus.accepted
