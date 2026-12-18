"""Engine и сессии. Инициализация явная: init_db(settings) вызывает точка входа.

Почему не модульный engine, как в ugc-content: у нас четыре процесса с разными
ролями конфига (ApiSettings, WorkerSettings, ...), и импорт этого модуля не должен
требовать ни одну из них. Alembic импортирует только db.base/db.models.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def init_db(settings: Any) -> AsyncEngine:
    """Идемпотентно создаёт engine и фабрику сессий из любой роли конфига."""
    global _engine, _session_factory
    if _engine is None:
        _engine = create_async_engine(
            settings.database_url,
            echo=settings.POSTGRES_ECHO,
            pool_pre_ping=True,
            pool_size=settings.PG_POOL_SIZE,
            max_overflow=settings.PG_MAX_OVERFLOW,
            pool_timeout=settings.PG_POOL_TIMEOUT,
            pool_recycle=settings.PG_POOL_RECYCLE,
        )
        _session_factory = async_sessionmaker(_engine, class_=AsyncSession, expire_on_commit=False)
    return _engine


def get_engine() -> AsyncEngine:
    if _engine is None:
        raise RuntimeError('БД не инициализирована: вызовите init_db(settings) при старте')
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        raise RuntimeError('БД не инициализирована: вызовите init_db(settings) при старте')
    return _session_factory


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI-зависимость: одна сессия на запрос, транзакцией владеет сервис."""
    async with get_session_factory()() as session:
        yield session


@asynccontextmanager
async def session_scope() -> AsyncGenerator[AsyncSession, None]:
    """Единица работы для воркера/релея/моста: всё или ничего.

    Именно здесь бизнес-запись и строка outbox коммитятся вместе — без этого
    «приняли заявку и потеряли задачу» становится возможным.
    """
    async with get_session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def check_postgres() -> None:
    async with get_engine().connect() as conn:
        await conn.execute(text('SELECT 1'))


async def close_db() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None
