# central_server/processing_service/db_session.py
from contextlib import asynccontextmanager, contextmanager
import logging
from typing import AsyncGenerator, Generator, Optional

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session as SQLAlchemySession, sessionmaker

from central_server.processing_service.logic.settings import settings

logger = logging.getLogger(__name__)

# Lazily initialized synchronous engine (only used by legacy CLI scripts like tools/cleanup_projects.py)
_sync_engine: Optional[Engine] = None
_SyncSessionLocal: Optional[sessionmaker] = None


def _get_sync_session_factory() -> sessionmaker:
    global _sync_engine, _SyncSessionLocal
    if _SyncSessionLocal is None:
        sync_url = settings.SQLALCHEMY_DATABASE_URL.replace(
            "postgresql://", "postgresql+psycopg2://", 1
        )
        _sync_engine = create_engine(
            sync_url,
            pool_pre_ping=True,
            pool_recycle=3600,
        )
        _SyncSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=_sync_engine
        )
    return _SyncSessionLocal


# Async engine using asyncpg
async_engine = create_async_engine(
    settings.SQLALCHEMY_DATABASE_URL_ASYNC,
    pool_pre_ping=True,
    pool_recycle=3600,
)

AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    expire_on_commit=False,
    class_=AsyncSession,
)


@contextmanager
def get_db_session() -> Generator[SQLAlchemySession, None, None]:
    """Provide a synchronous transactional scope for CLI tools."""
    session_factory = _get_sync_session_factory()
    db = session_factory()
    try:
        yield db
        db.commit()
        logger.debug("Database session committed.")
    except Exception as e:
        db.rollback()
        logger.error(f"Database session rolled back due to error: {e}", exc_info=True)
        raise
    finally:
        db.close()
        logger.debug("Database session closed.")


@asynccontextmanager
async def get_db_session_async() -> AsyncGenerator[AsyncSession, None]:
    """Provide an async transactional scope for batch processing."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
            logger.debug("Async database session committed.")
        except Exception as e:
            await session.rollback()
            logger.error(
                f"Async database session rolled back due to error: {e}", exc_info=True
            )
            raise
        finally:
            await session.close()
            logger.debug("Async database session closed.")


def check_db_connection() -> bool:
    try:
        _get_sync_session_factory()
        assert _sync_engine is not None
        with _sync_engine.connect():
            logger.info("Successfully connected to the PostgreSQL database.")
            return True
    except Exception as e:
        logger.error(f"Failed to connect to the PostgreSQL database: {e}", exc_info=True)
        return False


async def check_db_connection_async() -> bool:
    try:
        async with async_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            logger.info("Successfully connected to the PostgreSQL database (async).")
            return True
    except Exception as e:
        logger.error(
            f"Failed to connect to the PostgreSQL database (async): {e}", exc_info=True
        )
        return False
