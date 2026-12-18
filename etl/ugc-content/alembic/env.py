"""Миграции: только UGC_CONTENT_* переменные, без прикладного конфига."""

import asyncio
import os
import sys
from logging.config import fileConfig
from pathlib import Path
from urllib.parse import quote_plus

from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from models.ugc import Base  # noqa: E402

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata
SCHEMA = os.environ['UGC_CONTENT_SCHEMA']


def get_url() -> str:
    user = quote_plus(os.environ['UGC_CONTENT_ADMIN_USER'])
    password = quote_plus(os.environ['UGC_CONTENT_ADMIN_PASSWORD'])
    host = os.environ['UGC_CONTENT_HOST']
    port = os.environ['UGC_CONTENT_PORT']
    db = os.environ['UGC_CONTENT_DB']
    return f'postgresql+asyncpg://{user}:{password}@{host}:{port}/{db}'


def include_name(name, type_, parent_names) -> bool:
    if type_ == 'schema':
        return name in (SCHEMA, None)
    if type_ == 'table':
        return parent_names.get('schema') == SCHEMA
    return True


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_schemas=True,
        include_name=include_name,
        version_table_schema=SCHEMA,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        {'sqlalchemy.url': get_url()}, prefix='sqlalchemy.', poolclass=pool.NullPool
    )
    async with connectable.connect() as connection:
        await connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{SCHEMA}"'))
        await connection.commit()
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={'paramstyle': 'named'},
        include_schemas=True,
        include_name=include_name,
        version_table_schema=SCHEMA,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_async_migrations())
