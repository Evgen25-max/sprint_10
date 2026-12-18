import time
import uuid

import aiohttp
import asyncpg
import jwt
import pytest_asyncio
import redis as sync_redis
from settings import (
    JWT_SECRET_KEY,
    PG_DB,
    PG_HOST,
    PG_PASSWORD,
    PG_PORT,
    PG_SCHEMA,
    PG_USER,
    REDIS_DB,
    REDIS_HOST,
    REDIS_PASSW,
    REDIS_PORT,
)

USER_VER_PREFIX = 'auth:user_ver'
_redis_client: sync_redis.Redis | None = None


def redis_client() -> sync_redis.Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = sync_redis.Redis(
            host=REDIS_HOST,
            port=REDIS_PORT,
            password=REDIS_PASSW,
            db=REDIS_DB,
            decode_responses=True,
        )
    return _redis_client


def publish_version(sub: str, version: int) -> None:
    redis_client().set(f'{USER_VER_PREFIX}:{sub}', str(version))


def drop_version(sub: str) -> None:
    redis_client().delete(f'{USER_VER_PREFIX}:{sub}')


def make_token(sub: str | None = None, is_superuser: bool = False, ver: int = 1) -> tuple[str, str]:
    sub = sub or str(uuid.uuid4())
    payload = {
        'sub': sub,
        'jti': str(uuid.uuid4()),
        'type': 'access',
        'is_superuser': is_superuser,
        'ver': ver,
        'iat': int(time.time()),
        'exp': int(time.time()) + 3600,
    }
    token = jwt.encode(payload, JWT_SECRET_KEY, algorithm='HS256')
    publish_version(sub, ver)
    return token, sub


def bearer(token: str) -> dict[str, str]:
    return {'Authorization': f'Bearer {token}'}


@pytest_asyncio.fixture
async def client():
    async with aiohttp.ClientSession() as session:
        yield session


@pytest_asyncio.fixture
async def db_conn():
    conn = await asyncpg.connect(
        host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD, database=PG_DB
    )
    try:
        yield conn
    finally:
        await conn.close()


@pytest_asyncio.fixture(autouse=True)
async def clean_db():
    conn = await asyncpg.connect(
        host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD, database=PG_DB
    )
    # review_votes ссылается на reviews (FK ON DELETE CASCADE), поэтому
    # TRUNCATE reviews без CASCADE запрещён. Добавляем CASCADE — он
    # каскадно очистит review_votes, что нам и нужно.
    # films очищаем через DELETE: TRUNCATE запрещён триггером.
    await conn.execute(
        f'TRUNCATE TABLE {PG_SCHEMA}.review_votes, {PG_SCHEMA}.reviews, '
        f'{PG_SCHEMA}.likes, {PG_SCHEMA}.bookmarks RESTART IDENTITY CASCADE'
    )
    await conn.execute(f'DELETE FROM {PG_SCHEMA}.films')
    await conn.close()
    redis_client().flushdb()
    yield


@pytest_asyncio.fixture
async def make_film(db_conn):
    """Регистрирует фильм в локальной реплике — имитация события каталога.

    Без этого любая запись UGC получает 404 по FK: ссылка на несуществующий
    фильм теперь невозможна на уровне схемы.
    """

    async def _make() -> str:
        film_id = uuid.uuid4()
        await db_conn.execute(f'INSERT INTO {PG_SCHEMA}.films (id) VALUES ($1)', film_id)
        return str(film_id)

    return _make
