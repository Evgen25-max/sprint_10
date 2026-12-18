"""Engine и сессии приложения. Импортируется только рантаймом, не миграциями."""

from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.config import config
from db.base import Base

__all__ = [
    'Base',
    'async_session',
    'check_postgres',
    'close_postgres',
    'engine',
    'get_session',
]

engine = create_async_engine(
    config.database_url,
    echo=config.POSTGRES_ECHO,
    pool_pre_ping=True,
    pool_size=config.PG_POOL_SIZE,
    max_overflow=config.PG_MAX_OVERFLOW,
    pool_timeout=config.PG_POOL_TIMEOUT,
    pool_recycle=config.PG_POOL_RECYCLE,
)

async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session() as session:
        yield session


async def check_postgres() -> None:
    async with engine.connect() as conn:
        await conn.execute(text('SELECT 1'))


async def close_postgres() -> None:
    await engine.dispose()
