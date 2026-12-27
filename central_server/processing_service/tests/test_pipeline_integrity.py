# central_server/processing_service/tests/test_pipeline_integrity.py
import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import polars as pl
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from central_server.api_service.api_v1.endpoints import timeline as api_timeline
from central_server.processing_service import batch_processor, db_models, db_session, worker
from central_server.processing_service.logic.llm_processing import LLMEnrichmentError, LLMProcessor
from central_server.processing_service.logic.settings import compute_local_day, resolve_local_timezone
from central_server.processing_service.logic.timeline import DEFAULT_IDLE_ACTIVITY, TimelineProcessorService
from central_server.processing_service.models import InputLogEvent, InputLogPayload, ProcessingEventData, TimelineEntry


def _make_settings(tmp_path: Path, local_tz: str = "America/Vancouver") -> SimpleNamespace:
    return SimpleNamespace(
        GEMINI_API_KEY="test-key",
        ENABLE_LLM_CACHE=False,
        CACHE_DIR=tmp_path / "cache",
        CACHE_TTL_HOURS=24,
        LOCAL_TZ=local_tz,
        ENRICHMENT_MODEL_NAME="gemini-2.5-flash",
        ENRICHMENT_PROMPT_TRUNCATE_LIMIT=50,
        ENRICHMENT_MIN_DURATION_S=0,
        AFK_APP_NAME="afk",
        DAILY_PROCESSING_TIME="03:00",
        MIN_EVENTS_FOR_LLM_PROCESSING=2,
        MIN_GAP_FILL_DURATION_S=900,
    )


def _sample_events_df() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "time_display": ["19:30:00"],
            "duration_s": [1800],
            "app": ["VSCode"],
            "title": ["Fixing pipeline"],
            "url": [""],
        }
    )


def _create_sqlite_tables(engine):
    """Create the subset of tables needed for worker/batch_processor tests on SQLite."""
    with engine.begin() as conn:
        db_models.Event.__table__.create(conn, checkfirst=True)
        db_models.DigitalActivityData.__table__.create(conn, checkfirst=True)
        conn.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS projects ("
            "id CHAR(32) PRIMARY KEY, name TEXT UNIQUE NOT NULL, embedding BLOB, manual_creation BOOLEAN NOT NULL DEFAULT 0)"
        )
        db_models.TimelineEntryOrm.__table__.create(conn, checkfirst=True)
        db_models.timeline_source_events_table.create(conn, checkfirst=True)


# ---------------------------------------------------------------------------
# 1. Timezone conversion, prompt formatting, and evening UTC rollover
# ---------------------------------------------------------------------------


def test_resolve_local_timezone_and_compute_local_day():
    assert resolve_local_timezone("America/Vancouver").key == "America/Vancouver"
    assert resolve_local_timezone("Not/A_Zone").key == "UTC"
    assert resolve_local_timezone("").key == "UTC"
    assert resolve_local_timezone(None).key == "UTC"

    # 2026-05-02T02:30:00Z is 2026-05-01 19:30 PDT in Vancouver, 2026-05-02 11:30 JST in Tokyo
    utc_dt = datetime(2026, 5, 2, 2, 30, 0, tzinfo=timezone.utc)
    assert compute_local_day(utc_dt, "America/Vancouver") == date(2026, 5, 1)
    assert compute_local_day(utc_dt, "Asia/Tokyo") == date(2026, 5, 2)
    assert compute_local_day(utc_dt, "Invalid/TZ") == date(2026, 5, 2)


def test_api_timeline_compute_local_day_uses_local_tz(monkeypatch):
    utc_dt = datetime(2026, 5, 2, 2, 30, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(api_timeline.settings, "LOCAL_TZ", "America/Vancouver")
    assert api_timeline._compute_local_day(utc_dt) == date(2026, 5, 1)

    monkeypatch.setattr(api_timeline.settings, "LOCAL_TZ", "Asia/Tokyo")
    assert api_timeline._compute_local_day(utc_dt) == date(2026, 5, 2)

    monkeypatch.setattr(api_timeline.settings, "LOCAL_TZ", "Invalid/Zone")
    assert api_timeline._compute_local_day(utc_dt) == date(2026, 5, 2)


def test_db_models_local_day_is_regular_indexed_not_null_column():
    for model_cls in (db_models.Event, db_models.TimelineEntryOrm):
        col = model_cls.__table__.c.local_day
        assert col.computed is None
        assert col.nullable is False
        assert col.index is True


def test_llm_prompt_includes_local_timezone_and_tz_aware_instructions(tmp_path):
    settings = _make_settings(tmp_path, local_tz="America/Vancouver")
    processor = LLMProcessor(settings)
    prompt = processor._build_prompt(_sample_events_df(), date(2026, 5, 1), ["LifeLog"])
    assert "America/Vancouver" in prompt
    assert "2026-05-01" in prompt
    assert "timezone-aware ISO 8601" in prompt


@pytest.mark.parametrize(
    "start_str,end_str",
    [
        # Explicit local offset
        ("2026-05-01T19:30:00-07:00", "2026-05-01T20:00:00-07:00"),
        # Explicit UTC
        ("2026-05-02T02:30:00Z", "2026-05-02T03:00:00Z"),
        # Naive local ISO datetime
        ("2026-05-01T19:30:00", "2026-05-01T20:00:00"),
        # Partial time-only local string
        ("19:30:00", "20:00:00"),
    ],
)
def test_llm_processor_evening_utc_rollover_no_24h_shift(tmp_path, start_str, end_str):
    settings = _make_settings(tmp_path, local_tz="America/Vancouver")
    processor = LLMProcessor(settings)
    processor._client_initialized = True
    mock_client = MagicMock()
    mock_response = SimpleNamespace(
        prompt_feedback=None,
        text=json.dumps(
            [
                {
                    "start": start_str,
                    "end": end_str,
                    "activity": "Evening coding",
                    "project": None,
                    "notes": "Worked on pipeline.",
                }
            ]
        ),
    )
    mock_client.models.generate_content.return_value = mock_response
    processor.client = mock_client

    entries = asyncio.run(
        processor.process_chunk_with_llm(_sample_events_df(), date(2026, 5, 1), [])
    )

    assert len(entries) == 1
    assert entries[0].start == datetime(2026, 5, 2, 2, 30, 0, tzinfo=timezone.utc)
    assert entries[0].end == datetime(2026, 5, 2, 3, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 2. Explicit LLMEnrichmentError handling and AFK/filtered idle fallback
# ---------------------------------------------------------------------------


def test_llm_processor_raises_on_all_error_conditions(tmp_path):
    settings = _make_settings(tmp_path)
    df = _sample_events_df()
    local_day = date(2026, 5, 1)

    # Missing client
    p_missing = LLMProcessor(settings)
    p_missing._client_initialized = True
    p_missing.client = None
    with pytest.raises(LLMEnrichmentError, match="not available"):
        asyncio.run(p_missing.process_chunk_with_llm(df, local_day, []))

    # Blocked prompt
    p_blocked = LLMProcessor(settings)
    p_blocked._client_initialized = True
    p_blocked.client = MagicMock()
    p_blocked.client.models.generate_content.return_value = SimpleNamespace(
        prompt_feedback=SimpleNamespace(block_reason="SAFETY"),
        text="",
    )
    with pytest.raises(LLMEnrichmentError, match="blocked"):
        asyncio.run(p_blocked.process_chunk_with_llm(df, local_day, []))

    # Empty response text
    p_empty = LLMProcessor(settings)
    p_empty._client_initialized = True
    p_empty.client = MagicMock()
    p_empty.client.models.generate_content.return_value = SimpleNamespace(
        prompt_feedback=None,
        text="   ",
    )
    with pytest.raises(LLMEnrichmentError, match="Empty response"):
        asyncio.run(p_empty.process_chunk_with_llm(df, local_day, []))

    # Malformed JSON
    p_bad_json = LLMProcessor(settings)
    p_bad_json._client_initialized = True
    p_bad_json.client = MagicMock()
    p_bad_json.client.models.generate_content.return_value = SimpleNamespace(
        prompt_feedback=None,
        text="{not valid json",
    )
    with pytest.raises(LLMEnrichmentError, match="parse"):
        asyncio.run(p_bad_json.process_chunk_with_llm(df, local_day, []))

    # API exception
    p_api_err = LLMProcessor(settings)
    p_api_err._client_initialized = True
    p_api_err.client = MagicMock()
    p_api_err.client.models.generate_content.side_effect = RuntimeError("503 Unavailable")
    with pytest.raises(LLMEnrichmentError, match="503 Unavailable"):
        asyncio.run(p_api_err.process_chunk_with_llm(df, local_day, []))


def test_timeline_processor_propagates_llm_error_but_handles_afk_only_as_idle(tmp_path):
    settings = _make_settings(tmp_path, local_tz="America/Vancouver")
    settings.MIN_EVENTS_FOR_LLM_PROCESSING = 2
    settings.ENRICHMENT_MIN_DURATION_S = 10
    service = TimelineProcessorService(settings)

    base = datetime(2026, 5, 1, 16, 0, 0, tzinfo=timezone.utc)

    # 1. All-AFK day -> idle entry without raising LLMEnrichmentError
    afk_events = [
        ProcessingEventData(
            start_time=base + timedelta(minutes=i),
            end_time=base + timedelta(minutes=i, seconds=30),
            duration_s=30.0,
            app="afk",
            title="AFK",
            event_type="afk",
        )
        for i in range(3)
    ]
    idle_entries = asyncio.run(service.process_events_batch(afk_events, date(2026, 5, 1), []))
    assert len(idle_entries) == 1
    assert idle_entries[0].activity == DEFAULT_IDLE_ACTIVITY

    # 2. All short filtered events -> idle entry without raising LLMEnrichmentError
    short_events = [
        ProcessingEventData(
            start_time=base + timedelta(minutes=i),
            end_time=base + timedelta(minutes=i, seconds=2),
            duration_s=2.0,
            app="VSCode",
            title="Quick switch",
            event_type="window",
        )
        for i in range(3)
    ]
    filtered_entries = asyncio.run(service.process_events_batch(short_events, date(2026, 5, 1), []))
    assert len(filtered_entries) == 1
    assert filtered_entries[0].activity == DEFAULT_IDLE_ACTIVITY

    # 3. Qualifying activity events when LLM fails -> propagates LLMEnrichmentError
    real_events = [
        ProcessingEventData(
            start_time=base + timedelta(minutes=i),
            end_time=base + timedelta(minutes=i, seconds=30),
            duration_s=30.0,
            app="VSCode",
            title="Coding",
            event_type="window",
        )
        for i in range(3)
    ]
    service.llm_processor.process_chunk_with_llm = AsyncMock(
        side_effect=LLMEnrichmentError("Simulated API outage")
    )
    with pytest.raises(LLMEnrichmentError, match="Simulated API outage"):
        asyncio.run(service.process_events_batch(real_events, date(2026, 5, 1), []))


# ---------------------------------------------------------------------------
# 3. NullPool async_engine and repeated worker asyncio.run calls
# ---------------------------------------------------------------------------


def test_db_session_async_engine_uses_null_pool():
    assert isinstance(db_session.async_engine.pool, NullPool)


def test_worker_repeated_asyncio_run_calls_with_null_pool(tmp_path, monkeypatch):
    db_path = tmp_path / "repeated_loops.db"
    sync_engine = create_engine(f"sqlite:///{db_path}")
    _create_sqlite_tables(sync_engine)
    sync_engine.dispose()

    test_async_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
    )
    TestAsyncSessionLocal = async_sessionmaker(
        bind=test_async_engine,
        expire_on_commit=False,
        class_=AsyncSession,
    )

    @asynccontextmanager
    async def _test_get_db_session_async():
        async with TestAsyncSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def _test_check_db_connection_async():
        async with test_async_engine.connect() as conn:
            await conn.exec_driver_sql("SELECT 1")
            return True

    monkeypatch.setattr(batch_processor, "get_db_session_async", _test_get_db_session_async)
    monkeypatch.setattr(batch_processor, "check_db_connection_async", _test_check_db_connection_async)

    channel = MagicMock()
    method_1 = SimpleNamespace(delivery_tag=1)
    method_2 = SimpleNamespace(delivery_tag=2)
    body = json.dumps({"target_date": "2026-05-01"}).encode("utf-8")

    # Invoke process_processing_message twice across two separate asyncio.run() loops
    worker.process_processing_message(channel, method_1, None, body)
    worker.process_processing_message(channel, method_2, None, body)

    assert channel.basic_ack.call_count == 2
    assert channel.basic_nack.call_count == 0


# ---------------------------------------------------------------------------
# 4. Worker duplicate-hash savepoints and non-duplicate IntegrityError handling
# ---------------------------------------------------------------------------


def test_store_raw_events_isolates_duplicate_hash_and_computes_local_day(tmp_path, monkeypatch):
    db_path = tmp_path / "worker_dup.db"
    engine = create_engine(f"sqlite:///{db_path}")
    _create_sqlite_tables(engine)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    monkeypatch.setattr(worker.service_settings, "LOCAL_TZ", "America/Vancouver")

    # 2026-05-02T02:30:00Z -> local_day 2026-05-01 in America/Vancouver
    ev1 = InputLogEvent(
        timestamp=datetime(2026, 5, 2, 2, 30, 0, tzinfo=timezone.utc),
        type="window",
        data={"app": "VSCode", "title": "First", "duration_seconds": 30},
    )
    ev2 = InputLogEvent(
        timestamp=datetime(2026, 5, 2, 2, 35, 0, tzinfo=timezone.utc),
        type="window",
        data={"app": "Chrome", "title": "Second", "duration_seconds": 45},
    )
    ev3 = InputLogEvent(
        timestamp=datetime(2026, 5, 2, 2, 40, 0, tzinfo=timezone.utc),
        type="window",
        data={"app": "Terminal", "title": "Third", "duration_seconds": 20},
    )

    # Pre-insert ev2 to simulate a concurrent insert race condition
    with Session() as seed_session:
        worker.store_raw_events(seed_session, InputLogPayload(events=[ev2], source_id="host-1"))
        seed_session.commit()

    # Now bypass the pre-check SELECT by making it return None once for ev2 so the DB UNIQUE constraint triggers
    with Session() as session:
        original_query = session.query

        def query_bypass_precheck(*entities, **kwargs):
            q = original_query(*entities, **kwargs)
            if len(entities) == 1 and entities[0] is db_models.Event.id:
                mock_q = MagicMock()
                mock_q.filter.return_value.first.return_value = None
                return mock_q
            return q

        monkeypatch.setattr(session, "query", query_bypass_precheck)

        created = worker.store_raw_events(
            session, InputLogPayload(events=[ev1, ev2, ev3], source_id="host-1")
        )
        session.commit()

        assert len(created) == 2
        assert {e.digital_activity.title for e in created} == {"First", "Third"}
        assert all(e.local_day == date(2026, 5, 1) for e in created)

    with Session() as verify_session:
        all_events = verify_session.query(db_models.Event).all()
        assert len(all_events) == 3
        assert all(e.local_day == date(2026, 5, 1) for e in all_events)


def test_process_ingestion_message_nacks_non_duplicate_integrity_error(monkeypatch):
    non_dup_error = IntegrityError(
        "INSERT INTO events ...",
        {},
        SimpleNamespace(pgcode="23502", diag=SimpleNamespace(constraint_name=None)),
    )

    mock_session = MagicMock()
    mock_session.query.return_value.count.return_value = 0
    mock_session.query.return_value.filter.return_value.first.return_value = None
    mock_session.flush.side_effect = non_dup_error

    class _DummyCtx:
        def __enter__(self):
            return mock_session

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(worker, "get_db_session", lambda: _DummyCtx())

    channel = MagicMock()
    method = SimpleNamespace(delivery_tag=42)
    payload = {
        "source_id": "host-1",
        "events": [
            {
                "timestamp": "2026-05-02T02:30:00Z",
                "type": "window",
                "data": {"app": "VSCode", "title": "Test", "duration_seconds": 10},
            }
        ],
    }

    worker.process_ingestion_message(channel, method, None, json.dumps(payload).encode("utf-8"))

    channel.basic_ack.assert_not_called()
    channel.basic_nack.assert_called_once_with(delivery_tag=42, requeue=True)


# ---------------------------------------------------------------------------
# 5. Atomic timeline replacement in batch_processor.py
# ---------------------------------------------------------------------------


def test_batch_processor_preserves_existing_timeline_on_llm_failure_and_replaces_atomically(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "batch_atomic.db"
    sync_engine = create_engine(f"sqlite:///{db_path}")
    _create_sqlite_tables(sync_engine)

    target_day = date(2026, 5, 1)
    # Seed 1 raw event and 1 existing timeline entry for target_day
    SyncSession = sessionmaker(bind=sync_engine)
    with SyncSession() as s:
        ev = db_models.Event(
            id=uuid.uuid4(),
            event_type=db_models.EventKind.DIGITAL_ACTIVITY,
            source="host-1",
            start_time=datetime(2026, 5, 2, 2, 30, 0, tzinfo=timezone.utc),
            end_time=datetime(2026, 5, 2, 3, 0, 0, tzinfo=timezone.utc),
            payload_hash="hash-1",
            details={"app": "VSCode"},
            local_day=target_day,
        )
        ev.digital_activity = db_models.DigitalActivityData(
            hostname="host-1", app="VSCode", title="Existing work", url=None
        )
        existing_entry = db_models.TimelineEntryOrm(
            id=uuid.uuid4(),
            start_time=datetime(2026, 5, 2, 2, 30, 0, tzinfo=timezone.utc),
            end_time=datetime(2026, 5, 2, 3, 0, 0, tzinfo=timezone.utc),
            title="Existing Good Timeline",
            summary="Should not be wiped on LLM failure",
            local_day=target_day,
        )
        s.add_all([ev, existing_entry])
        s.commit()
    sync_engine.dispose()

    test_async_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        poolclass=NullPool,
    )
    TestAsyncSessionLocal = async_sessionmaker(
        bind=test_async_engine,
        expire_on_commit=False,
        class_=AsyncSession,
    )

    @asynccontextmanager
    async def _test_get_db_session_async():
        async with TestAsyncSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    monkeypatch.setattr(batch_processor, "get_db_session_async", _test_get_db_session_async)
    monkeypatch.setattr(batch_processor, "check_db_connection_async", AsyncMock(return_value=True))
    monkeypatch.setattr(batch_processor.service_settings, "LOCAL_TZ", "America/Vancouver")

    # Case A: LLM enrichment fails -> existing timeline entry MUST remain intact
    with patch.object(
        batch_processor.TimelineProcessorService,
        "process_events_batch",
        new=AsyncMock(side_effect=LLMEnrichmentError("Gemini 500")),
    ):
        with pytest.raises(LLMEnrichmentError, match="Gemini 500"):
            asyncio.run(
                batch_processor.run_batch_processing(
                    target_day, process_at_utc=datetime(2026, 5, 2, 10, 0, 0, tzinfo=timezone.utc)
                )
            )

    async def _fetch_entries():
        async with TestAsyncSessionLocal() as session:
            res = await session.execute(select(db_models.TimelineEntryOrm))
            return res.scalars().all()

    after_failure = asyncio.run(_fetch_entries())
    assert len(after_failure) == 1
    assert after_failure[0].title == "Existing Good Timeline"

    # Case B: LLM succeeds -> old entry replaced atomically with new entry having LOCAL_TZ local_day
    new_entry = TimelineEntry(
        start=datetime(2026, 5, 2, 2, 30, 0, tzinfo=timezone.utc),
        end=datetime(2026, 5, 2, 3, 0, 0, tzinfo=timezone.utc),
        activity="Refreshed Timeline",
        project=None,
        notes="Updated after recovery.",
    )
    with patch.object(
        batch_processor.TimelineProcessorService,
        "process_events_batch",
        new=AsyncMock(return_value=[new_entry]),
    ):
        asyncio.run(
            batch_processor.run_batch_processing(
                target_day, process_at_utc=datetime(2026, 5, 2, 10, 0, 0, tzinfo=timezone.utc)
            )
        )

    after_success = asyncio.run(_fetch_entries())
    assert len(after_success) == 1
    assert after_success[0].title == "Refreshed Timeline"
    assert after_success[0].local_day == target_day
