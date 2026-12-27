# central_server/processing_service/tests/test_project_discovery.py
import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import polars as pl
import pytest
from sqlalchemy import JSON, String, create_engine, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles

from central_server.api_service.core import models as api_models
from central_server.processing_service import batch_processor, db_models
from central_server.processing_service.logic import llm_processing, prompts
from central_server.processing_service.logic.embeddings import EmbeddingService
from central_server.processing_service.logic.project_resolver import (
    ProjectResolver,
    compute_suggestion_confidence,
)
from central_server.processing_service.logic.settings import Settings
from central_server.processing_service.models import ProcessingEventData, TimelineEntry


# Allow SQLite compilation of PostgreSQL-specific column types during unit tests
from sqlalchemy.dialects.postgresql import CITEXT
from pgvector.sqlalchemy import Vector


@compiles(CITEXT, "sqlite")
def _compile_citext_sqlite(type_, compiler, **kw):
    return "TEXT"


@compiles(Vector, "sqlite")
def _compile_vector_sqlite(type_, compiler, **kw):
    return "BLOB"


def _make_unit_vector(dim: int = 384, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.normal(size=dim).astype(np.float32)
    return vec / np.linalg.norm(vec)


def _make_timeline_entry(
    start_hour: int = 9,
    duration_minutes: int = 30,
    activity: str = "Implementing API endpoints",
    project: str | None = "LifeLog Backend",
) -> TimelineEntry:
    start = datetime(2026, 1, 15, start_hour, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=duration_minutes)
    return TimelineEntry(
        start=start,
        end=end,
        activity=activity,
        project=project,
        notes="Worked on backend services.",
    )


def test_prompt_allows_controlled_project_proposals():
    prompt_text = prompts.TIMELINE_ENRICHMENT_SYSTEM_PROMPT
    assert "Do not propose new project names" not in prompt_text
    assert "{project_list}" in prompt_text
    assert "{day_iso}" in prompt_text
    assert "{schema_description}" in prompt_text
    assert "{events_table_md}" in prompt_text
    assert "null" in prompt_text
    assert "propose a concise" in prompt_text.lower()


def test_llm_cache_key_invalidates_when_prompt_changes(tmp_path, monkeypatch):
    settings = MagicMock()
    settings.ENABLE_LLM_CACHE = True
    settings.CACHE_DIR = tmp_path
    settings.CACHE_TTL_HOURS = 24
    cache = llm_processing.LLMResponseCache(settings)

    df = pl.DataFrame(
        {
            "time_display": ["09:00:00"],
            "duration_s": [120],
            "app": ["VS Code"],
            "title": ["project_resolver.py"],
            "url": [""],
        }
    )
    empty_df = pl.DataFrame()
    day = date(2026, 1, 15)

    key_before = cache._generate_cache_key(df, day, ["LifeLog"])
    empty_key_before = cache._generate_cache_key(empty_df, day, ["LifeLog"])

    monkeypatch.setattr(
        prompts,
        "TIMELINE_ENRICHMENT_SYSTEM_PROMPT",
        prompts.TIMELINE_ENRICHMENT_SYSTEM_PROMPT + "\n# v2",
    )

    key_after = cache._generate_cache_key(df, day, ["LifeLog"])
    empty_key_after = cache._generate_cache_key(empty_df, day, ["LifeLog"])

    assert key_before != key_after
    assert empty_key_before != empty_key_after


def test_settings_default_embedding_size_is_384():
    assert Settings.PROJECT_EMBEDDING_SIZE == 384
    assert Settings.PROJECT_SIMILARITY_THRESHOLD == 0.85


def test_embedding_service_preserves_384_dimensions_and_fails_closed():
    with patch.object(EmbeddingService, "_initialize_model", return_value=None):
        service = EmbeddingService()
        service.target_dimensions = 384

        # Fails closed when model is not loaded (does NOT return MD5 fallback)
        service.model = None
        assert service.generate_project_embedding("LifeLog Backend") is None

        # Preserves native 384-d vector without slicing
        native_vec = _make_unit_vector(384, seed=42)
        mock_model = MagicMock()
        mock_model.encode.return_value = native_vec
        service.model = mock_model

        result = service.generate_project_embedding("LifeLog Backend")
        assert result is not None
        assert len(result) == 384
        assert np.allclose(result, native_vec.tolist(), atol=1e-6)

        # Rejects mismatched dimensions instead of silently slicing
        with pytest.raises(ValueError, match="dimension mismatch"):
            service._resize_embedding(np.ones(128, dtype=np.float32))

        # Fails closed when model.encode raises an exception
        mock_model.encode.side_effect = RuntimeError("model error")
        assert service.generate_project_embedding("LifeLog Backend") is None


def test_orm_models_and_schema_use_vector_384():
    assert db_models.Project.__table__.c.embedding.type.dim == 384
    assert db_models.ProjectSuggestion.__table__.c.embedding.type.dim == 384
    assert api_models.Project.__table__.c.embedding.type.dim == 384
    assert api_models.ProjectSuggestion.__table__.c.embedding.type.dim == 384

    repo_root = Path(__file__).resolve().parents[3]
    schema_sql = (repo_root / "postgres/init/02_schema.sql").read_text()
    assert "VECTOR(128)" not in schema_sql
    assert schema_sql.count("VECTOR(384)") == 2

    migration_sql = (
        repo_root / "postgres/migrations/001_upgrade_project_embeddings_to_384.sql"
    ).read_text()
    assert "ALTER TABLE projects" in migration_sql
    assert "ALTER TABLE project_suggestions" in migration_sql
    assert "VECTOR(384)" in migration_sql
    assert "project_embedding_idx" in migration_sql
    assert "project_suggestions_embedding_idx" in migration_sql
    assert "WHERE (status = 'pending')" in migration_sql


@pytest.mark.asyncio
async def test_project_resolver_sql_includes_cosine_distance_where_filter():
    captured_stmts = []

    class FakeResult:
        def scalar_one_or_none(self):
            return None

    fake_session = AsyncMock(spec=AsyncSession)

    async def capture_execute(stmt):
        captured_stmts.append(stmt)
        return FakeResult()

    fake_session.execute.side_effect = capture_execute

    with patch("central_server.processing_service.logic.project_resolver.get_embedding_service") as mock_get_emb:
        mock_emb = MagicMock()
        mock_emb.model = MagicMock()
        mock_get_emb.return_value = mock_emb

        resolver = ProjectResolver(fake_session)
        assert resolver.suggestion_similarity_threshold == Settings.PROJECT_SIMILARITY_THRESHOLD

        embedding = _make_unit_vector(384, seed=7).tolist()
        await resolver._find_similar_pending_suggestion(embedding)

    assert len(captured_stmts) == 1
    compiled = str(
        captured_stmts[0].compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": False},
        )
    )
    assert "WHERE" in compiled
    # pgvector cosine_distance compiles to the <=> operator in PostgreSQL
    assert "<=>" in compiled
    assert "<=" in compiled


@pytest.mark.asyncio
async def test_project_resolver_creates_merges_aliases_and_rejects():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        # Create only the tables needed for ProjectResolver (without PG Computed columns)
        await conn.run_sync(db_models.Project.__table__.create)
        await conn.run_sync(db_models.ProjectAlias.__table__.create)
        await conn.run_sync(db_models.ProjectSuggestion.__table__.create)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    vec_backend = _make_unit_vector(384, seed=10).tolist()
    # Build a vector with cosine similarity ~0.95 to vec_backend
    noise = _make_unit_vector(384, seed=11)
    vec_api_arr = 0.96 * np.array(vec_backend, dtype=np.float32) + 0.28 * noise
    vec_api = (vec_api_arr / np.linalg.norm(vec_api_arr)).tolist()

    mock_emb_service = MagicMock()
    mock_emb_service.model = MagicMock()
    mock_emb_service.target_dimensions = 384

    def fake_generate(name, description=None):
        if "API" in name:
            return vec_api
        return vec_backend

    mock_emb_service.generate_project_embedding.side_effect = fake_generate
    mock_emb_service.compute_similarity.side_effect = lambda a, b: float(
        np.dot(np.array(a), np.array(b)) / (np.linalg.norm(a) * np.linalg.norm(b))
    )

    async with session_factory() as session:
        # Seed an approved project + alias and a rejected suggestion
        approved_project = db_models.Project(
            id=uuid.uuid4(),
            name="Core Platform",
            manual_creation=True,
        )
        session.add(approved_project)
        await session.flush()

        alias = db_models.ProjectAlias(alias="core-plat", project_id=approved_project.id)
        rejected = db_models.ProjectSuggestion(
            id=uuid.uuid4(),
            suggested_name="Random Browsing",
            embedding=None,
            confidence_score=0.3,
            rationale={},
            status=db_models.SuggestionStatus.REJECTED,
        )
        session.add_all([alias, rejected])
        await session.commit()

        with patch(
            "central_server.processing_service.logic.project_resolver.get_embedding_service",
            return_value=mock_emb_service,
        ):
            resolver = ProjectResolver(session)

            # 1. Alias resolves directly to approved project without creating a suggestion
            resolved_id = await resolver.handle_new_project_name(
                "Core-Plat",
                [_make_timeline_entry(project="Core-Plat")],
                timeline_entry_ids=[uuid.uuid4()],
            )
            assert resolved_id == approved_project.id

            # 2. Previously rejected suggestion name is skipped
            rejected_result = await resolver.handle_new_project_name(
                "random browsing",
                [_make_timeline_entry(project="random browsing")],
                timeline_entry_ids=[uuid.uuid4()],
            )
            assert rejected_result is None

            # Verify no pending suggestions were created for alias or rejected name
            pending_rows = (
                await session.execute(
                    select(db_models.ProjectSuggestion).where(
                        db_models.ProjectSuggestion.status == db_models.SuggestionStatus.PENDING
                    )
                )
            ).scalars().all()
            assert len(pending_rows) == 0

            # 3. Create new pending suggestion for unmatched project work
            entry_id_1 = uuid.uuid4()
            entry_1 = _make_timeline_entry(start_hour=9, duration_minutes=30, project="LifeLog Backend")
            # SQLite doesn't implement pgvector <=>, so simulate _find_similar_pending_suggestion
            with patch.object(resolver, "_find_similar_pending_suggestion", new=AsyncMock(return_value=None)):
                res = await resolver.handle_new_project_name(
                    "LifeLog Backend",
                    [entry_1],
                    timeline_entry_ids=[entry_id_1],
                )
            assert res is None

            pending_rows = (
                await session.execute(
                    select(db_models.ProjectSuggestion).where(
                        db_models.ProjectSuggestion.status == db_models.SuggestionStatus.PENDING
                    )
                )
            ).scalars().all()
            assert len(pending_rows) == 1
            created = pending_rows[0]
            assert created.suggested_name == "LifeLog Backend"
            assert created.rationale["timeline_entry_ids"] == [str(entry_id_1)]
            expected_conf_1 = compute_suggestion_confidence(1, 1800.0)
            assert created.confidence_score == expected_conf_1
            assert created.confidence_score != 0.95

            # 4. Merge semantically similar proposal ("LifeLog API") into existing pending suggestion
            entry_id_2 = uuid.uuid4()
            entry_2 = _make_timeline_entry(start_hour=10, duration_minutes=45, project="LifeLog API")
            with patch.object(resolver, "_find_similar_pending_suggestion", new=AsyncMock(return_value=created)):
                res2 = await resolver.handle_new_project_name(
                    "LifeLog API",
                    [entry_2],
                    timeline_entry_ids=[entry_id_2],
                )
            assert res2 is None

            pending_rows = (
                await session.execute(
                    select(db_models.ProjectSuggestion).where(
                        db_models.ProjectSuggestion.status == db_models.SuggestionStatus.PENDING
                    )
                )
            ).scalars().all()
            assert len(pending_rows) == 1
            merged = pending_rows[0]
            assert merged.rationale["timeline_entry_ids"] == [str(entry_id_1), str(entry_id_2)]
            assert len(merged.rationale["source_timeline_entries"]) == 2
            expected_conf_2 = compute_suggestion_confidence(2, (30 + 45) * 60.0)
            assert merged.confidence_score == expected_conf_2
            assert merged.confidence_score > expected_conf_1

    await engine.dispose()


@pytest.mark.asyncio
async def test_batch_processor_assigns_entry_uuid_before_project_resolver():
    target_day = date(2026, 1, 15)
    entry = _make_timeline_entry(start_hour=14, duration_minutes=30, project="LifeLog Backend")
    event = ProcessingEventData(
        event_id=str(uuid.uuid4()),
        start_time=entry.start,
        end_time=entry.end,
        duration_s=1800.0,
        app="VS Code",
        title="project_resolver.py",
        url=None,
        event_type="digital_activity",
    )

    added_objects = []
    recorded_resolver_ids = []

    fake_session = AsyncMock(spec=AsyncSession)
    fake_session.add.side_effect = lambda obj: added_objects.append(obj)

    # First execute: select(ProjectOrm.name) -> []
    # Second execute: delete TimelineEntryOrm -> None
    # Third execute: select(EventOrm) -> []
    project_names_res = MagicMock()
    project_names_res.all.return_value = []
    events_res = MagicMock()
    events_res.scalars.return_value.all.return_value = []
    fake_session.execute.side_effect = [project_names_res, MagicMock(), events_res]

    @asynccontextmanager
    async def fake_db_ctx():
        yield fake_session

    mock_timeline_processor = MagicMock()
    mock_timeline_processor.process_events_batch = AsyncMock(return_value=[entry])

    mock_resolver = MagicMock()

    async def capture_resolver_call(name, timeline_entries, timeline_entry_ids=None):
        recorded_resolver_ids.extend(timeline_entry_ids or [])
        return None

    mock_resolver.handle_new_project_name = AsyncMock(side_effect=capture_resolver_call)

    with (
        patch.object(batch_processor, "check_db_connection_async", new=AsyncMock(return_value=True)),
        patch.object(batch_processor, "get_db_session_async", side_effect=fake_db_ctx),
        patch.object(batch_processor, "get_events_for_day", new=AsyncMock(return_value=[event])),
        patch.object(batch_processor, "TimelineProcessorService", return_value=mock_timeline_processor),
        patch.object(batch_processor, "ProjectResolver", return_value=mock_resolver),
    ):
        await batch_processor.run_batch_processing(
            target_day=target_day,
            process_at_utc=datetime(2026, 1, 16, 4, 0, tzinfo=timezone.utc),
        )

    assert len(recorded_resolver_ids) == 1
    assert len(added_objects) == 1
    created_timeline_entry = added_objects[0]
    assert isinstance(created_timeline_entry, db_models.TimelineEntryOrm)
    assert created_timeline_entry.id == recorded_resolver_ids[0]
