"""Доступ к реплике films. Только upsert и точечный delete по id.

TRUNCATE и массовые DELETE запрещены: CASCADE унесёт пользовательские данные.
"""

import logging
import uuid

import asyncpg
from config import config
from metrics import CASCADE_DELETED, REPLICA_TOTAL

logger = logging.getLogger(__name__)


class FilmStore:
    def __init__(self) -> None:
        self._pool: asyncpg.Pool | None = None

    @property
    def _schema(self) -> str:
        return config.UGC_CONTENT_SCHEMA

    async def start(self) -> None:
        self._pool = await asyncpg.create_pool(
            config.dsn, min_size=config.PG_POOL_MIN, max_size=config.PG_POOL_MAX
        )
        async with self._pool.acquire() as conn:
            await conn.execute('SELECT 1')
        logger.info('PostgreSQL доступен: %s/%s', config.UGC_CONTENT_HOST, config.UGC_CONTENT_DB)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def upsert(self, film_id: uuid.UUID) -> None:
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            await conn.execute(
                f'INSERT INTO {self._schema}.films (id, synced_at) VALUES ($1, now()) '
                'ON CONFLICT (id) DO UPDATE SET synced_at = now()',
                film_id,
            )

    async def upsert_many(self, film_ids: list[uuid.UUID]) -> int:
        if not film_ids:
            return 0
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            await conn.executemany(
                f'INSERT INTO {self._schema}.films (id, synced_at) VALUES ($1, now()) '
                'ON CONFLICT (id) DO UPDATE SET synced_at = now()',
                [(f,) for f in film_ids],
            )
        return len(film_ids)

    async def delete(self, film_id: uuid.UUID) -> None:
        """Удаление фильма из реплики. CASCADE убирает его UGC — логируем объём."""
        assert self._pool is not None
        async with self._pool.acquire() as conn, conn.transaction():
            for table in ('likes', 'reviews', 'bookmarks'):
                n = await conn.fetchval(
                    f'SELECT count(*) FROM {self._schema}.{table} WHERE film_id = $1', film_id
                )
                if n:
                    CASCADE_DELETED.labels(table).inc(n)
                    logger.warning(
                        'Фильм %s удалён из каталога: каскадно убираем %s строк из %s',
                        film_id,
                        n,
                        table,
                    )
            await conn.execute(f'DELETE FROM {self._schema}.films WHERE id = $1', film_id)

    async def all_ids(self) -> set[uuid.UUID]:
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(f'SELECT id FROM {self._schema}.films')
        ids = {r['id'] for r in rows}
        REPLICA_TOTAL.set(len(ids))
        return ids

    async def count(self) -> int:
        assert self._pool is not None
        async with self._pool.acquire() as conn:
            return int(await conn.fetchval(f'SELECT count(*) FROM {self._schema}.films'))
