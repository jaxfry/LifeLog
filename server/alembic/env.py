import asyncio
import os
import sys
from logging.config import fileConfig

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config
from sqlmodel import SQLModel

from alembic import context

# Import all models so SQLModel.metadata is populated
from app.models import (
    accounting,  # noqa
    assistant_context,  # noqa
    attention,  # noqa
    auth,  # noqa
    captures,  # noqa
    claims,  # noqa
    config as config_models,  # noqa: F401
    context as context_models,  # noqa: F401
    evidence,  # noqa
    files,  # noqa
    ingest,  # noqa
    intelligence,  # noqa
    kernel,  # noqa
    planning,  # noqa
    processing,  # noqa
    school,  # noqa
    sources,  # noqa
)

config = context.config

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://lifelog:lifelogpassword@localhost:5432/lifelog_db",
)
config.set_main_option("sqlalchemy.url", DATABASE_URL)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata
_MIGRATION_MANAGED_INDEXES = {
    "ix_content_chunks_search",
    "ix_search_documents_embedding_hnsw",
    "ix_search_documents_fts",
}


def include_object(object_, name, type_, reflected, compare_to):
    """Keep Alembic from proposing removal of intentional expression indexes."""
    if type_ == "index" and reflected and name in _MIGRATION_MANAGED_INDEXES:
        return False
    return True


def run_migrations_offline():
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection):
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations():
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online():
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
