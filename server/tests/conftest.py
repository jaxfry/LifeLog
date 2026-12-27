"""
Shared test fixtures and configuration for pytest.

IMPORTANT: Tests use an in-memory SQLite database by default to ensure
production data is NEVER touched. For integration tests that require
PostgreSQL features (like pgvector), set TEST_DATABASE_URL explicitly.
"""
import os
import sys

import pytest
import pytest_asyncio
import sqlalchemy.dialects.sqlite

# Register SQLite handlers for Postgres-specific types
_sqlite_compiler = sqlalchemy.dialects.sqlite.base.SQLiteTypeCompiler
_sqlite_compiler.visit_JSONB = _sqlite_compiler.visit_JSON
try:
    from pgvector.sqlalchemy import Vector  # noqa: F401  (used via setattr below)
    _sqlite_compiler.visit_VECTOR = _sqlite_compiler.visit_JSON
except ImportError:
    pass

# =============================================================================
# CRITICAL SAFETY CHECK: Prevent tests from running against production database
# =============================================================================
_PRODUCTION_DB_MARKERS = ["lifelog_db", "prod", "production"]
_current_db_url = os.environ.get("DATABASE_URL", "")

def _is_production_database(url: str) -> bool:
    """Check if the URL appears to be a production database."""
    url_lower = url.lower()
    # Check for production markers
    for marker in _PRODUCTION_DB_MARKERS:
        if marker in url_lower:
            # Allow if explicitly set as test database
            if "test" in url_lower:
                return False
            return True
    return False

# Block tests if DATABASE_URL looks like production and TEST_DATABASE_URL is not set
if _is_production_database(_current_db_url) and not os.environ.get("TEST_DATABASE_URL"):
    print("\n" + "=" * 70)
    print("ERROR: Refusing to run tests against production database!")
    print(f"DATABASE_URL appears to be production: {_current_db_url[:50]}...")
    print("\nTo run tests, either:")
    print("  1. Set TEST_DATABASE_URL to a test database")
    print("  2. Unset DATABASE_URL to use in-memory SQLite")
    print("=" * 70 + "\n")
    sys.exit(1)

# =============================================================================
# Test Database Configuration
# =============================================================================
# Use TEST_DATABASE_URL if set, otherwise use in-memory SQLite for safety
import tempfile

_TEST_DB_FILE = os.environ.get("TEST_DB_FILE") or os.path.join(
    tempfile.gettempdir(), f"lifelog_test_{os.getpid()}.db"
)

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    f"sqlite+aiosqlite:///{_TEST_DB_FILE}",
)

# Override the DATABASE_URL for tests BEFORE importing app modules
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

# Tests never run in production mode; provide a test SECRET_KEY
os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("DEBUG", "true")
# Test-only bcrypt cost (prod default 12 in app.core.security); hashing
# at cost 12 taxed every register/login test ~250ms for no coverage gain.
os.environ.setdefault("LIFELOG_BCRYPT_ROUNDS", "4")
# DU: a manager-shell helper path must never turn tests into live
# Fireworks egress; DU tests configure a mock helper explicitly.
os.environ.pop("FIREWORKS_HELPER_PATH", None)

import uuid

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel

# Import models to register them with SQLModel metadata
from app.models import (  # noqa: F401
    accounting,
    auth,
    config,
    ingest,
    kernel,
    processing,
)

# Create test engine. PostgreSQL tests fail fast instead of hanging forever on
# a leaked transaction or table lock; SQLite does not support these settings.
_engine_kwargs: dict = {}
if "postgresql" in TEST_DATABASE_URL:
    _engine_kwargs["connect_args"] = {
        "server_settings": {
            "application_name": "lifelog-tests",
            "statement_timeout": "60000",
            "lock_timeout": "10000",
            "idle_in_transaction_session_timeout": os.environ.get("LIFELOG_TEST_IDLE_TRANSACTION_TIMEOUT_MS", "60000"),
        }
    }
test_engine = create_async_engine(
    TEST_DATABASE_URL,
    echo=False,
    future=True,
    poolclass=NullPool if "postgresql" in TEST_DATABASE_URL else None,
    **_engine_kwargs,
)

# Create async session factory

if "sqlite" in TEST_DATABASE_URL:
    # Synthetic per-process test DB: durability is worthless, fsync per
    # commit was a dominant suite cost. Apply to test + app engines.
    from sqlalchemy import event as _sa_event

    def _test_sqlite_pragmas(dbapi_conn, _record):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA synchronous = OFF")
        cur.execute("PRAGMA journal_mode = MEMORY")
        cur.execute("PRAGMA temp_store = MEMORY")
        # Multi-lane VM throttling can hold a write lock past the 5s
        # default busy_timeout (observed: c2 rescope locked failure
        # at load ~7); tests should wait, not flake.
        cur.execute("PRAGMA busy_timeout = 10000")
        cur.close()

    _sa_event.listen(test_engine.sync_engine, "connect", _test_sqlite_pragmas)
    from app.core.database import engine as _app_engine

    _sa_event.listen(_app_engine.sync_engine, "connect", _test_sqlite_pragmas)

TestAsyncSessionLocal = sessionmaker(
    test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

@pytest.fixture(scope="session")
def event_loop():
    """Create an event loop for the test session."""
    import asyncio
    policy = asyncio.get_event_loop_policy()
    loop = policy.new_event_loop()
    yield loop
    loop.close()


def _cleanup_test_db():
    if "sqlite" in TEST_DATABASE_URL and not TEST_DATABASE_URL.startswith("sqlite+aiosqlite:///:memory"):
        try:
            os.unlink(_TEST_DB_FILE)
        except OSError:
            pass

@pytest_asyncio.fixture(scope="session", autouse=True)
async def setup_test_database():
    """Create all tables at the start of the test session."""
    # Fixtures import the application too; register its models before creating
    # tables so a selected test file has the same schema as a full-suite run.
    from app.main import app  # noqa: F401

    async with test_engine.begin() as conn:
        # Enable pgvector if using PostgreSQL
        if "postgresql" in TEST_DATABASE_URL:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        if os.getenv("LIFELOG_TEST_MIGRATED_SCHEMA") == "1":
            from pathlib import Path

            from alembic.config import Config
            from alembic.script import ScriptDirectory

            config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
            head = ScriptDirectory.from_config(config).get_current_head()
            revision = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert revision == head, "Run Alembic on the isolated test database first"
        else:
            await conn.run_sync(SQLModel.metadata.create_all)

    yield

    # Cleanup after all tests
    if os.getenv("LIFELOG_TEST_MIGRATED_SCHEMA") != "1":
        async with test_engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.drop_all)

    await test_engine.dispose()
    _cleanup_test_db()

@pytest_asyncio.fixture
async def session():
    """Create a new database session for a test."""
    async with TestAsyncSessionLocal() as s:
        yield s
        await s.rollback()

@pytest_asyncio.fixture(autouse=True)
async def cleanup_tables(session):
    """Clean up all data after each test to ensure isolation.

    DN: the old sweep issued DELETE against all ~93 tables + commit after
    every test, including pure unit tests that wrote nothing. Probe with
    one UNION query and delete only from tables that actually have rows
    (same isolation guarantee, FK order preserved). Postgres keeps the
    full sweep (freeze-only path, correctness over speed there).
    """
    yield
    await session.rollback()
    tables = list(reversed(SQLModel.metadata.sorted_tables))
    if "sqlite" in TEST_DATABASE_URL:
        probe = " UNION ALL ".join(
            f"SELECT '{t.name}' WHERE EXISTS (SELECT 1 FROM \"{t.name}\")"
            for t in tables
        )
        dirty = {row[0] for row in (await session.execute(text(probe))).fetchall()}
        tables = [t for t in tables if t.name in dirty]
        if not tables:
            return
        await session.execute(text("PRAGMA foreign_keys = OFF"))
        for table in tables:
            await session.execute(table.delete())
        await session.execute(text("PRAGMA foreign_keys = ON"))
    else:
        for table in tables:
            await session.execute(table.delete())
    await session.commit()


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """Rate-limit counters are process-global; without a reset, export tests
    (3/minute) 429 each other depending on suite speed/order."""
    from app.core.rate_limit import limiter

    limiter.reset()
    yield
    limiter.reset()


@pytest_asyncio.fixture
async def async_client():
    """Create an async HTTP client for testing."""
    # Import here to use our overridden DATABASE_URL
    from app.core.database import get_session
    from app.main import app

    # Create a fresh session for each request
    async def get_test_session():
        async with TestAsyncSessionLocal() as s:
            yield s
            await s.rollback()

    # Override the database session
    app.dependency_overrides[get_session] = get_test_session

    # Step-up gated routes (whole-life grants, account export) need the
    # owner's password; the mock owner password is "test-password".
    # Tests for the gate itself remove/override this header explicitly.
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://localhost",
        headers={"X-LifeLog-Step-Up-Password": "test-password"},
    ) as client:
        yield client

    # Clean up override
    app.dependency_overrides.pop(get_session, None)

# bcrypt hash of "test-password" (step-up gated routes).
MOCK_PASSWORD_HASH = "$2b$04$OofOcIFt3Kw/T.u0GMmITuWytJO8FdrsYa/Ppwr44Mj6g/TzCACcm"


@pytest_asyncio.fixture
async def mock_user(session):
    """Override get_current_user dependency with a regular (non-superuser) user."""
    from app.core.dependencies import CaptureActor, get_capture_actor, get_current_user
    from app.main import app
    from app.models.auth import User

    user = User(id=uuid.uuid4(), username="regular", is_superuser=False,
                is_active=True, hashed_password=MOCK_PASSWORD_HASH)
    session.add(user)
    await session.commit()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_capture_actor] = lambda: CaptureActor(user=user)
    yield user
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(get_capture_actor, None)


@pytest_asyncio.fixture
async def mock_superuser(session):
    """Override get_current_superuser dependency."""
    from app.core.dependencies import get_current_superuser
    from app.main import app
    from app.models.auth import User

    user = User(id=uuid.uuid4(), username="admin", is_superuser=True,
                is_active=True, hashed_password=MOCK_PASSWORD_HASH)
    session.add(user)
    await session.commit()
    app.dependency_overrides[get_current_superuser] = lambda: user
    yield user
    app.dependency_overrides.pop(get_current_superuser, None)

@pytest_asyncio.fixture
async def mock_device_auth(session):
    """Override verify_api_key dependency."""
    from app.core.dependencies import CaptureActor, get_capture_actor, verify_device
    from app.main import app
    from app.models.auth import Device, User

    owner = User(username="device-owner", hashed_password=MOCK_PASSWORD_HASH)
    session.add(owner)
    await session.flush()
    device = Device(
        id="test-device-1",
        user_id=owner.id,
        name="Test Device",
        device_type="test",
        api_key_hash="hash",
    )
    session.add(device)
    await session.commit()
    app.dependency_overrides[verify_device] = lambda: device
    app.dependency_overrides[get_capture_actor] = lambda: CaptureActor(user=owner, device=device)
    yield device
    app.dependency_overrides.pop(verify_device, None)
    app.dependency_overrides.pop(get_capture_actor, None)
